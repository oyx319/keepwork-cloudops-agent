// The opaque session cookie belongs to the browser. Its public tag binds a tab
// to the identity it was started with, including after another tab logs in.
export let current = null;
export const roles = {
  admin: "管理员",
  ops: "运维",
  finance: "财务",
  viewer: "观察员",
};
export const can = (ability) => !!current?.permissions?.includes(ability);
export const hasPage = (key) => !!current?.modules.includes(key);

const rules = [
  [/^cloud-(add|credentials|forget|save|reload|pause|resume)$/, "credentials"],
  [/^links-(model|robot)-/, "integrations"],
  [/^cloud-(sync|all)$/, "sync"],
  [/^cost-budget$/, "budget"],
  [/^cost-sync$/, "billing_sync"],
  [/^work-(track|untrack|submit)$/, "track"],
  [/^work-(review|confirm|return)$/, "review"],
  [/^scope-(track|untrack|submit)$/, "track"],
  [/^scope-(review|return)$/, "review"],
  [/^links-(overview|brief|preview|resource|submit)$/, "advice"],
  [/^links-(stream|matrix)$/, "replay"],
  [/^drill$/, "drill"],
  [/^(draft-.*|replay|learn-(packet|run))$/, "rsi"],
  [/^member-/, "members"],
  [/^(claim|resolve|submit|execute)$/, "track"],
  [/^(approve|reject)$/, "review"],
  [/^budget$/, "budget"],
];
export function allowed(action, permits = can) {
  const rule = rules.find(([pattern]) => pattern.test(action));
  return !rule || permits(rule[1]);
}

let exiting = false;
function leave() {
  if (exiting) return;
  exiting = true;
  document.body.replaceChildren();
  location.reload();
}
export async function call(path, options = {}) {
  if (!/^\/(?:console\/|auth\/|local-status$)/.test(path))
    throw Error("仅允许本机接口");
  const response = await globalThis.fetch(path, {
    ...options,
    credentials: "same-origin",
    redirect: "error",
    cache: "no-store",
    headers: {
      ...options.headers,
      "X-CloudOps": "local",
      ...(current ? { "X-CloudOps-Session": current.tag } : {}),
    },
  });
  if (response.status === 401) leave();
  return response;
}
export async function mutate(path, data = {}) {
  const r = await call(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
    signal: AbortSignal.timeout(12000),
  });
  if (!r.ok) {
    const body = await r.json().catch(() => ({}));
    throw Error(
      typeof body.detail === "string"
        ? body.detail
        : "操作未完成，请刷新重试。",
    );
  }
  return r.status === 204 ? null : r.json();
}
export async function begin() {
  const status = async () => {
    const r = await call("/auth/session", {
      signal: AbortSignal.timeout(7000),
    });
    if (!r.ok) throw Error();
    return (await r.json()).user;
  };
  current = await status();
  if (!current) {
    leave();
    return false;
  }
  let ping = Date.now();
  const activity = (event) => {
    if (!event.isTrusted || Date.now() - ping < 30000 || document.hidden)
      return;
    ping = Date.now();
    mutate("/auth/activity").catch(() => {});
  };
  for (const type of ["pointerdown", "keydown", "wheel"])
    document.addEventListener(type, activity, { passive: true });
  const check = async () => {
    try {
      if ((await status())?.tag !== current.tag) leave();
    } catch {
      // No server response is not proof of an active session.
      leave();
    }
  };
  window.addEventListener("pageshow", (e) => {
    if (e.persisted) leave();
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) check();
  });
  setInterval(check, 30000);
  return true;
}
export async function signOut() {
  await mutate("/auth/logout");
  leave();
}
