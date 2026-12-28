const $ = (id) => document.getElementById(id);
const form = $("login");
let first = false,
  server = false,
  activating = false,
  busy = false;
function mode(value) {
  activating = value;
  $("heading").textContent = first
    ? "设置首位管理员"
    : value
      ? "激活账号"
      : "登录运营后台";
  $("hint").textContent = first
    ? server
      ? "请通过受信任的运维终端获取一次性激活码，20 分钟内有效。"
      : "通过本机 Docker 验证身份，再设置登录密码。"
    : value
      ? "使用管理员签发的激活码设置你的密码。"
      : "使用你的 CloudOps 账号继续。";
  $("ticket").hidden = $("confirm").hidden = !value;
  $("bootstrap").hidden = !first || server;
  $("switch").hidden = first;
  $("switch").textContent = value
    ? "返回密码登录"
    : "首次使用或重置密码？使用激活码";
  $("secret").autocomplete = value ? "new-password" : "current-password";
  $("secret").placeholder = value
    ? "15 至 128 个字符，建议使用长口令"
    : "输入登录密码";
  $("pass-label").textContent = value ? "设置新密码" : "密码";
  $("code").required = $("again").required = value;
  $("code").disabled = $("again").disabled = !value;
  $("secret").value = $("code").value = $("again").value = "";
  $("error").textContent = "";
  $("enter").textContent = value ? "激活并登录" : "登录";
  form.hidden = false;
}
$("copy").onclick = async () => {
  try {
    await navigator.clipboard.writeText($("command").textContent);
    $("copy").textContent = "已复制";
    setTimeout(() => {
      $("copy").textContent = "复制命令";
    }, 2000);
  } catch {
    const range = document.createRange();
    range.selectNodeContents($("command"));
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(range);
    $("copy").textContent = "请手动复制";
  }
};
$("retry").onclick = () => location.reload();
$("switch").onclick = () => {
  if (!busy) mode(!activating);
};
form.onsubmit = async (event) => {
  event.preventDefault();
  if (busy) return;
  if (activating && $("secret").value !== $("again").value) {
    $("error").textContent = "两次输入的密码不一致";
    return;
  }
  busy = $("enter").disabled = true;
  $("error").textContent = "";
  try {
    const data = {
      name: $("username").value.trim(),
      password: $("secret").value,
    };
    if (activating) data.code = $("code").value.trim();
    const response = await fetch(
      activating ? "/auth/activate" : "/auth/login",
      {
        method: "POST",
        redirect: "error",
        cache: "no-store",
        headers: { "X-CloudOps": "local", "Content-Type": "application/json" },
        body: JSON.stringify(data),
        signal: AbortSignal.timeout(12000),
      },
    );
    if (response.ok) {
      form.reset();
      location.reload();
      return;
    }
    const message = (await response.json()).detail;
    $("error").textContent =
      typeof message === "string" ? message : "登录未完成，请检查信息后重试。";
  } catch {
    $("error").textContent = "登录服务暂时不可用，请稍后重试。";
  } finally {
    busy = $("enter").disabled = false;
    $("secret").value = $("again").value = "";
  }
};
try {
  const r = await fetch("/auth/session", {
    headers: { "X-CloudOps": "local" },
    redirect: "error",
    cache: "no-store",
    signal: AbortSignal.timeout(8000),
  });
  if (!r.ok) throw Error();
  const state = await r.json();
  if (state.user) location.reload();
  else {
    first = !state.initialized;
    server = !!state.server;
    if (first) {
      $("command").textContent = state.desktop
        ? "docker --context desktop-linux exec keepwork-cloudops-pc-cloudops-1 python -m pc.access setup"
        : "docker exec keepwork-cloudops-preview-cloudops-1 python -m pc.access setup";
      $("username").value = "admin";
      $("username").readOnly = true;
    }
    mode(first);
  }
} catch {
  $("hint").textContent = "无法连接认证服务，请稍后重试。";
  $("retry").hidden = false;
}
