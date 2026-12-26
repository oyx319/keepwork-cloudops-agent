import { begin } from "./session.js";
try {
  if (await begin()) await import("./app.js");
} catch {
  const retry = document.createElement("button");
  retry.className = "btn primary";
  retry.textContent = "重新加载运营后台";
  retry.onclick = () => location.reload();
  const panel = document.createElement("section");
  panel.className = "sign-error";
  panel.textContent = "暂时无法验证登录状态，请检查本机服务。";
  panel.appendChild(retry);
  document.body.replaceChildren(panel);
}
