import { call as fetch } from "./session.js";

export function learningPanel({
  icon,
  esc,
  api,
  btn,
  pill,
  card,
  section,
  soft,
  table,
  row,
  time,
  open,
  render,
  toast,
  drawer,
}) {
  let state,
    loading = false,
    last = 0;
  const actionButton = (text, action, c = "btn") =>
    btn(text, "learn-" + action, "", c);
  const statuses = {
    pending: ["待审核", "blue"],
    candidate: ["已保留候选", "green"],
    returned: ["已退回", "gray"],
  };
  function badge(d) {
    const [label, color] = statuses[d.state] || statuses.pending;
    return pill(d.changed ? "变更待复核" : label, d.changed ? "orange" : color);
  }
  const key = (d) => [d.id, d.digest, d.version].join(".");
  function controls(d) {
    const decision = (label, state, style = "btn") =>
      btn(label, "draft-" + state, key(d), style);
    const pending = d.state === "pending";
    const actions = pending
      ? (d.ready
          ? decision("保留为本机候选", "candidate", "btn primary")
          : "") + decision("退回", "returned")
      : decision("重新审核", "pending");
    const check = d.valid ? "草案、技能和正反样本一致" : "未通过文件核对";
    return `<div class="stack"><div class="line">${badge(d)}<small>${d.reviewed ? time(d.reviewed) : check}</small></div>${d.issue ? soft("暂不能保留候选", esc(d.issue)) : ""}
      <small>审核绑定此版本的三个文件。保留候选会在本机保存副本，不会替换运行中的技能、修改云资源或发布到 GitHub 和知识库。</small>
      <div class="tools">${actions}</div></div>`;
  }
  async function decide(drafts, token, state) {
    const d = drafts.find((x) => key(x) === token);
    if (!d) {
      toast("审核状态已变，请重新打开草案");
      return;
    }
    const r = await fetch(
      "/console/learning/drafts/" + encodeURIComponent(d.id),
      {
        method: "POST",
        headers: { "X-CloudOps": "local", "Content-Type": "application/json" },
        body: JSON.stringify({ version: d.version, digest: d.digest, state }),
        signal: AbortSignal.timeout(8000),
      },
    );
    const result = await r.json();
    if (drawer.querySelector('[data-act="draft-' + state + '"]'))
      drawer.close();
    toast(
      r.ok
        ? statuses[result.state][0] + " · 仅本机记录"
        : typeof result.detail === "string"
          ? result.detail
          : "请刷新后重试",
    );
  }
  async function load(force = false) {
    if (loading || (!force && state && Date.now() - last < 13000)) return false;
    try {
      const data = await api("/console/learning");
      const changed = JSON.stringify(state) !== JSON.stringify(data);
      state = data;
      last = Date.now();
      return changed;
    } catch {
      state = null;
      return true;
    }
  }
  function mark(rule, quick) {
    const d = state?.details[rule];
    if (d?.issues.length) return pill(esc(d.issues[0]), "red");
    if (d) return pill(d.passed + " / " + d.total + " 通过", "green");
    return quick ? pill(quick.passed + " 个基础样本通过", "blue") : "待回放";
  }
  function header() {
    if (!state) return section("暂未取得回放版本，请刷新后重试。");
    const now = state.current ? state.history[0] : null;
    const total = Object.values(state.details).reduce(
      (sum, x) => sum + x.issues.length,
      0,
    );
    const checks = card(
      "技能验证",
      section(`<div class="line"><h3>${now ? now.passed + " / " + now.total + " 个样本通过" : "等待本版回放"}</h3>${pill(state.passed ? "通过" : now ? "需修订" : "待验证", state.passed ? "green" : now ? "red" : "orange")}</div>
    <div class="learn-track"><i style="width:${now ? (100 * now.passed) / now.total : 0}%"></i></div>
    <small>版本 ${esc(state.revision.slice(0, 12))} · ${now ? time(now.at) : "暂无结果"}${total ? " · " + total + " 个问题" : ""}</small>
    <div class="tools">${actionButton(icon("play") + (loading ? "回放中…" : "回放全部"), "run", "btn primary")}${actionButton("验证历史", "history", "link")}</div>`),
    );
    const sync = card(
      "个人第二大脑",
      section(`<div class="line"><h3>CloudOps 项目页</h3>${pill(state.synced ? "已同步" : state.passed ? "待本机同步" : "等待回放", state.synced ? "green" : "orange")}</div>
     <p>只交接技能核查方法和回放结果。事件详情、账单、草案与模型输出留在本机。</p>
     <div class="line"><small>${state.synced ? "最近回执 " + time(state.synced) : "未向团队和 GitHub 发布"}</small>${actionButton("查看交接范围", "packet", "link")}</div>`),
    );
    return `<div class="op-grid links-grid learn-grid">${checks}${sync}</div>`;
  }
  async function action(k) {
    if (k === "history")
      return open(
        "验证历史",
        table(
          "运行时间 版本 通过样本",
          state.history.map((r) =>
            row([
              time(r.at),
              esc(r.revision.slice(0, 12)),
              r.passed + " / " + r.total,
            ]),
          ),
        ),
      );
    if (k === "packet") {
      let report = soft("等待验证", "当前技能版本通过全量回放后才能交接。");
      if (state.passed) {
        const m = await api("/console/learning/packet");
        report =
          soft(
            "交接内容",
            "个人项目页面、目录和追加记录由本机脚本更新。不会连接公司知识库，容器无法访问笔记目录。",
          ) +
          table(
            "技能标识 样本数",
            Object.entries(m.checks).map(([k, v]) => row([esc(k), v])),
          ) +
          "<p>在项目目录运行以下命令，按提示输入管理员或运维账号及密码以预览差异。核对后追加 --apply，再刷新本页面。</p><pre>python deploy/sync_brain.py --root &lt;个人脑目录&gt;</pre>";
      }
      return open("第二大脑交接", report);
    }
    if (loading) return;
    loading = true;
    render();
    try {
      state = await api("/console/learning/verify", true);
      last = Date.now();
      toast(
        state.passed ? "全部技能已通过回放" : "有未通过的规则，请查看技能列表",
      );
    } finally {
      loading = false;
      render();
    }
  }
  return { load, mark, header, action, badge, controls, decide };
}
