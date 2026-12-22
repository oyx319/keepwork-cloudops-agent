"""Join account-local billing evidence to inventory without adding amortised costs to invoices."""

import re
from datetime import datetime

from cloudops.agents.engine import CST

REGIONS = {
    "ap-guangzhou": "广州",
    "ap-beijing": "北京",
    "ap-shanghai": "上海",
    "ap-chengdu": "成都",
    "ap-nanjing": "南京",
    "ap-hongkong": "中国香港",
    "ap-singapore": "新加坡",
    "na-ashburn": "弗吉尼亚",
    "na-siliconvalley": "硅谷",
    "ap-others": "其他",
    "ap-tokyo": "东京",
    "eu-frankfurt": "法兰克福",
    "ap-seoul": "首尔",
    "ap-bangkok": "曼谷",
    "ap-jakarta": "雅加达",
    "na-toronto": "多伦多",
    "sa-saopaulo": "圣保罗",
    "ap-mumbai": "孟买",
    "ap-shanghai-fsi": "上海金融",
    "ap-shenzhen-fsi": "深圳金融",
    "ap-beijing-fsi": "北京金融",
    "ap-chongqing": "重庆",
    "ap-taipei": "中国台北",
    "eu-moscow": "莫斯科",
    "me-saudi-arabia": "沙特阿拉伯",
}


def region_name(value):
    if not value:
        return "未标注"
    label = re.search(r"[（(]([^）)]+)[）)]", value)
    return label[1] if label else REGIONS.get(value, value)


MODES = {
    "PREPAID": "包年包月",
    "POSTPAID_BY_HOUR": "按量计费",
    "POSTPAID": "按量计费",
    "SPOTPAID": "竞价实例",
}
AUTO = {"NOTIFY_AND_AUTO_RENEW", "AUTO_RENEW"}
MANUAL = {"NOTIFY_AND_MANUAL_RENEW", "MANUAL_RENEW"}
OFF = {"DISABLE_NOTIFY_AND_MANUAL_RENEW", "DISABLE_NOTIFY_AND_AUTO_RENEW"}


def timestamp(value):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        dt = dt.astimezone(CST) if dt.tzinfo else dt.replace(tzinfo=CST)
        return dt if dt.year > 2000 else None
    except (ValueError, OverflowError):
        return None


def identify(history, inventory, months, now=None, provider="tencent"):
    now = now or datetime.now(CST)
    items = {}
    missed = {}

    def join(item, source):
        region = (
            region_name(item.get("region"))
            if provider == "tencent"
            else item.get("region") or "未标注"
        )
        ref = item.get("ref") or "未分配"
        code = item.get("code") or item.get("product") or "未知"
        key = (code, region, ref)
        if source == "资源中心":
            matches = [x for x in items if x[1:] == key[1:]]
            if len(matches) == 1 and ref != "未分配":
                key = matches[0]
        asset = items.setdefault(
            key,
            dict(
                code=key[0],
                region=region,
                ref=ref,
                product=item.get("product") or code,
                name="",
                kind=item.get("kind", "资源"),
                provider=provider,
                zones=[],
                modes=[],
                actions=[],
                sources=[],
                bills={},
                warnings=[],
            ),
        )
        if source not in asset["sources"]:
            asset["sources"].append(source)
        for key, name in (("mode", "modes"), ("zone", "zones"), ("action", "actions")):
            val = item.get(key)
            for v in val if isinstance(val, list) else [val]:
                if v and isinstance(v, str):
                    v = MODES.get(v, v) if key == "mode" else v
                    if v not in asset[name]:
                        asset[name].append(v)
        for key in ("name", "renew", "expire", "state", "cpu", "parent"):
            if source == "资源中心" and asset.get(key):
                continue
            if item.get(key) and (
                key != "state" or item[key] != "NORMAL" or not asset.get("state")
            ):
                asset[key] = item[key]
        return asset

    for m in months:
        for row in history.get(m, {}).get("lines", []):
            product, ref, kind, amount, alias, *extra = row
            meta = extra[0] if extra and extra[0] else {}
            if kind == "差额" or meta.get("code") == "billVirtualId":
                missed[m] = missed.get(m, 0) + amount
                continue
            a = join(dict(meta, ref=ref, name=alias, product=product, kind=kind), "账单")
            a["bills"][m] = a["bills"].get(m, 0) + amount
    sources = inventory.get("sources", {})
    for group in sorted(
        sources,
        key=lambda k: 0 if k == "消耗" else 2 if k == "续费" else 3 if k == "资源中心" else 1,
    ):
        for row in sources[group]:
            if row.get("code") == "billVirtualId":
                continue
            if group == "消耗" and inventory.get("period") != months[-1]:
                continue
            a = join(row, row["source"])
            if "used" in row:
                a["used"] = a.get("used", 0) + row["used"]
            if (
                group in inventory["failures"]
                or ("CPU " + str(row.get("region"))) in inventory["failures"]
            ):
                a["stale"] = True
    for a in items.values():
        assess(a, history, months, now)
    return {"assets": list(items.values()), "adjustments": missed}


def assess(a, history, months, now):
    warnings = a["warnings"]

    def risk(level, kind, title, action):
        warnings.append(dict(level=level, kind=kind, title=title, action=action))

    sources = a["sources"]
    state = a.get("state")
    current = months[-1]
    live = any(s not in ("账单", "续费", "消耗") for s in sources)
    a["evidence"] = (
        "实例清单"
        if live
        else "续费清单"
        if "续费" in sources
        else "本月消耗"
        if "消耗" in sources
        else "本月账单"
        if current in a["bills"]
        else "历史账单"
    )
    a["direct"] = any(a["bills"].values()) or bool(a.get("used")) or "续费" in sources
    a["coverage"] = "instance" if live else "renewal" if "续费" in sources else "finance"
    if (
        a["direct"]
        and a["coverage"] == "finance"
        and "消耗" not in sources
        and not any(
            amount and not history[m].get("error") and not history[m].get("stale")
            for m, amount in a["bills"].items()
        )
    ):
        a["stale"] = True
    fiscal = a["provider"] != "tencent" and not live
    if (
        fiscal
        and current not in a["bills"]
        and months[-2] in a["bills"]
        and history.get(current, {}).get("total") is None
    ):
        a["evidence"] = "上月账单"
    expiry = timestamp(a.get("expire"))
    flag = a.get("renew")
    a["renewal"] = (
        "随主机"
        if a.get("parent") and "续费" not in sources
        else "快照保留"
        if "快照" in sources
        else "自动续费"
        if flag in AUTO
        else "手动续费"
        if flag in MANUAL
        else "已关闭提醒"
        if flag in OFF
        else "待核实"
        if expiry or "包年包月" in a["modes"]
        else "—"
    )
    if expiry:
        a["expire"] = expiry.strftime("%Y-%m-%d %H:%M")
        days = (expiry.date() - now.date()).days
        a["days"] = days
        if a["renewal"] == "快照保留":
            if days <= 3:
                risk(
                    1,
                    "备份",
                    "快照保留期将结束",
                    "核对恢复点和最近一次成功备份。确认保留策略是否符合业务要求。",
                )
        elif a["renewal"] == "随主机":
            if days <= 30:
                risk(1, "关联", "随主机到期", "请与关联主机一起核对续费和数据备份，避免重复购买。")
        elif expiry <= now:
            risk(3, "到期", "已过到期时间", "核实续费结果、服务状态和数据保留期限。")
        elif days <= 30:
            if flag in AUTO:
                risk(
                    2 if days <= 7 else 1,
                    "到期",
                    "自动续费待扣款",
                    "核对账号余额、扣款日和续费周期。",
                )
            else:
                risk(
                    3 if days <= 7 else 2,
                    "到期",
                    a["renewal"] + " · " + (str(days) + " 天后到期" if days else "今天到期"),
                    "确认业务负责人、续费金额和备份。若继续使用，请在到期前完成审批并核对续费结果。",
                )
        elif flag in OFF:
            risk(1, "到期", "已关闭续费提醒", "核对是否计划到期释放，并单独设置复核日期。")
    else:
        a.pop("expire", None)
        if "快照" in sources:
            risk(
                1,
                "优化",
                "快照未标明到期日",
                "核对长期保留需要、保留策略与近期恢复测试，避免重复存储。",
            )
        elif "包年包月" in a["modes"] and (
            "续费" in sources or live or not any("按量" in m for m in a["modes"])
        ):
            risk(1, "核验", "缺少到期日", "确认资源是否有效、是否包含在其他套餐以及续费方式。")
    if a.get("stale"):
        risk(2, "核验", "采集未完成", "部分字段来自上次快照，重新同步后复核。")
    if fiscal and a["direct"] and not a.get("stale"):
        risk(
            1,
            "核验",
            "仅有财务证据",
            "核对对应产品与计费分组。没有实例清单，无法确认运行状态、到期时间或闲置情况。",
        )
    if not live and "续费" not in sources and not fiscal:
        if a["evidence"] == "历史账单":
            risk(
                1,
                "核验",
                "仅历史记录",
                "核对停用、迁移或退费记录。没有近期账单不能证明资源已释放。",
            )
        elif a["direct"]:
            risk(
                1,
                "核验",
                "当前状态待核实",
                "通过对应产品控制台核对归属、计费方式和使用状态。账单可能按地域汇总。",
            )
        else:
            risk(1, "核验", "零费用计费项", "核对有效期或后续计费条件，未计入已付资源数。")
    if state in (
        "ISOLATED",
        "EXPIRED",
        "SHUTDOWN",
        "ARREARS",
        "TORECYCLE",
        "RECYCLE",
        "ARREAR",
        "ISOLATING",
    ):
        risk(3, "状态", "隔离或回收风险", "核实欠费、服务影响和数据恢复时间窗口。")
    if state in ("UNATTACHED", "UNBIND", "STOPPED"):
        risk(
            2,
            "优化",
            {"UNATTACHED": "云硬盘未挂载", "UNBIND": "公网 IP 未绑定", "STOPPED": "实例已关机"}[
                state
            ],
            "核对残余费用、依赖和保留需求。变更前先备份并获得审批。",
        )
    if a["code"] == "p_cvm" and state == "RUNNING":
        cpu = a.get("cpu")
        if not cpu:
            risk(1, "核验", "CPU 样本不足", "检查监控读取权限和采集连续性。")
        elif cpu["p95"] <= 10 and cpu["peak"] < 30:
            risk(
                2,
                "优化",
                "CPU 持续低负载",
                "核对内存、磁盘、网络、峰值时段和容灾职责后，评估续费降配。",
            )
        elif cpu["p95"] >= 85:
            risk(2, "性能", "CPU 持续高负载", "检查应用与队列延迟，评估容量与弹性空间。")
    for m, prior in [(months[-2], months[-3]), (current, months[-2])]:
        if not all(
            history.get(p, {}).get("total") is not None
            and not history[p].get("error")
            and not history[p].get("stale")
            for p in (prior, m)
        ):
            continue
        amount = a["bills"].get(m, 0)
        base = max(0, a["bills"].get(prior, 0))
        delta = amount - base
        if delta >= 10000 and delta * 100 >= base * 30:
            risk(
                2,
                "费用",
                ("本月已超上月" if m == current else m + " 费用增加")
                + " ¥"
                + format(delta / 100, ",.2f"),
                "核对新购、续费、退款和按量用量。仅比较账单，预付峰值不等于用量激增。",
            )
    if a["code"] in ("p_eip", "p_idc", "p_clb") and a["evidence"] != "历史账单":
        risk(
            1,
            "网络",
            "公网使用待复核" if a["code"] != "p_clb" else "负载均衡待复核",
            "核对关联业务、带宽峰值、访问范围和闲置计费。费用记录不能证明公网暴露。",
        )
    warnings.sort(key=lambda w: -w["level"])
    a["level"] = warnings[0]["level"] if warnings else 0
