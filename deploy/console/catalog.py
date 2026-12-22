"""Allowlisted, non-operational material for the personal knowledge base.

This module has no application imports. Never put an incident, a resource, a model
response, company metrics or a deployment-specific endpoint into this catalog.
"""

import hashlib
import json

CATALOG = {
    "http": ("服务可用性", "同步核查边缘和源站的状态码、内容长度与关键脚本，先排除空响应。"),
    "low_balance": ("可用余额", "核对币种、单位与扣款日。余额预警只能转交费用负责人。"),
    "expiry": (
        "到期复核",
        "按北京时间区分已到期与未来 3、7、30 天内到期。区分独立续费、关联磁盘和快照，复核扣款和续期结果。",
    ),
    "login": ("异常登录", "核对审计证据、身份和时间。缺少安全数据时保留待核验状态。"),
    "privilege": ("权限变化", "对照授权范围和变更单，提交安全负责人复核。"),
    "alert": ("安全告警", "区分可观测风险与未覆盖项。账单记录无法证明端口暴露或实例存活。"),
    "capacity": ("容量", "评估采样覆盖和业务峰值，结合请求耗时检查容量。"),
    "idle": (
        "资源优化",
        "先核对监控时间与覆盖率，再检查峰值、容灾职责和业务依赖。财务记录无法证明资源闲置。",
    ),
    "budget": (
        "双层预算",
        "公司总预算与单账号限额独立比较。待出账、过期和暂停的数据应单列，缺失金额不能补零。",
    ),
    "trend": (
        "费用变化",
        "按账号、产品、地域和计费标识归集。只比较有效账期，单列对账差额。消耗、续费登记不能与账单相加。",
    ),
}
SCHEMA = 1
SOURCE = "https://github.com/oyx319/keepwork-cloudops-agent"


def catalog_version():
    return hashlib.sha256(json.dumps(CATALOG, sort_keys=True).encode()).hexdigest()
