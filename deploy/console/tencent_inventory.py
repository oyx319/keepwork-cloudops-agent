"""Account-level Tencent Cloud reads. No user-defined actions, credentials or endpoints."""

import math
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from decimal import Decimal

from tencentcloud.common.common_client import CommonClient
from tencentcloud.common.credential import Credential
from tencentcloud.common.profile.client_profile import ClientProfile

from cloudops.agents.engine import CST
from cloudops.providers.common import fen

from .bills import periods
from .governance import region_name

VERSIONS = {
    "cvm": "2017-03-12",
    "billing": "2018-07-09",
    "cloudrc": "2024-06-06",
    "monitor": "2018-07-24",
    "cbs": "2017-03-12",
}
ACTIONS = {
    "DescribeRegions": "cvm",
    "DescribeInstances": "cvm",
    "DescribeRenewInstances": "billing",
    "DescribeCostSummaryByResource": "billing",
    "SearchResources": "cloudrc",
    "GetMonitorData": "monitor",
    "DescribeDisks": "cbs",
}
VERSIONS.update(vpc="2017-03-12", lighthouse="2020-03-24", clb="2018-03-17", cdb="2017-03-20")
ACTIONS.update(
    DescribeSnapshots="cbs",
    DescribeAddresses="vpc",
    DescribeLightInstances="lighthouse",
    DescribeLoadBalancers="clb",
    DescribeDBInstances="cdb",
)
SCHEMA = 3


def read(keys, action, params, region=""):
    service = ACTIONS[action]
    profile = ClientProfile()
    profile.httpProfile.reqTimeout = 12
    c = CommonClient(service, VERSIONS[service], Credential(*keys), region, profile)
    for attempt in range(2):
        try:
            return c.call_json("DescribeInstances" if service == "lighthouse" else action, params)[
                "Response"
            ]
        except Exception as e:
            if attempt or str(getattr(e, "code", "")).startswith(
                ("Auth", "Unauthorized", "Unsupported", "InvalidParameter")
            ):
                raise
            time.sleep(1.2)


def by_token(keys, action, field):
    token = None
    seen = set()
    result = []
    for _ in range(1000):
        args = {"MaxResults": 100}
        if token:
            args["NextToken"] = token
        page = read(keys, action, args)
        result.extend(page[field] or [])
        token = page.get("NextToken")
        if not token:
            return result
        if token in seen:
            raise ValueError("repeated page")
        seen.add(token)
    raise ValueError("incomplete list")


def by_offset(keys, action, field, region="", **params):
    result = []
    for _ in range(1000):
        page = read(keys, action, dict(params, Limit=100, Offset=len(result)), region)
        if page.get("Ready", 1) != 1:
            raise ValueError("not ready")
        rows = page[field] or []
        result.extend(rows)
        total = page.get("TotalCount", page.get("RecordNum", page.get("Total")))
        if len(result) == total:
            return result
        if not rows or total is None or len(result) > total:
            break
        time.sleep(0.35)
    raise ValueError("incomplete list")


def region_list(keys):
    return [r["Region"] for r in read(keys, "DescribeRegions", {})["RegionSet"]]


def cpu(keys, region, instances):
    end = datetime.now(CST).replace(minute=0, second=0, microsecond=0)
    windows = 7 * 24
    data = {}
    for i in range(0, len(instances), 8):
        ids = instances[i : i + 8]
        result = read(
            keys,
            "GetMonitorData",
            {
                "Namespace": "QCE/CVM",
                "MetricName": "CpuUsage",
                "Period": 3600,
                "StartTime": (end - timedelta(hours=windows)).isoformat(),
                "EndTime": end.isoformat(),
                "Instances": [
                    {"Dimensions": [{"Name": "InstanceId", "Value": item}]} for item in ids
                ],
            },
            region,
        )
        for item in result["DataPoints"]:
            ref = next(
                (d["Value"] for d in item["Dimensions"] if d["Name"].lower() == "instanceid"), None
            )
            values = sorted(x for x in item["Values"] if x is not None and 0 <= x <= 100)
            if ref in ids and len(values) >= math.ceil(0.8 * windows):
                data[ref] = {
                    "p95": round(values[math.ceil(len(values) * 0.95) - 1], 1),
                    "peak": round(values[-1], 1),
                    "samples": len(values),
                }
    return data


def cloud_zone(keys, region):
    rows = []
    failures = []
    try:
        instances = by_offset(keys, "DescribeInstances", "InstanceSet", region)
        ids = [r["InstanceId"] for r in instances if r["InstanceState"] == "RUNNING"]
        try:
            metrics = cpu(keys, region, ids) if ids else {}
        except Exception:
            metrics = {}
            failures.append("CPU")
        for r in instances:
            rows.append(
                dict(
                    ref=r["InstanceId"],
                    name=r.get("InstanceName"),
                    code="p_cvm",
                    product="云服务器CVM",
                    region=region,
                    zone=(r.get("Placement") or {}).get("Zone"),
                    state=r["InstanceState"],
                    expire=r.get("ExpiredTime"),
                    renew=r.get("RenewFlag"),
                    mode=r.get("InstanceChargeType"),
                    cpu=metrics.get(r["InstanceId"]),
                    source="CVM",
                )
            )
    except Exception:
        failures.append("CVM")
    try:
        disks = by_offset(keys, "DescribeDisks", "DiskSet", region)
        for r in disks:
            rows.append(
                dict(
                    ref=r["DiskId"],
                    name=r.get("DiskName"),
                    code="p_cbs",
                    product="云硬盘CBS",
                    region=region,
                    zone=(r.get("Placement") or {}).get("Zone"),
                    state=r.get("DiskState"),
                    expire=r.get("DeadlineTime"),
                    renew=r.get("RenewFlag"),
                    mode=r.get("DiskChargeType"),
                    source="CBS",
                    parent=r.get("InstanceId") if r.get("Portable") is False else None,
                )
            )
    except Exception:
        failures.append("CBS")
    return region, rows, failures


EXTRA = {
    "p_eip": (
        "EIP",
        "DescribeAddresses",
        "AddressSet",
        "AddressId",
        "AddressName",
        "AddressStatus",
        "公网 IP",
    ),
    "p_snapshot": (
        "快照",
        "DescribeSnapshots",
        "SnapshotSet",
        "SnapshotId",
        "SnapshotName",
        "SnapshotState",
        "云硬盘快照",
    ),
    "p_lighthouse": (
        "轻量",
        "DescribeLightInstances",
        "InstanceSet",
        "InstanceId",
        "InstanceName",
        "InstanceState",
        "轻量应用服务器",
    ),
    "p_clb": (
        "CLB",
        "DescribeLoadBalancers",
        "LoadBalancerSet",
        "LoadBalancerId",
        "LoadBalancerName",
        "Status",
        "负载均衡",
    ),
    "p_cdb": (
        "MySQL",
        "DescribeDBInstances",
        "Items",
        "InstanceId",
        "InstanceName",
        "Status",
        "云数据库MySQL",
    ),
}


def extra(keys, code, region):
    source, action, field, ref, name, status, product = EXTRA[code]
    rows = []
    records = by_offset(keys, action, field, region)
    if code == "p_eip":
        # Tencent lists ordinary public addresses separately from elastic addresses.
        records += by_offset(
            keys, action, field, region, Filters=[dict(Name="address-type", Values=["WanIp"])]
        )
        records = list({r[ref]: r for r in records}.values())
    for r in records:
        if code == "p_snapshot" and r.get("SnapshotType") == "SHARED_SNAPSHOT":
            continue
        state = r.get(status)
        if code == "p_cdb":
            state = {0: "CREATING", 1: "RUNNING", 4: "ISOLATING", 5: "ISOLATED"}.get(
                state, str(state)
            )
        if code == "p_clb":
            state = {1: "RUNNING", 0: "CREATING"}.get(state, str(state))
        rows.append(
            dict(
                ref=r[ref],
                name=r.get(name),
                source=source,
                code=code,
                product=product,
                region=region,
                state="ARREARS" if r.get("IsArrears") is True else state,
                zone=r.get("Zone"),
                expire=r.get("ExpiredTime") or r.get("DeadlineTime"),
                mode=r.get("InstanceChargeType"),
                renew=r.get("RenewFlag") if code == "p_lighthouse" else None,
            )
        )
    return rows


def inventory(account, history=None):
    keys = account.keys
    if (
        not keys
        or account.paused
        or "bill" not in account.scopes
        or not account.name.startswith("xiong")
    ):
        raise ValueError("scope")
    period = periods()[-1]
    result = {
        "period": period,
        "at": int(time.time()),
        "failures": {},
        "regions": [],
        "sources": {},
        "schema": SCHEMA,
    }

    def failed(task, e):
        code = getattr(e, "code", "")
        result["failures"][task] = (
            "服务未开通" if code == "UnsupportedOperation.ServiceNotActivated" else "查询未完成"
        )

    try:
        consumed = by_offset(
            keys,
            "DescribeCostSummaryByResource",
            "Data",
            BeginTime=period,
            EndTime=period,
            NeedRecordNum=1,
        )
        money = defaultdict(Decimal)
        content = {}
        for x in consumed:
            ref = x.get("ResourceId") or x.get("ResourceName") or "未分配"
            k = (x.get("BusinessCode"), ref, x.get("RegionName"), x.get("PayModeName"))
            money[k] += Decimal(str(x["RealTotalCost"]))
            content[k] = dict(
                ref=ref,
                name=x.get("ResourceName"),
                code=k[0],
                region=k[2],
                mode=k[3],
                product=x.get("BusinessCodeName"),
                source="消耗",
            )
        result["sources"]["消耗"] = [dict(r, used=fen(money[k])) for k, r in content.items()]
    except Exception as e:
        failed("消耗", e)
    try:
        renewal = by_token(keys, "DescribeRenewInstances", "InstanceList")
        result["sources"]["续费"] = [
            dict(
                ref=r["InstanceId"],
                name=r.get("InstanceName"),
                code=r.get("ProductCode"),
                product=r.get("ProductName"),
                region=r.get("RegionCode"),
                state=r.get("Status"),
                renew=r.get("RenewFlag"),
                expire=r.get("ExpireTime"),
                mode="包年包月",
                source="续费",
            )
            for r in renewal
        ]
    except Exception as e:
        failed("续费", e)
    if "instances" not in account.scopes:
        result["failures"]["实例"] = "已暂停"
        return result
    try:
        records = by_token(keys, "SearchResources", "Resources")
        result["sources"]["资源中心"] = [
            dict(
                ref=r["ResourceId"],
                name=r.get("ResourceAlias"),
                product=r.get("ResourceType"),
                region=r.get("RegionCode"),
                zone=r.get("ZoneCode"),
                expire=r.get("ExpireTime"),
                source="资源中心",
                mode={"0": "按量计费", "1": "包年包月", "2": "预留实例"}.get(str(r.get("PayMode"))),
            )
            for r in records
            if str(r.get("PayMode")) in ("0", "1", "2")
        ]
    except Exception as e:
        failed("资源中心", e)
    try:
        regions = region_list(keys)
        if not regions:
            raise ValueError
        result["regions"] = regions
        with ThreadPoolExecutor(max_workers=4) as pool:
            for reg, rows, failures in pool.map(lambda r: cloud_zone(keys, r), regions):
                for service in ("CVM", "CBS", "CPU"):
                    if service in failures:
                        result["failures"][service + " " + reg] = "查询未完成"
                    elif service != "CPU":
                        result["sources"][service + " " + reg] = [
                            r for r in rows if r["source"] == service
                        ]
            observed = {
                (r.get("code"), region_name(r.get("region")))
                for src in result["sources"].values()
                for r in src
            }
            for bill in (history or {}).values():
                for line in bill.get("lines", []):
                    if len(line) > 5 and line[5]:
                        observed.add((line[5].get("code"), region_name(line[5].get("region"))))
            aliases = {region_name(reg): reg for reg in regions}
            observed.update({("p_eip", label) for code, label in observed if code == "p_cvm"})
            jobs = {}
            for code, label in observed:
                if code in EXTRA and label in aliases:
                    region = aliases[label]
                    jobs[EXTRA[code][0] + " " + region] = pool.submit(extra, keys, code, region)
            for source, future in jobs.items():
                try:
                    result["sources"][source] = future.result()
                except Exception as e:
                    failed(source, e)
    except Exception as e:
        failed("地域", e)
    return result
