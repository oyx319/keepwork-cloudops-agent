"""Fixed read operations only. Never use caller-supplied endpoints, actions or SDK profiles."""

from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlencode

import httpx

from cloudops.providers.common import fen


class NotReady(Exception):
    pass


def summary(items):
    total = running = 0
    expires = []
    for status, expiry in items:
        total += 1
        running += str(status).lower() == "running"
        if expiry and str(expiry)[:4].isdigit() and str(expiry)[:4] > "1970":
            expires.append(str(expiry)[:10])
    return {"total": total, "running": running, "expires": sorted(expires)}


def tencent(keys, region, kind, today):
    from tencentcloud.billing.v20180709 import billing_client, models
    from tencentcloud.common.credential import Credential
    from tencentcloud.common.profile.client_profile import ClientProfile
    from tencentcloud.cvm.v20170312 import cvm_client
    from tencentcloud.cvm.v20170312.models import DescribeInstancesRequest

    cred = Credential(*keys)
    profile = ClientProfile()
    profile.httpProfile.reqTimeout = 12
    if kind == "instances":
        client = cvm_client.CvmClient(cred, region, profile)
        items = []
        seen = set()
        while True:
            req = DescribeInstancesRequest()
            req.Offset, req.Limit = len(items), 100
            page = client.DescribeInstances(req)
            for x in page.InstanceSet:
                if x.InstanceId in seen:
                    raise ValueError("duplicate")
                seen.add(x.InstanceId)
                items.append((x.InstanceState, x.ExpiredTime))
            if len(items) == page.TotalCount:
                return summary(items)
            if not page.InstanceSet or len(items) > page.TotalCount or len(items) >= 10000:
                raise ValueError("incomplete")
    client = billing_client.BillingClient(cred, region, profile)
    if kind == "balance":
        result = client.DescribeAccountBalance(models.DescribeAccountBalanceRequest())
        return fen(Decimal(str(result.RealBalance)) / 100)
    if kind != "bill":
        raise ValueError("scope")
    req = models.DescribeBillSummaryByPayModeRequest()
    req.BeginTime = req.EndTime = today.strftime("%Y-%m")
    page = client.DescribeBillSummaryByPayMode(req)
    if page.Ready != 1 or not page.SummaryOverview:
        raise NotReady
    return fen(sum(Decimal(x.RealTotalCost) for x in page.SummaryOverview))


def cny(item):
    if getattr(item, "currency", None) not in ("CNY", "RMB", "人民币"):
        raise ValueError("currency")
    return item


def volc(keys, region, kind, today):
    import volcenginesdkbilling as bill
    import volcenginesdkcore as core
    import volcenginesdkecs as ecs

    from cloudops.providers.volc import pages

    c = core.Configuration()
    c.ak, c.sk = keys
    c.region = region
    api = core.ApiClient(c)
    if kind == "instances":
        client = ecs.ECSApi(api)
        rows = pages(
            lambda token: client.describe_instances(
                ecs.DescribeInstancesRequest(max_results=100, next_token=token), _request_timeout=15
            ),
            "instances",
        )
        return summary((x.status, x.expired_at) for x in rows)
    client = bill.BILLINGApi(api)
    if kind == "balance":
        result = client.query_balance_acct(bill.QueryBalanceAcctRequest(), _request_timeout=15)
        return fen(cny(result).available_balance)
    if kind != "bill":
        raise ValueError("scope")
    period = today.strftime("%Y-%m")
    items = list(
        pages(
            lambda token: client.list_bill_overview_by_prod(
                bill.ListBillOverviewByProdRequest(
                    bill_period=period, max_results=100, next_token=token
                ),
                _request_timeout=15,
            ),
            "list",
        )
    )
    if not items or any(x.bill_period != period for x in items):
        raise NotReady
    return fen(sum(Decimal(cny(x).payable_amount) for x in items))


def qiniu_read(keys, region, kind, today):
    if kind == "balance":
        path = "v1/account/balance-overview"
    elif kind == "bill":
        path = "v2/bill/detail?" + urlencode(
            {
                "start": f"{today.replace(day=1)}T00:00:00",
                "end": f"{today + timedelta(days=1)}T00:00:00",
            }
        )
    else:
        raise ValueError("scope")
    data = qiniu_get(keys, path)
    if kind == "bill" and not data.get("list"):
        raise NotReady
    raw = data["total_money" if kind == "bill" else "available_balance"]
    return fen(Decimal(str(raw)) / 100000000)


def qiniu_get(keys, path):
    import qiniu

    if path.split("?")[0] not in {
        "v1/account/balance-overview",
        "v2/bill/detail",
        "v1/separate-accounting/details",
    }:
        raise ValueError("scope")
    url = "https://api.qiniu.com/billing-api/" + path
    mime = "application/x-www-form-urlencoded"
    auth = qiniu.QiniuMacAuth(*keys)
    token = auth.token_of_request("GET", "api.qiniu.com", url, {}, mime)
    r = httpx.get(
        url,
        headers={"Content-Type": mime, "Authorization": "Qiniu " + token},
        timeout=15,
        trust_env=False,
        follow_redirects=False,
    )
    r.raise_for_status()
    body = r.json()
    return body.get("data", body)


READERS = {"xiong1": tencent, "xiong2": tencent, "volc": volc, "qiniu": qiniu_read}
