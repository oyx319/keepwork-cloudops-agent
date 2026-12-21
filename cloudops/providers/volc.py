import volcenginesdkbilling as bill
import volcenginesdkcore as core
import volcenginesdkecs as ecs

from cloudops.providers.common import env, fen


def pages(fetch, attr):
    token = None
    seen = set()
    count = 0
    while True:
        page = fetch(token)
        rows = getattr(page, attr)
        count += len(rows)
        yield from rows
        token = page.next_token
        if not token:
            total = getattr(page, "total", None) or getattr(page, "total_count", None)
            if total and count < total:
                raise ValueError("incomplete page")
            return
        if token in seen:
            raise ValueError("repeated page")
        seen.add(token)


def read(info, kind, today):
    c = core.Configuration()
    c.ak, c.sk, c.region = env(info["ak"]), env(info["sk"]), info["region"]
    api = core.ApiClient(c)
    if kind == "instances":
        client = ecs.ECSApi(api)
        items = pages(
            lambda token: client.describe_instances(
                ecs.DescribeInstancesRequest(max_results=100, next_token=token), _request_timeout=15
            ),
            "instances",
        )
        return {"assets": [{"resource": x.instance_id, "expires": x.expired_at} for x in items]}
    client = bill.BILLINGApi(api)
    if kind == "balance":
        balance = client.query_balance_acct(bill.QueryBalanceAcctRequest(), _request_timeout=15)
        if getattr(balance, "currency", None) not in (None, "CNY", "RMB"):
            raise ValueError("configure CNY accounts only")
        return {"balance": fen(balance.available_balance)}
    if kind != "bill":
        raise ValueError(kind)
    period = today.strftime("%Y-%m")
    items = pages(
        lambda token: client.list_bill_overview_by_prod(
            bill.ListBillOverviewByProdRequest(
                bill_period=period, max_results=100, next_token=token
            ),
            _request_timeout=15,
        ),
        "list",
    )
    return {"period": period, "spent": sum(fen(x.payable_amount) for x in items)}
