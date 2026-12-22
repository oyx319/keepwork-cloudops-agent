"""Read vendor billing details and retain only monthly cost dimensions (CNY fen)."""

import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.parse import urlencode

from cloudops.agents.engine import CST
from cloudops.providers.common import fen

from .readers import READERS, NotReady, cny, qiniu_get


def periods(today=None):
    p = (today or datetime.now(CST).date()).replace(day=1)
    result = []
    for _ in range(7):
        result.append(p.isoformat()[:7])
        p = (p - timedelta(days=1)).replace(day=1)
    return result[::-1]


def tencent_rows(account, month):
    from tencentcloud.billing.v20180709 import billing_client, models
    from tencentcloud.common.credential import Credential
    from tencentcloud.common.profile.client_profile import ClientProfile

    profile = ClientProfile()
    profile.httpProfile.reqTimeout = 20
    client = billing_client.BillingClient(Credential(*account.keys), account.region, profile)
    offset = 0
    total = None
    while True:
        req = models.DescribeBillResourceSummaryRequest()
        req.Month, req.Offset, req.Limit, req.NeedRecordNum = month, offset, 500, 1
        page = client.DescribeBillResourceSummary(req)
        if total is not None and total != page.Total:
            raise ValueError("changing page count")
        total = page.Total
        for x in page.ResourceSummarySet:
            resource = x.ResourceId or x.ResourceName
            yield (
                x.BusinessCodeName or x.ProductCodeName,
                resource,
                "资源" if resource else "未分配",
                Decimal(x.RealTotalCost),
                x.ResourceName or "",
                {
                    "code": x.BusinessCode,
                    "region": x.RegionName,
                    "zone": x.ZoneName,
                    "mode": x.PayModeName,
                    "action": x.ActionTypeName,
                },
            )
        offset += len(page.ResourceSummarySet)
        if total == offset:
            return
        if not page.ResourceSummarySet or offset > total or offset > 100000:
            raise ValueError("incomplete page")
        time.sleep(0.45)


def volc_rows(account, month):
    import volcenginesdkbilling as bill
    import volcenginesdkcore as core

    from cloudops.providers.volc import pages

    config = core.Configuration()
    config.ak, config.sk = account.keys
    config.region = account.region
    client = bill.BILLINGApi(core.ApiClient(config))

    def read(token):
        if token:
            time.sleep(0.3)
        return client.list_bill_detail(
            bill.ListBillDetailRequest(
                bill_period=month, group_period=0, group_term=1, max_results=100, next_token=token
            ),
            _request_timeout=25,
        )

    for x in pages(read, "list"):
        if x.bill_period != month:
            raise ValueError("wrong period")
        resource = x.instance_no or x.resource_id or x.instance_name
        # An instance number may be a usage group, not an ECS instance.
        mode = str(getattr(x, "billing_mode", "") or "")
        yield (
            x.product_zh or x.product,
            resource,
            "实例" if resource else "未分配",
            Decimal(cny(x).payable_amount),
            x.instance_name or "",
            {
                "code": x.product or x.product_zh,
                "region": getattr(x, "region", None) or "未标注",
                "mode": ("计费模式 " + mode) if mode else "",
            },
        )


def qiniu_rows(account, month, last, closed):
    query = urlencode(
        {"start": month + "-01T00:00:00", "end": f"{last + timedelta(days=1)}T00:00:00"}
    )
    data = qiniu_get(account.keys, "v2/bill/detail?" + query)
    if not data.get("list"):
        raise NotReady
    scale = Decimal("100000000")

    def amount(item, key):
        if item.get("currency_type", item.get("currency", "CNY")) not in ("CNY", "RMB", "人民币"):
            raise ValueError("currency")
        return Decimal(item[key]) / scale

    total = fen(amount(data, "total_money"))
    rows = defaultdict(Decimal)
    for r in data["list"]:
        rows[
            (
                r.get("product") or "其他",
                r.get("item") or r.get("zone") or "未分类",
                r.get("zone") or "未标注",
            )
        ] += amount(r, "item_money")
    allocation = []
    if closed:
        try:
            details = qiniu_get(
                account.keys, "v1/separate-accounting/details?month=" + month.replace("-", "")
            )
            allocation = details.get("list") or []
        except Exception:
            # Optional split billing may not be enabled for this tenant.
            allocation = []
    parts = defaultdict(list)
    for r in allocation:
        if r.get("resource_name"):
            parts[(r["product"], r["item"])].append(
                (r["resource_name"], r.get("resource_type"), amount(r, "resource_money"))
            )
    entries = []
    for (product, item, zone), amt in rows.items():
        split = parts.get((product, item))
        unique_zone = sum((p, i) == (product, item) for p, i, _ in rows) == 1
        meta = {"code": product, "region": zone}
        if split and unique_zone and abs(amt - sum(x[2] for x in split)) <= Decimal(".01"):
            for resource, kind, v in split:
                entries.append(
                    (
                        product,
                        resource,
                        {"bucket": "存储桶", "domain": "域名"}.get(kind, "资源"),
                        v,
                        "",
                        meta,
                    )
                )
        else:
            entries.append((product, item, "计费项", amt, "", meta))
    return total, entries


def reconcile(total, rows):
    costs = defaultdict(Decimal)
    labels = {}
    metadata = {}
    for product, resource, kind, value, label, *info in rows:
        key = (str(product or "其他"), str(resource or "未分配"), kind)
        if info:
            item = info[0]
            key += (item.get("code"), item.get("region"))
            entry = metadata.setdefault(
                key, {"code": item.get("code"), "region": item.get("region")}
            )
            for attr in ("mode", "zone", "action"):
                val = item.get(attr)
                col = entry.setdefault(attr, [])
                if val and val not in col:
                    col.append(val)
        costs[key] += value
        if label and label != resource:
            labels[key] = str(label)
    if not costs:
        raise NotReady
    detail = [[*k[:3], fen(v), labels.get(k, ""), metadata.get(k)] for k, v in costs.items()]
    if not metadata:
        detail = [x[:5] for x in detail]
    gap = total - sum(x[3] for x in detail)
    if gap:
        label = "分位舍入" if fen(sum(costs.values())) == total else "汇总与明细差额"
        detail.append([label, label, "差额", gap, ""])
    return {
        "total": total,
        "lines": detail,
        "gap": gap,
        "at": int(time.time()),
        "regions": bool(metadata),
    }


def collect_month(account, month, today=None):
    today = today or datetime.now(CST).date()
    if (
        month not in periods(today)
        or account.paused
        or not account.keys
        or "bill" not in account.scopes
    ):
        raise ValueError("out of scope")
    start = date.fromisoformat(month + "-01")
    end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    last = min(end - timedelta(days=1), today)
    if account.name == "qiniu":
        return reconcile(*qiniu_rows(account, month, last, end <= today))
    total = READERS[account.name](account.keys, account.region, "bill", last)
    items = volc_rows(account, month) if account.name == "volc" else tencent_rows(account, month)
    return reconcile(total, items)
