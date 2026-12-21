from tencentcloud.billing.v20180709 import billing_client
from tencentcloud.billing.v20180709 import models as bill
from tencentcloud.common.credential import Credential
from tencentcloud.cvm.v20170312 import cvm_client
from tencentcloud.cvm.v20170312 import models as cvm

from cloudops.providers.common import env, fen


def read(info, kind, today):
    cred = Credential(env(info["ak"]), env(info["sk"]))
    region = info["region"]
    if kind == "instances":
        client = cvm_client.CvmClient(cred, region)
        assets, signals = [], []
        while True:
            req = cvm.DescribeInstancesRequest()
            req.Limit = 100
            req.Offset = len(assets)
            page = client.DescribeInstances(req)
            for x in page.InstanceSet:
                assets.append({"resource": x.InstanceId, "expires": x.ExpiredTime})
                if x.InstanceId in info.get("always_on", []):
                    signals.append(
                        {
                            "resource": x.InstanceId,
                            "rule": "instance",
                            "bad": x.InstanceState != "RUNNING",
                        }
                    )
            if len(assets) >= page.TotalCount:
                break
            if not page.InstanceSet:
                raise ValueError("incomplete page")
        return {"assets": assets, "signals": signals}
    client = billing_client.BillingClient(cred, region)
    if kind == "balance":
        return {
            "balance": int(
                client.DescribeAccountBalance(bill.DescribeAccountBalanceRequest()).RealBalance
            )
        }
    if kind != "bill":
        raise ValueError(kind)
    req = bill.DescribeBillSummaryByPayModeRequest()
    req.BeginTime = today.strftime("%Y-%m-01 00:00:00")
    req.EndTime = today.strftime("%Y-%m-%d 23:59:59")
    page = client.DescribeBillSummaryByPayMode(req)
    return {
        "spent": sum(fen(x.RealTotalCost) for x in page.SummaryOverview),
        "period": today.strftime("%Y-%m"),
    }
