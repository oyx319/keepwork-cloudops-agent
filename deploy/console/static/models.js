import { call as fetch } from "./session.js";

const presets = [
  ["自定义兼容接口", "chat", "", ""],
  ["OpenAI", "responses", "https://api.openai.com/v1", "gpt-4o-mini"],
  ["DeepSeek", "chat", "https://api.deepseek.com", "deepseek-flash"],
  ["火山方舟", "chat", "https://ark.cn-beijing.volces.com/api/v3", ""],
  ["阿里云百炼", "chat", "", ""],
  ["Anthropic", "messages", "https://api.anthropic.com/v1", ""],
];
const names = {
  chat: "Chat Completions",
  responses: "OpenAI Responses",
  messages: "Anthropic Messages",
};
const paths = {
  chat: "/chat/completions",
  responses: "/responses",
  messages: "/messages",
};
const selectOptions = (entries, current) =>
  entries
    .map(
      ([v, l]) =>
        `<option value="${v}" ${v === current ? "selected" : ""}>${l}</option>`,
    )
    .join("");
export function modelUI(
  { esc, icon, open, drawer, toast, soft, card, btn, pill, time },
  getAI,
  refresh,
) {
  const $ = (id) => drawer.querySelector("#model-" + id);
  const button = (title, op, id = "", cls = "btn") =>
    btn(title, "links-model-" + op, id, cls);
  let lastTest,
    editor,
    busy = false;
  const actions = (m, active) => `<div class="tools model-actions">
     ${button("编辑", "edit", m.id, "link")}
     ${m.has_key ? button(icon("zap") + "测试连接", "test", m.id) : button("填写密钥", "edit", m.id)}
     ${active ? button("停用", "disable", m.id) : m.verified ? button("启用", "activate", m.id, "btn primary") : ""}
     ${button("删除", "remove", m.id, "link bad")}</div>`;
  function view() {
    const ai = getAI();
    const add = button(icon("plus") + "新增模型", "new", "", "btn primary");
    const intro = `<div class="model-intro">${icon("lock-keyhole")}<span>${ai.encrypted ? "模型配置和密钥在本机加密保存，密钥不会回显。" : "存储状态待核验。"}测试会调用一次外部接口，可能产生费用。启用后，生成简报才会发送脱敏统计。</span></div>`;
    if (ai.storage_error)
      return card(
        "外部模型配置",
        soft(
          "加密存储不可用",
          "请检查原始密钥卷和数据卷。外部请求与写入已暂停。",
        ),
      );
    const rows = ai.profiles
      .map((m) => {
        const active = ai.active === m.id;
        const checked =
          lastTest?.id === m.id && lastTest.version === ai.version;
        const status = active
          ? pill("使用中", "green")
          : m.verified
            ? pill("测试通过", "blue")
            : !m.has_key
              ? pill("缺少密钥", "orange")
              : pill("待测试", "gray");
        return `<div class="model-row"><div class="model-sign">${icon("brain-circuit")}</div>
            <div class="model-about"><div><b>${esc(m.label)}</b> ${status}</div>
            <p>${esc(m.model)} · ${names[m.protocol]}</p>
            <small>${esc(m.base)} · ${m.timeout} 秒 · 最多 ${m.tokens} tokens</small>
            ${checked ? `<small role="status" class="${lastTest.ok ? "good" : "bad"}">${lastTest.ok ? "已收到 OK · " + lastTest.elapsed + " ms" : esc(lastTest.error)}</small>` : m.verified ? `<small>验证于 ${time(m.verified)}</small>` : ""}</div>
             ${actions(m, active)}</div>`;
      })
      .join("");
    return card(
      "外部模型配置",
      `<div class="model-list">${rows || `<div class="model-row"><div class="model-sign">${icon("settings-2")}</div><div class="model-about"><b>接入你的模型服务</b><p>选择服务商或填写兼容接口地址，保存后测试连接，再启用。</p><small>OpenAI · DeepSeek · 火山方舟 · 百炼 · Anthropic · 自定义</small></div></div>`}${intro}</div>`,
      `<div class="tools">${button("协议自检", "check")}${add}</div>`,
    );
  }
  function edit(m) {
    const isExisting = !!m;
    editor = { version: getAI().version, id: m?.id || "" };
    const field = (id, label, value, placeholder, attrs = "") =>
      `<label>${label}<input id="model-${id}" class="input" value="${esc(value ?? "")}" placeholder="${esc(placeholder)}" ${attrs} spellcheck="false" autocomplete="off"></label>`;
    const pick = (id, label, values, val) =>
      `<label>${label}<select class="input" id="model-${id}">${selectOptions(values, val)}</select></label>`;
    open(
      isExisting ? "编辑模型配置" : "新增外部模型",
      `<div class="model-form">
    ${pick(
      "preset",
      "配置模板",
      presets.map(([label], i) => [String(i), label]),
      "0",
    )}
    ${field("label", "配置名称", m?.label, "例如 成本分析", "maxlength=40")}
    ${pick("protocol", "接口格式", Object.entries(names), m?.protocol || "chat")}
    ${field("base", "基础地址（Base URL）", m?.base, "https://api.example.com/v1", "type=url maxlength=320")}
    <small id="model-target"></small>
    ${field("model", "模型名或接入点 ID", m?.model, "输入服务商的模型标识", "maxlength=160")}
    ${field("key", "API Key", "", m?.has_key ? "已保存，留空沿用相同地址的原密钥" : "可先保存配置，测试前需填写", "type=password maxlength=2048")}
    <div class="model-pair">${field("timeout", "超时（秒）", m?.timeout ?? 45, "5 – 90", "type=number min=5 max=90")}${field("tokens", "输出上限（tokens）", m?.tokens ?? 768, "128 – 4096", "type=number min=128 max=4096")}</div>
    <small>保存不触发调用。更改地址或协议后需重新填入对应密钥。修改正在使用的连接会停用它，须重新测试和启用。</small>
    <p role="alert" id="model-error" class="bad"></p>
    <div id="model-check" role="status"></div>
    <div class="tools">${button("保存配置", "save", "", "btn primary")}${button("离线预检", "validate")}${btn("取消", "close")}</div></div>`,
    );
    const target = () => {
      $("check").replaceChildren();
      const base = $("base").value.trim().replace(/\/+$/, ""),
        suffix = paths[$("protocol").value];
      $("target").textContent = !base
        ? "只接受公网 HTTPS 地址"
        : /[?#@]/.test(base)
          ? "请勿在地址中填写密钥或查询参数"
          : "请求地址 " + base + (base.endsWith(suffix) ? "" : suffix);
    };
    $("base").oninput = target;
    for (const field of ["label", "model", "timeout", "tokens"])
      $(field).oninput = () => $("check").replaceChildren();
    $("protocol").onchange = target;
    $("preset").onchange = () => {
      const [label, protocol, base, model] = presets[+$("preset").value];
      $("protocol").value = protocol;
      $("base").value = base;
      $("model").value = model;
      $("key").value = "";
      $("base").placeholder =
        label === "阿里云百炼"
          ? "请输入对应地域工作空间的兼容地址"
          : "https://api.example.com/v1";
      $("model").placeholder =
        label === "火山方舟"
          ? "填写模型 ID 或 ep- 开头的接入点"
          : "输入服务商的模型标识";
      if (!isExisting) $("label").value = +$("preset").value ? label : "";
      target();
    };
    target();
  }
  drawer.addEventListener("close", () => {
    if ($("key")) $("key").value = "";
    editor = null;
  });
  async function check(one) {
    const payload = {};
    let target;
    if (one) {
      if (!editor || !$("check")) return;
      $("error").textContent = "";
      payload.profile = {};
      for (const k of ["base", "model", "label", "protocol"])
        payload.profile[k] = $(k).value.trim();
      for (const k of ["timeout", "tokens"])
        payload.profile[k] = Number($(k).value);
    } else {
      open("模型协议自检", '<div id="model-check" role="status"></div>');
    }
    target = $("check");
    target.innerHTML = '<div class="link-wait">正在本机回放模拟响应…</div>';
    const marker = target.firstElementChild;
    busy = true;
    try {
      const res = await fetch("/console/lab/protocols", {
        method: "POST",
        headers: { "X-CloudOps": "local", "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        signal: AbortSignal.timeout(10000),
      });
      const test = await res.json();
      if (!res.ok)
        throw Error(typeof test.detail === "string" ? test.detail : "检查失败");
      if (!marker.isConnected) return;
      const header = `<div class="line"><h3>离线模拟</h3>${pill(test.passed + " / " + test.total + " 通过", test.passed === test.total ? "green" : "orange")}</div><p class="link-caption">仅核对配置、请求结构和错误处理。未读取密钥、未联网，不验证模型是否可用。</p>`;
      const checks = test.checks
        .map(
          (x) =>
            `<details class="model-cases" ${one ? "open" : ""}><summary>${esc(names[x.protocol])} · ${x.cases.filter((c) => c.passed).length} / ${x.cases.length}</summary>${one ? `<small>${esc(x.endpoint)}</small>` : ""}<div>${x.cases.map((c) => `<span class="${c.passed ? "good" : "bad"}">${icon(c.passed ? "circle-check" : "circle-alert")}${esc(c.label)}</span>`).join("")}</div></details>`,
        )
        .join("");
      target.innerHTML = header + checks;
    } catch (e) {
      if (marker.isConnected)
        target.innerHTML = soft(
          "预检未完成",
          esc(e.name === "Error" ? e.message : "请检查本地后台"),
        );
    } finally {
      busy = false;
    }
  }
  async function action(op, id) {
    if (busy) return toast("配置操作尚未完成");
    if (op === "validate" || op === "check") return check(op === "validate");
    const ai = getAI();
    const m = ai.profiles.find((x) => x.id === id);
    if (op === "new") return edit();
    if (op === "edit" && m) return edit(m);
    if (["remove", "test"].includes(op) && m)
      editor = { version: ai.version, id };
    if (op === "remove" && m)
      return open(
        "删除模型配置",
        soft(
          esc(m.label),
          "此操作将移除本机配置和对应密钥。已启用的模型也会停用。",
        ) +
          `<div class="tools">${button("确认删除", "delete", m.id, "btn primary")}${btn("取消", "close")}</div>`,
      );
    if (op === "test" && m)
      return open(
        "测试外部连接",
        soft(
          esc(m.label) + " · " + esc(m.model),
          "向 " +
            esc(m.base) +
            " 发送一次固定的 OK 测试，最多输出 128 个 tokens。可能产生费用，不包含运营数据。",
        ) +
          `<div class="tools">${button("发送测试请求", "probe", m.id, "btn primary")}${btn("取消", "close")}</div>`,
      );
    let payload = {
      id,
      version: ["probe", "delete"].includes(op) ? editor?.version : ai.version,
    };
    if (["probe", "delete"].includes(op) && editor?.id !== id)
      return toast("配置已更新，请重新打开");
    if (op === "save") {
      if (!editor || !$("key")) return;
      const profile = { id: editor.id };
      for (const k of ["base", "model", "key", "label", "protocol"])
        profile[k] = $(k).value.trim();
      for (const k of ["timeout", "tokens"]) profile[k] = Number($(k).value);
      payload = { profile, version: editor.version };
      $("key").value = "";
    } else if (!m) return toast("请刷新后重新选择配置");
    if (op === "probe") op = "test";
    busy = true;
    const activeForm = drawer.querySelector(".model-form");
    try {
      if (op === "test")
        open(
          "测试外部连接",
          '<div id="model-progress" class="link-wait">正在验证身份、协议和模型响应…</div>',
        );
      const res = await fetch("/console/models/" + op, {
        method: "POST",
        redirect: "error",
        headers: { "X-CloudOps": "local", "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        signal: AbortSignal.timeout(100000),
      });
      const data = await res.json();
      if (!res.ok)
        throw Error(
          typeof data.detail === "string" ? data.detail : "请求未成功",
        );
      if (op === "test") lastTest = { ...data, version: payload.version + 1 };
      if (
        drawer.open &&
        (op === "test"
          ? $("progress")
          : op === "save"
            ? activeForm?.isConnected
            : op === "delete" &&
              drawer.querySelector('[data-act="links-model-delete"]'))
      )
        drawer.close();
      await refresh();
      toast(
        op === "test"
          ? data.ok
            ? "已验证模型响应"
            : "连接测试未通过，详情见配置列表"
          : {
              save: "已保存模型配置",
              disable: "外部模型已停用",
              activate: "已启用外部模型",
              delete: "配置已删除",
            }[op],
      );
    } catch (e) {
      const msg = e.name === "Error" ? e.message : "请求未完成，请检查后台服务";
      if ($("error")) $("error").textContent = msg;
      else if ($("progress")) $("progress").textContent = msg;
      else toast(msg);
    } finally {
      busy = false;
    }
  }
  return { view, action };
}
