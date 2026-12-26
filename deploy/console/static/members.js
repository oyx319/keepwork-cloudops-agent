import { current, can, roles, mutate, signOut } from "./session.js";
import { accountKeys, clouds, modules } from "./data.js";

const descriptions = {
  admin: "在授权范围内管理凭据、费用、预算及运营事项",
  ops: "同步云账号、跟进风险、生成 AI 简报与验证 RSI，不可查看费用和预算",
  finance: "同步账单、调整预算、复核和退回运营事项",
  viewer: "仅查看已授权的运营数据，不可查看费用和预算",
};
const cloudName = (k) => clouds[accountKeys.indexOf(k)].label;
const pageName = (k) => (k === "review" ? "运营复核" : modules[k][0]);
const assignment = (form) => ({
  role: form.get("role"),
  accounts: form.getAll("accounts"),
  modules: form.getAll("modules"),
});
const summary = (u) => ({
  云账号: u.accounts.map(cloudName).join("、") || "未分配",
  功能模块: u.modules.map(pageName).join("、") || "未分配",
});
export function membersPanel({
  esc,
  btn,
  icon,
  open,
  drawer,
  fields,
  card,
  pill,
  time,
  table,
  row,
  section,
  api,
  render,
  toast,
}) {
  let data,
    failed = false,
    seq = 0;
  const button = (title, action, name = "", c = "link") =>
    btn(title, "member-" + action, name, c);
  const rolePill = (k) =>
    pill(
      roles[k],
      { admin: "blue", ops: "green", finance: "orange", viewer: "gray" }[k],
    );
  const identity = (name) =>
    `<div class="person"><span>${esc(name.slice(0, 2).toUpperCase())}</span><b>${esc(name)}</b>${name === current.name ? "<small>我</small>" : ""}</div>`;
  async function load() {
    if (!can("members")) return false;
    const version = ++seq;
    try {
      const latest = await api("/auth/users");
      if (version !== seq) return false;
      const changed = failed || JSON.stringify(data) !== JSON.stringify(latest);
      data = latest;
      failed = false;
      return changed;
    } catch {
      failed = true;
      data = null;
      return true;
    }
  }
  function view() {
    if (!can("members")) return "";
    if (!data)
      return section(
        failed ? "暂时无法读取成员，请刷新重试。" : "正在读取成员…",
      );
    const members = data.users.map((u) => {
      const state = !u.enabled
        ? pill("已停用", "gray")
        : u.enrolled
          ? pill("已启用", "green")
          : u.expires > Date.now() / 1000
            ? pill("待激活", "orange")
            : pill("需重新邀请", "orange");
      return row([
        identity(u.name),
        rolePill(u.role),
        u.accounts.length === accountKeys.length
          ? "全部账号"
          : u.accounts.map(cloudName).join("<br>") || "<small>未分配</small>",
        u.modules.length
          ? `<span title="${u.modules.map(pageName).join("、")}">${u.modules.length} 个模块</span>${u.modules.includes("cost") && u.accounts.length ? "<small>含费用与预算</small>" : ""}`
          : "<small>未分配</small>",
        state,
        u.sessions,
        u.last_login ? time(u.last_login) : "尚未登录",
        u.name === current.name
          ? btn("个人设置", "identity-profile", "", "link")
          : button("分配权限", "scope", u.name) +
            button("管理", "manage", u.name),
      ]);
    });
    return (
      card(
        "成员列表",
        table(
          "用户名 角色 云账号 功能模块 状态 有效会话 上次登录 操作",
          members,
        ) +
          section(
            "<small>变更角色或授权范围会立即结束该成员的所有会话，并撤销待用激活码。钉钉单聊身份单独管理。</small>",
          ),
        button(icon("plus") + "添加成员", "new", "", "btn primary"),
      ) +
      card(
        "角色权限",
        `<div class="role-grid">${Object.keys(roles)
          .map((k) => `<div>${rolePill(k)}<p>${descriptions[k]}</p></div>`)
          .join("")}</div>` +
          section(
            "<small>角色限定可执行的操作，账号和模块进一步限定访问范围。仅管理员与财务可获授权查看费用和预算。仅管理员可管理凭据。</small>",
          ),
      )
    );
  }
  const choose = (k) =>
    `<label class="access-field">角色<select class="input" name="role">${Object.keys(
      roles,
    )
      .map(
        (r) =>
          `<option value="${r}" ${r === k ? "selected" : ""}>${roles[r]}</option>`,
      )
      .join(
        "",
      )}</select></label><small id="member-desc">${descriptions[k]}</small>`;
  function permissions(u = { role: "viewer", accounts: [], modules: [] }) {
    const group = (key, title, label) => `<fieldset class="grant-set">
      <legend>${title} <span id="${key}-count"></span></legend>
      <div class="grant-actions"><button type="button" class="link" data-select="${key}">全选</button><button type="button" class="link" data-clear="${key}">清空</button></div>
      <div class="grant-list">${data.choices.admin[key].map((k) => `<label><input type="checkbox" name="${key}" value="${k}" ${u[key].includes(k) ? "checked" : ""}><span>${label(k)}</span></label>`).join("")}</div>
    </fieldset>`;
    return (
      choose(u.role) +
      group("accounts", "云账号", cloudName) +
      group("modules", "功能模块", pageName) +
      '<p class="grant-note" aria-live="polite"></p>'
    );
  }
  function wireGrants(form, select) {
    const list = (k) => [...form.querySelectorAll('input[name="' + k + '"]')];
    const accounts = list("accounts"),
      pages = list("modules");
    function refresh() {
      form.querySelector("#member-desc").textContent =
        descriptions[select.value];
      const available = data.choices[select.value].modules;
      const all = accounts.every((el) => el.checked);
      for (const el of pages) {
        el.disabled =
          !available.includes(el.value) ||
          (el.value === "users" &&
            (!all || !pages.every((x) => x.value === "users" || x.checked)));
        if (el.disabled) el.checked = false;
      }
      for (const group of ["accounts", "modules"]) {
        const checks = list(group);
        form.querySelector("#" + group + "-count").textContent =
          checks.filter((x) => x.checked).length + " / " + checks.length;
      }
      const hints = [];
      if (!pages.some((x) => x.checked))
        hints.push("尚未分配模块，登录后仅可使用个人设置。");
      if (!accounts.some((x) => x.checked))
        hints.push("未分配账号，无法查看云端数据。");
      if (available.includes("cost"))
        hints.push(
          !pages.some((x) => x.checked && x.value === "cost")
            ? "勾选成本管理后才可查看费用和预算。"
            : all
              ? "可管理公司总预算和各账号预算。"
              : "仅可管理所选账号的预算，公司总预算不可见。",
        );
      if (select.value === "admin")
        hints.push(
          "共享模型与机器人凭据需全部账号和 AI 与钉钉模块。成员管理需全部账号及其他模块，并单独勾选。",
        );
      form.querySelector(".grant-note").textContent = hints.join(" ");
    }
    form.addEventListener("change", refresh);
    form.querySelectorAll("[data-select],[data-clear]").forEach(
      (b) =>
        (b.onclick = () => {
          for (const el of list(b.dataset.select || b.dataset.clear)) {
            if (!b.dataset.select || (!el.disabled && el.value !== "users"))
              el.checked = !!b.dataset.select;
          }
          refresh();
        }),
    );
    refresh();
  }
  function bind(title, content, submitLabel, task, danger = false) {
    open(
      title,
      `<form id="access-form" method="post" class="stack">${content}
      <p role="alert" class="access-error"></p><button class="btn ${danger ? "danger" : "primary"}">${submitLabel}</button></form>`,
    );
    const form = drawer.querySelector("#access-form");
    const select = form.elements.namedItem("role");
    if (select) wireGrants(form, select);
    form.onsubmit = async (e) => {
      e.preventDefault();
      const submit = form.querySelector(
        "button[type=submit],button:not([type])",
      );
      const error = form.querySelector("[role=alert]");
      if (submit.disabled) return;
      submit.disabled = true;
      error.textContent = "";
      try {
        await task(new FormData(form));
      } catch (err) {
        error.textContent = err.message || "操作未完成";
      } finally {
        submit.disabled = false;
        form.querySelectorAll("input[type=password]").forEach((el) => {
          el.value = "";
        });
      }
    };
  }
  function protect() {
    const pass = (label, key) =>
      `<label class="access-field">${label}<input type="password" name="${key}" class="input" autocomplete="${key === "current" ? "current" : "new"}-password" required minlength="15" maxlength="128"></label>`;
    bind(
      "修改密码",
      `<p>新密码需要 15 至 128 个字符。保存后所有设备都需要重新登录。</p>` +
        pass("当前密码", "current") +
        pass("新密码", "password") +
        pass("确认新密码", "again"),
      "修改并退出",
      async (f) => {
        if (f.get("password") !== f.get("again"))
          throw Error("两次输入的密码不一致");
        await mutate("/auth/password", {
          current: f.get("current"),
          password: f.get("password"),
        });
        document.body.replaceChildren();
        location.reload();
      },
    );
  }
  function profile() {
    open(
      "账号与安全",
      identity(current.name) +
        fields({
          当前角色: rolePill(current.role),
          角色说明: esc(descriptions[current.role]),
          ...summary(current),
        }) +
        "<small>连续 30 分钟无操作或登录满 8 小时后，需要重新登录。</small>" +
        `<div class="stack member-links">${can("members") ? '<button class="btn" data-go="users">成员与权限</button>' : ""}
      ${btn("修改密码", "identity-password")}${btn("退出登录", "identity-logout", "", "btn danger")}</div>`,
    );
  }
  async function save(op, payload) {
    const result = await mutate("/auth/users/" + op, payload);
    if (result.code) {
      open(
        "一次性激活码",
        `<div class="stack" id="activation-result">${identity(result.name)}
        <p>请通过安全渠道将用户名和激活码交给本人。成员在登录页选择「使用激活码」后自行设置密码。</p>
        <label class="access-field">激活码<input class="input" autocomplete="off" readonly value="${esc(result.code)}"></label>
        <small>有效期至 ${time(result.expires)}。关闭后不再显示，遗失时可重新签发。</small>
        ${btn("完成", "close", "", "btn primary")}</div>`,
      );
      const code = drawer.querySelector("#activation-result input");
      code.onclick = () => code.select();
    } else {
      drawer.close();
      toast("成员设置已更新");
    }
    await load();
    render();
  }
  function manage(u) {
    open(
      "管理成员",
      identity(u.name) +
        fields({
          角色: rolePill(u.role),
          ...summary(u),
          有效会话: u.sessions,
          账号状态: !u.enabled ? "已停用" : u.enrolled ? "已激活" : "待激活",
          添加时间: time(u.created),
        }) +
        `<div class="stack member-links">${button("分配权限", "scope", u.name, "btn")}
    ${u.enabled ? button(u.enrolled ? "重置密码" : "重新签发激活码", "reset", u.name, "btn") : ""}
    ${u.sessions ? button("结束所有会话", "revoke", u.name, "btn") : ""}
    ${button(u.enabled ? "停用账号" : "启用账号", u.enabled ? "disable" : "enable", u.name, u.enabled ? "btn danger" : "btn")}</div>`,
    );
  }
  async function action(key, id) {
    if (key === "identity-profile") return profile();
    if (key === "identity-password") return protect();
    if (key === "identity-logout") return signOut();
    if (!can("members")) return;
    const op = key.slice(7);
    if (op === "new")
      return bind(
        "添加成员",
        `<label class="access-field">用户名<input name="username" class="input" maxlength="32" minlength="3" autocomplete="off" required placeholder="英文字母开头，3 至 32 位"></label>` +
          permissions() +
          "<small>请勾选允许访问的账号和模块。添加后将生成一次性激活码。</small>",
        "生成激活码",
        (f) =>
          save("create", {
            name: f.get("username").trim(),
            ...assignment(f),
          }),
      );
    const u = data?.users.find((x) => x.name === id);
    if (!u || u.name === current.name) return;
    if (op === "manage") return manage(u);
    const [label, hint] = {
      disable: ["停用账号", "立即结束全部会话，撤销激活码，并禁止该成员登录。"],
      enable: [
        "启用账号",
        u.enrolled ? "成员可使用原密码登录。" : "启用后请重新签发激活码。",
      ],
      revoke: ["结束所有会话", "成员需要重新登录。密码保持不变。"],
      scope: [
        "分配权限",
        "所有会话和旧的激活码将失效。待激活成员需要重新签发激活码。",
      ],
      reset: [
        u.enrolled ? "重置密码" : "重新签发激活码",
        "旧密码、会话和激活码将失效。本人通过新激活码设置登录密码。",
      ],
    }[op];
    bind(
      label,
      identity(u.name) +
        (op === "scope" ? permissions(u) : "") +
        `<p>${hint}</p>`,
      op === "scope" ? "保存权限" : "确认" + label,
      (f) =>
        save(op, {
          name: u.name,
          revision: u.revision,
          ...(op === "scope" ? assignment(f) : {}),
        }),
      op === "disable",
    );
  }
  drawer.addEventListener("close", () => {
    if (!drawer.open && drawer.querySelector("#access-form,#activation-result"))
      drawer.replaceChildren();
  });
  return { load, view, action };
}
