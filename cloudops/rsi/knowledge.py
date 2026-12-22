"""Generate bounded playbook updates from verified cases, without copying private logs."""

import datetime as dt
import re
from hashlib import sha256
from pathlib import Path

import httpx

from cloudops.agents.rules import evaluate
from cloudops.providers.common import env
from cloudops.store import audit, encode, one

REPO = "oyx319/keepwork-cloudops-agent"
ROOT = "https://api.github.com/repos/" + REPO
SKILLS = {
    "http": "对比边缘与源站的状态码和响应字节数。源站未恢复前禁止清缓存。复测首屏脚本与页面。",
    "low_balance": "核对币种与余额单位、最近充值和月账单。通知费用负责人，不自动充值。",
    "expiry": "核对到期时间和归属，收到续费授权后重新采集到期时间。",
    "login": "核实异常登录告警的来源及审计记录，交由安全负责人复核。",
    "privilege": "复核授权变化与变更记录，禁止自动授予权限。",
    "alert": "交叉检查审计告警和关联资源，复测确认风险解除。",
    "capacity": "核对采样覆盖率与峰值，复查未来一周容量并审查扩容成本。",
    "idle": "核实高峰与单节点失效时的余量，保留回退方案。",
    "budget": "对照同一计费周期内的实际消费与预算，查明增长来源。",
    "trend": "核实可比账期与账单完整性，检查异常费用来源。",
}


def vectors(rule):

    def sample(fail):
        if rule == "http":
            return {"checks": [{"resource": "script", "status": 200, "bytes": 0 if fail else 200}]}
        if rule == "low_balance":
            return {"balance": 1 if fail else 500}
        if rule == "expiry":
            return {
                "assets": [
                    {"resource": "example", "expires": "2030-01-02" if fail else "2031-01-01"}
                ]
            }
        if rule in {"login", "privilege", "alert"}:
            return {"security": [{"resource": "example", "kind": rule, "risk": fail}]}
        if rule in {"capacity", "idle"}:
            return {
                "usage": [
                    {
                        "resource": "node",
                        "percent": [(98 if rule == "capacity" else 5) if fail else 50] * 4032,
                        "interval": 300,
                        "requests_checked": True,
                        "n_minus_one_safe": True,
                    }
                ]
            }
        if rule in {"budget", "trend"}:
            return {"spent": 400 if fail else 100, "period": "2030-01", "previous": 100}
        raise ValueError("unsupported replay")

    return [{"data": sample(fail), "expected": fail} for fail in (True, False)]


def replay(rule, cases):
    checks = []
    for case in cases:
        results = evaluate(
            case["data"], {"bill_limit": 200, "min_balance": 200}, dt.date(2030, 1, 1)
        )
        outcome = [f.bad for f in results if f.rule == rule]
        if outcome != [case["expected"]]:
            raise ValueError("regression")
        checks += outcome
    if set(checks) != {True, False}:
        raise ValueError("missing negative or positive control")


def build(store, ref):
    with store.tx() as db:
        inc = one(db, "incidents", ref)
        if inc["state"] != "resolved":
            raise ValueError("not verified")
        if db.execute(
            "SELECT 1 FROM actions WHERE incident=? AND state IN ('unknown','submitted','running')",
            (ref,),
        ).fetchone():
            raise ValueError("unverified changes")
    rule = inc["rule"]
    if rule not in SKILLS:
        raise ValueError("no reviewed template")
    cases = vectors(rule)
    replay(rule, cases)
    tag = sha256(ref.encode()).hexdigest()[:16]
    minutes = max(0, inc["updated"] - inc["opened"]) // 60
    hint = (
        "先合并重复告警并检查持续时间。" if inc["repeats"] > 1 else "复核首次告警并排查瞬时波动。"
    )
    if minutes >= 30:
        hint += "长时间未恢复时升级到值班负责人。"
    title = f"{rule} · {tag}"
    path = Path("skills") / rule / "SKILL.md"
    guide = (
        path.read_text(encoding="utf8")
        if path.exists()
        else f"---\nname: {rule}\ndescription: {SKILLS[rule]}\n---\n# {rule}\n"
    )
    if tag not in guide:
        guide += f"\n## 复盘 {tag}\n\n{hint}{SKILLS[rule]}\n"
    report = f"# {title}\n\n规则触发后已复测恢复。持续约 {minutes} 分钟，累计 {inc['repeats']} 次观测。\n\n{hint}{SKILLS[rule]}\n\n合成样本已通过正常与异常两组回放。根因及修复动作由审核人核实。\n"
    return {
        f"skills/{rule}/SKILL.md": guide,
        f"docs/cases/{tag}.md": report,
        f"tests/replays/{rule}-{tag}.json": encode(cases) + "\n",
    }


class GitHub:
    def __init__(self, client=None):
        self.client = client or httpx.Client(
            base_url=ROOT + "/",
            headers={"Authorization": "Bearer " + env("RSI_GITHUB_TOKEN")},
            timeout=15,
        )

    def request(self, method, path, **kw):
        r = self.client.request(method, path, **kw)
        r.raise_for_status()
        return r.json()

    def propose(self, ref, files):
        def get(path):
            return self.request("GET", path)

        def post(path, **payload):
            return self.request("POST", path, json=payload)

        # Visibility can change after an operator enables proposals. Fail closed
        # before creating a remote object containing local incident material.
        target = get(ROOT)
        if (
            target.get("full_name") != REPO
            or target.get("private") is not True
            or target.get("visibility") != "private"
        ):
            raise PermissionError("RSI proposals require a matching private repository")
        base = get("git/ref/heads/main")["object"]["sha"]
        if env("RELEASE_SHA") != base:
            raise ValueError("refresh release before proposing")
        branch = "rsi/" + sha256(ref.encode()).hexdigest()[:16]
        tree = post(
            "git/trees",
            base_tree=get("git/commits/" + base)["tree"]["sha"],
            tree=[
                {"path": k, "mode": "100644", "type": "blob", "content": v}
                for k, v in files.items()
            ],
        )
        head = post(
            "git/commits",
            message="docs: add verified incident replay",
            tree=tree["sha"],
            parents=[base],
        )
        post("git/refs", ref="refs/heads/" + branch, sha=head["sha"])
        return post(
            "pulls",
            title="复盘与运维技能更新 · " + branch,
            head=branch,
            base="main",
            body="请核验脱敏、回放结果、处置建议与权限边界。",
        )["number"]

    def export(self, number, reviewers, out):
        if not str(number).isdigit():
            raise ValueError("PR number")
        path = f"pulls/{number}"
        pr = self.request("GET", path)
        sha = pr.get("merge_commit_sha")
        head = pr["head"]["sha"]
        branch = pr["head"]["ref"]
        if (
            not pr["merged"]
            or pr["base"]["ref"] != "main"
            or not re.fullmatch(r"rsi/[0-9a-f]{16}", branch)
        ):
            raise ValueError("not merged")
        reviews = self.request("GET", path + "/reviews?per_page=100")
        if len(reviews) >= 100:
            raise ValueError("review list requires manual check")
        states = {
            r["user"]["login"]: r["state"]
            for r in reviews
            if r["commit_id"] == head and r["state"] != "COMMENTED"
        }
        if not any(states.get(user) == "APPROVED" for user in reviewers):
            raise PermissionError()
        if sha != env("RELEASE_SHA"):
            raise ValueError("release mismatch")
        tag = branch.split("/")[1]
        link = f"https://github.com/{REPO}/blob/{sha}/docs/cases/{tag}.md"
        dest = Path(out) / f"rsi-{tag}.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(
            f"# 已审核的运维复盘 {tag}\n\n本次发布包含运维手册修订和回放样本。详见[已审核版本]({link})。\n",
            encoding="utf8",
        )
        return dest


def improve(store, cfg, github=None):
    root = Path(cfg.get("runtime", "runtime")) / "drafts"
    with store.tx() as db:
        ids = [
            x[0]
            for x in db.execute("""SELECT id FROM incidents WHERE state='resolved'
        AND NOT EXISTS(SELECT 1 FROM audit WHERE ref=incidents.id AND event IN ('rsi_pr','rsi_review','rsi_manual','rsi_pending'))""")
        ]
    for ref in ids:
        try:
            files = build(store, ref)
        except ValueError:
            with store.tx() as db:
                if db.execute(
                    "SELECT 1 FROM actions WHERE incident=? AND state IN ('unknown','submitted','running')",
                    (ref,),
                ).fetchone():
                    continue
                audit(db, "rsi", ref, "rsi_manual", "需人工编写回放或检查测试")
            continue
        for name, data in files.items():
            path = root / ref / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data, encoding="utf8")
        state, detail = "rsi_review", "本地待审"
        if cfg.get("publish_pr"):
            with store.tx() as db:
                audit(db, "rsi", ref, "rsi_pending")
            try:
                state, detail = "rsi_pr", str((github or GitHub()).propose(ref, files))
            except Exception:
                state, detail = "rsi_manual", "核对远端分支及 PR，禁止重复提交"
        with store.tx() as db:
            audit(db, "rsi", ref, state, detail)
