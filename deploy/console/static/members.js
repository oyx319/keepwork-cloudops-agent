import { current, can, roles, mutate, signOut } from "./session.js";

const descriptions = {
  admin: "成员与权限、云账号和凭据管理，以及全部运营操作",
  ops: "同步云账号和账单、跟进风险、运行 AI 简报与 RSI 验证",
  finance: "同步账单、调整预算、复核和退回运营事项",
  viewer: "查看各账号的运营数据、账单、风险和操作记录",
};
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
        state,
        u.sessions,
        u.last_login ? time(u.last_login) : "尚未登录",
        u.name === current.name
          ? btn("个人设置", "identity-profile", "", "link")
          : button("管理", "manage", u.name),
      ]);
    });
    return (
      card(
        "成员列表",
        table("用户名 角色 状态 有效会话 上次登录 操作", members) +
          section(
            "<small>成员仅用于本机后台。停用账号或更改角色后，原有会话和待用激活码立即失效。钉钉权限单独管理。</small>",
          ),
        button(icon("plus") + "添加成员", "new", "", "btn primary"),
      ) +
      card(
        "角色权限",
        `<div class="role-grid">${Object.keys(roles)
          .map((k) => `<div>${rolePill(k)}<p>${descriptions[k]}</p></div>`)
          .join("")}</div>` +
          section(
            "<small>所有角色均可查看运营数据。仅管理员可添加、更换或移除云服务、AI 大模型和钉钉机器人凭据。</small>",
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
  function bind(title, content, submitLabel, task, danger = false) {
    open(
      title,
      `<form id="access-form" method="post" class="stack">${content}
      <p role="alert" class="access-error"></p><button class="btn ${danger ? "danger" : "primary"}">${submitLabel}</button></form>`,
    );
    const form = drawer.querySelector("#access-form");
    const select = form.elements.namedItem("role");
    if (select)
      select.onchange = () => {
        form.querySelector("#member-desc").textContent =
          descriptions[select.value];
      };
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
          操作范围: esc(descriptions[current.role]),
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
          有效会话: u.sessions,
          账号状态: !u.enabled ? "已停用" : u.enrolled ? "已激活" : "待激活",
          添加时间: time(u.created),
        }) +
        `<div class="stack member-links">${button("更改角色", "role", u.name, "btn")}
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
          choose("viewer") +
          "<small>添加后生成一次性激活码，默认授予观察员权限。</small>",
        "生成激活码",
        (f) =>
          save("create", {
            name: f.get("username").trim(),
            role: f.get("role"),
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
      role: [
        "更改角色",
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
        (op === "role" ? choose(u.role) : "") +
        `<p>${hint}</p>`,
      "确认" + label,
      (f) =>
        save(op, {
          name: u.name,
          revision: u.revision,
          ...(op === "role" ? { role: f.get("role") } : {}),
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
