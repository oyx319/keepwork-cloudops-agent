import { accountKeys } from "./operations.js";
import { call as fetch } from "./session.js";
import { modelUI } from "./models.js";
import { clouds, skillNames } from "./data.js";

const roleLabels = {
  admin: "管理员",
  ops: "运维",
  finance: "财务",
  viewer: "观察员",
};
const options = (arr, val, label) =>
  arr
    .map(
      (k) =>
        `<option value="${k}" ${val === k ? "selected" : ""}>${label(k)}</option>`,
    )
    .join("");
export function integrations(
  {
    can,
    esc,
    icon,
    api,
    card,
    section,
    btn,
    pill,
    time,
    render,
    open,
    drawer,
    toast,
    soft,
    fields,
    table,
    row,
  },
  work,
) {
  let status,
    offline = false,
    role = "ops",
    scenario = "风险",
    proposal,
    answer,
    advice,
    loading = false,
    scope = "all",
    seq = 0,
    activeRequest = 0;
  const button = (label, act, id = "", cls = "btn") =>
    btn(label, "links-" + act, id, cls);
  const models = modelUI(
    { esc, icon, open, drawer, toast, soft, card, btn, pill, time },
    () => status.ai,
    async () => {
      advice = null;
      await load();
      render();
    },
  );
  async function load() {
    const tick = ++seq;
    try {
      const data = await api("/console/links");
      if (seq !== tick) return false;
      const changed =
        offline || JSON.stringify(data) !== JSON.stringify(status);
      if (status && data.ai.version !== status.ai.version) advice = null;
      status = data;
      offline = false;
      return changed;
    } catch {
      if (seq !== tick) return false;
      const c = !offline;
      offline = true;
      return c;
    }
  }
  async function post(path, payload) {
    const res = await fetch("/console/" + path, {
      method: "POST",
      redirect: "error",
      headers: { "X-CloudOps": "local", "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(105000),
    });
    if (!res.ok) throw Error(String(res.status));
    return res.json();
  }
  function robotSettings(ding) {
    const account = ding.credentials;
    if (!can("credentials"))
      return soft(
        "机器人凭据",
        (account?.storage_error
          ? "存储异常"
          : account?.configured
            ? "已加密保存"
            : "未配置") + " · 仅管理员可更改。",
      );
    if (!account || account.storage_error)
      return soft("机器人凭据不可用", "请检查原始密钥卷和数据卷。已暂停写入。");
    const locked = ding.mode !== "local";
    return `<div class="soft robot-identity"><div class="line"><h3>机器人凭据</h3>${account.encrypted ? pill("已加密", "green") : pill("未配置", "gray")}</div>
      <p class="link-caption">${locked ? "修改凭据前，请先关闭真实订阅。" : "仅加密保存到本机。保存后仍为本地回放，不会连接钉钉或发送消息。"}</p>
      ${locked ? "" : `<div class="tools">${button(account.configured ? "更换机器人凭据" : "配置机器人凭据", "robot-save")}${account.configured ? button("移除凭据", "robot-remove", "", "link bad") : ""}</div>`}</div>`;
  }
  function editRobot(remove) {
    const current = status.ding.credentials;
    const input = (id, title, optional = false) =>
      `<label class="field">${title}<input type="password" class="input" id="robot-${id}" autocomplete="new-password" spellcheck="false" autocapitalize="off" maxlength="512" ${optional ? "" : "required"}></label>`;
    open(
      remove
        ? "移除机器人凭据"
        : current.configured
          ? "更换机器人凭据"
          : "配置机器人凭据",
      soft(
        remove ? "仅移除本机配置" : "钉钉企业内部应用",
        remove
          ? "此操作不会吊销钉钉开放平台的密钥。现有配置移除后需要重新填写。"
          : "本机使用 AES-256-GCM 加密保存，不回显密钥。保存时不联网验证，也不会开启真实消息收发。",
      ) +
        `<form id="robot-credentials" autocomplete="off">${
          remove
            ? '<label class="scope"><input type="checkbox" required>确认移除本机机器人凭据</label>'
            : input("client_id", "Client ID（AppKey）") +
              input("client_secret", "Client Secret（AppSecret）") +
              input("robot_code", "Robot Code（选填）", true)
        }
          <button class="btn ${remove ? "bad" : "primary"}">${remove ? "确认移除" : "加密保存"}</button><p role="alert" class="bad"></p></form>`,
    );
    const form = drawer.querySelector("#robot-credentials");
    const clear = () =>
      form.querySelectorAll('input[type="password"]').forEach((el) => {
        el.value = "";
      });
    drawer.addEventListener("close", clear, { once: true });
    form.onsubmit = async (e) => {
      e.preventDefault();
      const submit = form.querySelector("button");
      if (submit.disabled) return;
      const payload = { revision: current.revision };
      if (remove) payload.confirmed = true;
      else
        for (const key of ["client_id", "client_secret", "robot_code"])
          payload[key] = form.querySelector("#robot-" + key).value.trim();
      clear();
      submit.disabled = true;
      try {
        await post(
          "stream/credentials/" + (remove ? "remove" : "save"),
          payload,
        );
      } catch (err) {
        form.querySelector("[role=alert]").textContent =
          err.message === "400"
            ? "请检查凭据格式。"
            : err.message === "409"
              ? "配置已变动或真实订阅正在运行，请刷新后核对。"
              : "操作未完成，请检查本机加密存储。";
        submit.disabled = false;
        return;
      }
      if (drawer.contains(form)) drawer.close();
      await load();
      render();
      toast(remove ? "已移除本机机器人凭据" : "已加密保存，真实发送仍关闭");
    };
  }
  function details(result) {
    const { facts, tips, text, ok, model, rules, at, error, cached } = result;
    const factsHTML = fields(
      Object.fromEntries(
        Object.entries(facts).map(([k, v]) => [
          esc(k),
          esc(
            typeof v === "object"
              ? Object.entries(v)
                  .map(([key, val]) => key + " " + val)
                  .join(" · ") || "未触发"
              : typeof v === "boolean"
                ? v
                  ? "是"
                  : "否"
                : v,
          ),
        ]),
      ),
    );
    return `<div class="stack">
    <div class="line">${pill(ok ? "模型建议" : "规则建议", ok ? "blue" : "orange")}<small>${ok ? esc(model) + " · " : ""}${time(at)}${cached ? " · 缓存" : ""}</small></div>
    ${ok ? `<div class="link-text">${esc(text)}</div>` : soft("没有生成模型建议", esc(error) + "，请按下方规则核查。")}
    <h3>采样依据</h3>${factsHTML}
    <h3>规则核对清单</h3><div class="link-tips">${tips.map((s) => `<p>${icon("circle-check")}<span>${esc(s)}</span></p>`).join("")}</div>
    <small>${rules.map((k) => esc(skillNames[k] || k)).join(" · ")}。仅供参考，不授予审批权限。</small></div>`;
  }
  function view() {
    if (!status || offline)
      return section(
        offline ? "集成服务暂不可用，请重试。" : "正在读取集成状态…",
      );
    const { ai, ding } = status;
    const live = ding.mode === "subscribed";
    const mode =
      ai.mode === "off"
        ? "仅规则"
        : esc(
            ai.profiles?.find((m) => m.id === ai.active)?.label || "外部模型",
          );
    const generated = advice
      ? details(advice)
      : soft(
          "建议生成范围",
          "按当前可用的风险类别、计数和账单覆盖情况生成。单项核查可在资源详情中发起。",
        );
    const panel = card(
      "AI 运营助手",
      section(`<div class="line"><div><h3>${esc(ai.model || (ai.ready ? "外部模型" : "模型未启用"))}</h3><small>${mode} · 仅按需调用</small></div>
     ${pill(ai.ready ? (ai.last?.error ? "上次请求失败" : "已启用") : "未启用", ai.ready && !ai.last?.error ? "green" : "orange")}</div>
     <p class="link-caption">${ai.ready ? "生成建议会调用已启用的外部模型。" : "外部模型未启用，目前只展示规则。"}模型输入仅含结构化统计与核查规则，排除资源名、原始日志、账单金额和密钥。</p>
     ${
       can("advice")
         ? `<div class="tools links-controls"><select class="input" aria-label="简报范围" id="brief-scope" ${loading ? "disabled" : ""}>${options(["all", ...accountKeys], scope, (k) => (k === "all" ? "全部云账号" : clouds[accountKeys.indexOf(k)].label))}</select>${ai.ready ? "" : button("预览输入", "preview", "", "link")}${button(icon("sparkles") + (loading ? "正在分析…" : ai.ready ? "预览并生成简报" : "生成巡检简报"), "brief", "", "btn primary")}</div>
     ${loading ? '<div class="link-wait">核对本期数据，整理处置顺序…</div>' : generated}`
         : soft("当前为查看模式", "管理员和运维可生成运营简报。")
     }`),
      icon("brain-circuit"),
    );
    const simulator = card(
      "钉钉机器人",
      section(`<div class="line"><div><h3>Stream 角色回放</h3><small>${ding.mode === "local" ? "真实发送已关闭" : live ? "已连接 · 允许单聊回复" : "通道不可用，等待重连"}</small></div>${pill(live ? "已订阅" : ding.mode === "stopped" ? "连接中断" : ding.mode === "connecting" ? "正在连接" : "仅本地回放", live ? "green" : "blue")}</div>
      <p class="link-caption">使用模拟企业、账号与金额，通过 Stream SDK 解析回调。回放不会访问通讯录、发送消息或更改真实记录。</p>
      ${robotSettings(ding)}
      ${
        can("replay")
          ? `<div class="tools links-controls"><select class="input" aria-label="回放身份" id="stream-role">${options(ding.roles, role, (k) => roleLabels[k])}</select>
      <select class="input" aria-label="消息场景" id="stream-scenario">${options(ding.scenarios, scenario, (k) => esc(k))}</select>${button(icon("play") + "本地回放", "stream")}</div>`
          : ""
      }
      ${answer ? `<div class="test-chat"><small>模拟发送人 · ${roleLabels[answer.role]}</small><p>${esc(answer.scenario)}</p><small>机器人答复</small><div class="link-text">${esc(answer.reply)}</div><small>Stream 回执 ${answer.acks} 次 · 已发送 0 条 · 模拟跟进 ${answer.local_changes} 次</small></div>` : soft("模拟权限", "观察员查询基础状态，运维处理授权范围的风险，财务查看账单，管理员跨账号查询。群聊隐藏详情，过期或重复消息不会重复执行。")}`),
      button("权限矩阵", "matrix", "", "link"),
    );
    return (
      `<div class="op-grid links-grid">${panel}${simulator}</div>` +
      (can("credentials")
        ? models.view()
        : soft("模型配置", "仅管理员可以查看模型配置和更换密钥。"))
    );
  }
  drawer.addEventListener("close", () => {
    proposal = null;
  });
  function showPreview(x, request, single) {
    proposal = x.ready
      ? { request: { ...request, stamp: x.stamp }, single }
      : null;
    const title = x.ready ? "请求正文" : "标准化输入";
    open(
      "模型输入预览",
      `<div class="stack">${soft(x.ready ? "尚未发送 · 将请求以下地址" : "尚未启用外部模型", x.ready ? esc(x.destination) : "可先检查脱敏后的样例输入。协议的实际字段取决于启用的模型。")}
    <h3>${title}</h3><pre class="model-body">${esc(JSON.stringify(x.body, null, 2))}</pre>
    <small>密钥只在实际请求时加入认证头。预览在本机生成，不产生调用费用。${x.ready ? "发送后可能产生模型费用。" : ""}</small>
    <div class="tools">${x.ready ? button("发送并生成建议", "submit", "", "btn primary") : ""}${single ? btn("返回资源", "work-case", request.ref) : btn("关闭预览", "close")}</div></div>`,
    );
  }
  async function action(k, id) {
    if (k === "robot-save" || k === "robot-remove")
      return editRobot(k === "robot-remove");
    if (k.startsWith("model-")) return models.action(k.slice(6), id);
    if (k === "matrix") {
      open(
        "钉钉权限矩阵",
        '<div class="link-wait" id="matrix-loading">正在回放各角色的消息和协议回执…</div>',
      );
      const marker = drawer.querySelector("#matrix-loading");
      const test = await post("stream/matrix", {});
      if (!marker.isConnected || !drawer.open) return;
      const rows = test.rows.map((x) =>
        row([
          esc(x.scenario),
          ...x.checks.map(
            (c) =>
              `<span class="${c.passed ? "" : "bad"}">${c.passed ? esc(c.label) : "未通过"}</span>`,
          ),
        ]),
      );
      open(
        "钉钉权限矩阵",
        `<div class="stack"><div class="line">${pill(test.passed + " / " + test.total + " 通过", test.passed === test.total ? "green" : "red")}<small>本地模拟 · 已发送 0 条</small></div>
      <div class="stream-grid">${table("场景 " + test.rows[0].checks.map((c) => roleLabels[c.role]).join(" "), rows)}</div>
      <small>“跟进”只改变模拟记录。重复回调验证两次协议回执和最多一次跟进。“已隐藏”表示该角色可查风险，混合费用明细未返回。</small></div>`,
      );
      return;
    }
    if (k === "stream") {
      const result = await post("stream/replay", { role, scenario });
      if (role !== result.role || scenario !== result.scenario) return;
      answer = result;
      render();
      return;
    }
    if (loading) return toast("当前分析尚未完成，请稍候");
    const submit = k === "submit";
    if (submit && !proposal) return toast("请重新预览本次模型输入");
    const single = submit ? proposal.single : k === "resource";
    const inline = k === "brief" && status?.ai.ready === false;
    const request = submit
      ? proposal.request
      : single
        ? { ref: id }
        : { scope: ["brief", "preview"].includes(k) ? scope : id || "all" };
    proposal = null;
    const token = ++activeRequest;
    loading = true;
    if (inline) render();
    else
      open(
        single ? "AI 资源核查" : "AI 巡检简报",
        `<div class="link-wait" data-request="${token}">正在分析脱敏统计，云端保持只读…</div>`,
      );
    try {
      if (!inline && !submit) {
        const preview = await post("advice/preview", request);
        if (
          !drawer.open ||
          !drawer.querySelector('[data-request="' + token + '"]')
        )
          return;
        if (preview.ready || k === "preview")
          return showPreview(preview, request, single);
      }
      const result = await post("advice", request);
      if (inline) {
        advice = result;
      } else if (
        drawer.open &&
        drawer.querySelector('[data-request="' + token + '"]')
      )
        open(
          single ? "AI 资源核查" : "AI 巡检简报",
          details(result) +
            (single ? btn("返回资源", "work-case", request.ref) : ""),
        );
      await load();
    } catch (e) {
      const msg =
        e.message === "429"
          ? "请求较频繁，请稍后再试。"
          : e.message === "409"
            ? "当前范围缺少有效数据，或配置与采样已变化。请刷新后重新预览。"
            : "暂时无法生成建议，请检查模型和采集服务。";
      if (
        !inline &&
        drawer.open &&
        drawer.querySelector('[data-request="' + token + '"]')
      )
        open("AI 运营助手", soft("分析未完成", msg));
      else toast(msg);
    } finally {
      loading = false;
      if (inline) render();
    }
  }
  document.addEventListener("change", (e) => {
    const { id, value } = e.target;
    if (id === "brief-scope") {
      scope = value;
      advice = null;
      render();
    }
    if (id === "stream-role" || id === "stream-scenario") {
      if (id === "stream-role") role = value;
      else scenario = value;
      answer = null;
      render();
    }
  });
  work.plugins("detail", (a) =>
    button(icon("sparkles") + "AI 核查建议", "resource", a.id),
  );
  const shortcut = (idx) =>
    button(
      icon("sparkles") + "巡检简报",
      "overview",
      accountKeys[idx] || "all",
      "btn primary",
    );
  return { load, view, action, shortcut };
}
