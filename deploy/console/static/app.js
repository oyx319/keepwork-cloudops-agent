import icons from "./icons.js";
import {
  current,
  can,
  allowed,
  hasPage,
  call as fetch,
  roles,
} from "./session.js";
import { accountFilter, scopedPanel } from "./scoped.js";
import { membersPanel } from "./members.js";
import { cloudPanel } from "./accounts.js";
import { costPanel } from "./cost.js";
import { txPanel } from "./tx.js";
import { workPanel } from "./operations.js";
import { integrations } from "./links.js";
import { learningPanel } from "./learning.js";
import {
  modules,
  accountKeys,
  clouds,
  events,
  assets,
  services,
  optimizations,
  skillNames,
  colors,
} from "./data.js";
import { spark, ring, plot } from "./charts.js";
const $ = (s) => document.querySelector(s),
  drawer = $("#drawer"),
  icon = (n) =>
    `<svg class="i" viewBox="0 0 24 24" aria-hidden="true">${icons[n]}</svg>`;
const esc = (s) =>
  String(s)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
const money = (n) => "¥" + Number(n).toLocaleString("en-US"),
  time = (t) => new Date(t * 1000).toLocaleString("zh-CN", { hour12: false }),
  now = () => Math.floor(Date.now() / 1000);
const sum = (arr, fn) => arr.reduce((acc, v) => acc + fn(v), 0);
const key = "cloudops.demo.v1." + current.name;
const seed = () => ({
  states: events.map((e) => (e.id >= 8 ? 2 : 0)),
  budgets: clouds.map((c) => c.budget),
  company: 40000,
  limit: 500,
  requests: [],
  logs: [],
});
let demo = JSON.parse(localStorage.getItem(key) || "null") || seed();
let page,
  account = -1,
  days = 7,
  tab = 0,
  level = -1,
  pc,
  knowledge,
  replays = {},
  timer;
const matches = (c) => account < 0 || account === c,
  selected = (e) => matches(e.cloud);
const active = () => events.filter((e) => demo.states[e.id] < 2);
const pending = () => demo.requests.filter((r) => r.step < 3);
const btn = (label, act, id = "", cls = "btn") =>
  !allowed(act)
    ? ""
    : `<button class="${cls}" data-act="${act}" data-id="${id}">${act === "cloud-config" && !can("credentials") ? "详情" : label}</button>`;
const link = (label, target) =>
  hasPage(target)
    ? `<button class="link" data-go="${target}">${label} ${icon("arrow-right")}</button>`
    : "";
const pill = (name, color) =>
  `<span class="pill tag-${color}"><i class="dot"></i>${name}</span>`;
const priority = (v) =>
  pill(["高危", "中危", "低危"][v], ["red", "orange", "blue"][v]);
const state = (id) =>
  pill(
    ["待处理", "处理中", "已解决"][demo.states[id]],
    ["orange", "blue", "green"][demo.states[id]],
  );
const brand = (c) =>
  `<span class="brand"><i class="dot" style="background:${clouds[c].color}"></i>${clouds[c].label}</span>`;
const row = (cells, act = "", id = "") =>
  `<tr ${act ? 'tabindex="0" data-item="' + act + '" data-id="' + id + '"' : ""}>${cells.map((v) => `<td>${v}</td>`).join("")}</tr>`;
const empty = (msg = "暂无符合条件的记录") => `<div class="empty">${msg}</div>`;
const table = (cols, rows) =>
  rows.length
    ? `<div class="tablewrap"><table><thead><tr>${cols
        .split(" ")
        .map((c) => `<th>${c}</th>`)
        .join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`
    : empty();
const card = (title, body, tools = "") =>
  `<section class="card"><div class="cardtitle"><h2>${title}</h2>${tools}</div>${body}</section>`;
const section = (s) => `<div class="section stack">${s}</div>`;
const fields = (obj) =>
  `<dl>${Object.entries(obj)
    .map(([k, v]) => `<div class="line"><dt>${k}</dt><dd>${v}</dd></div>`)
    .join("")}</dl>`;
const tabs = (labels, current = tab, act = "tab") =>
  `<div class="tabs">${labels.map((l, i) => btn(l, act, i, i === current ? "active" : "")).join("")}</div>`;
const select = (id, labels, index, name) =>
  `<label class="select">${icon(name)}${labels[index + 1]}${icon("chevron-down")}<select aria-label="${labels[0]}" id="${id}">${labels.map((l, i) => `<option value="${i - 1}" ${i === index + 1 ? "selected" : ""}>${l}</option>`).join("")}</select></label>`;
const soft = (title, body) =>
  `<div class="soft"><h3>${title}</h3><p>${body}</p></div>`;
function open(title, body) {
  drawer.innerHTML = `<div class="cardtitle"><h2>${title}</h2>${btn(icon("x"), "close", "", "icon").replace("<button", '<button aria-label="关闭"')}</div>${section(body)}`;
  if (!drawer.open) drawer.showModal();
  drawer.scrollTop = 0;
}
function toast(text) {
  clearTimeout(timer);
  const el = $("#toast");
  if (!el) return;
  el.textContent = text;
  el.className = "show";
  timer = setTimeout(() => (el.className = ""), 2700);
}
function save(text) {
  demo.logs.unshift({ at: now(), text });
  localStorage.setItem(key, JSON.stringify(demo));
  drawer.close();
  render();
  toast(text);
}
function eventTable(list) {
  return table(
    "事件名称 云账号 所属模块 风险等级 发生时间 状态 操作",
    list.map((e) =>
      row(
        [
          `<span class="tick name"><span class="avatar" style="--c:${{ health: colors[0], cost: colors[1], life: colors[2], security: "#e95b64", opt: colors[3] }[e.mod]}">${icon(modules[e.mod][1])}</span>${e.title}</span>`,
          brand(e.cloud),
          modules[e.mod][0],
          priority(e.level),
          e.age < 60 ? e.age + " 分钟前" : Math.floor(e.age / 60) + " 小时前",
          state(e.id),
          btn(demo.states[e.id] === 2 ? "查看" : "处理", "event", e.id, "link"),
        ],
        "event",
        e.id,
      ),
    ),
  );
}
function eventDetail(id) {
  const e = events[id];
  open(
    "事件详情",
    `<h2>${e.title}</h2>` +
      fields({
        云账号: brand(e.cloud),
        资源: e.res,
        风险等级: priority(e.level),
        处理状态: state(id),
      }) +
      soft("监测结果", e.detail) +
      soft("处理建议", e.advice) +
      `<div class="tools">${demo.states[id] === 0 ? btn("认领事件", "claim", id, "btn primary") : ""}${demo.states[id] === 1 ? btn("确认已解决", "resolve", id, "btn primary") : ""}${link("进入" + modules[e.mod][0], e.mod)}</div><small>演示操作仅保存在当前浏览器。</small>`,
  );
}
function trend(up, v) {
  return `<span class="trend ${up ? "bad" : "good"}">${icon(up ? "arrow-up" : "arrow-down")}${v}</span>`;
}
function metrics(data) {
  return `<div class="stats">${data
    .map(([title, value, sub, ic, target], i) => {
      const tag = target ? "button" : "div";
      return `<${tag} class="metric" ${target ? 'data-go="' + target + '"' : ""}><span class="tick"><span class="avatar" style="--c:${colors[i]}">${icon(ic)}</span>${title}</span><strong>${value}</strong><small>${sub}</small>${target ? spark(i) : ""}</${tag}>`;
    })
    .join("")}</div>`;
}
const accounts = () => clouds.filter((_, i) => matches(i));
const billing = () => sum(accounts(), (c) => c.bill);
function overview() {
  const ac = accounts(),
    openEvents = active().filter(selected),
    savings = sum(
      optimizations.filter((o) => matches(o[1])),
      (o) => o[6],
    );
  return (
    metrics([
      [
        "服务可用性",
        (
          sum(ac, (c) => c.health * c.services) / sum(ac, (c) => c.services)
        ).toFixed(2) + "%",
        "近 24 小时",
        "heart-pulse",
        "health",
      ],
      [
        "本月云支出",
        money(billing()),
        "较上月同期 " +
          trend(true, ["8.6%", "6.2%", "9.1%", "12.5%", "10.2%"][account + 1]),
        "wallet",
        "cost",
      ],
      [
        "待处理事件",
        openEvents.length,
        `<span class="bad">${openEvents.filter((e) => e.level === 0).length} 项高危</span>`,
        "bell-ring",
        "events",
      ],
      [
        "预计每月节省",
        money(savings),
        optimizations.filter((o) => matches(o[1]) && o[6]).length +
          " 条优化建议",
        "trending-down",
        "opt",
      ],
    ]) +
    `<div class="charts">` +
    card(
      "云费用趋势",
      `<div class="legend"><span class="tick"><i class="dot" style="color:#3567fa"></i>本期费用</span><span class="tick"><i class="dot" style="color:#aa8bff"></i>上期费用</span><span>单位：元</span></div><div class="plot"></div>`,
      tabs(
        ["近 7 天", "近 14 天", "近 30 天"],
        [7, 14, 30].indexOf(days),
        "days",
      ),
    ) +
    card("云资源分布", ring(account), link("查看资源", "life")) +
    "</div>" +
    card(
      "待处理事件",
      eventTable(openEvents.slice(0, 5)),
      link("查看全部", "events"),
    )
  );
}

const detailBtn = (act, id, label = "查看详情") => btn(label, act, id, "link");
const sublist = (title, mod) =>
  card(title, eventTable(events.filter((e) => selected(e) && e.mod === mod)));
function health() {
  const list = services.filter((s) => matches(s[1]));
  return (
    card(
      "重点服务监控",
      table(
        "服务名称 云账号 服务类型 CPU 内存 响应时间 状态 操作",
        list.map(([name, c, type, cpu, mem, ms, id]) => {
          const alert = id != null && demo.states[id] < 2;
          return row(
            [
              name,
              brand(c),
              type,
              cpu == null ? "—" : cpu + "%",
              mem == null ? "—" : mem + "%",
              ms + " ms",
              alert ? priority(events[id].level) : pill("正常", "green"),
              detailBtn(
                "service",
                services.findIndex((s) => s[0] === name),
              ),
            ],
            "service",
            services.findIndex((s) => s[0] === name),
          );
        }),
      ),
      link("本机巡检", "pc"),
    ) + sublist("可用性与性能事件", "health")
  );
}
const bar = (v, max) =>
  `${((v * 100) / max).toFixed(1)}%<div class="barline"><div style="width:${Math.min(100, (v * 100) / max)}%;background:${v >= max ? "var(--red)" : v >= max * 0.75 ? "var(--orange)" : "var(--blue)"}"></div></div>`;
const committed = (c) =>
  sum(
    demo.requests.filter(
      (r) => [2, 3].includes(r.step) && (c == null || r.cloud === c),
    ),
    (r) => r.fee,
  );
const spent = (c) =>
  committed(c) + (c == null ? sum(clouds, (a) => a.bill) : clouds[c].bill);
function cost() {
  return (
    card(
      "公司月预算",
      section(
        `<div class="line"><h2>${money(spent())} / ${money(demo.company)}</h2><small>含已批准费用 ${money(committed())}</small></div>${bar(spent(), demo.company)}`,
      ),
      btn(icon("sliders-horizontal") + "预算设置", "budget"),
    ) +
    card(
      "账号费用与余额",
      table(
        "云账号 本月账单 余额 已批准费用 账号预算 预算使用率",
        accounts().map((c) => {
          const i = clouds.indexOf(c);
          return row([
            brand(i),
            money(c.bill),
            c.balance < 1000
              ? pill(money(c.balance) + " 余额偏低", "orange")
              : money(c.balance),
            money(committed(i)),
            money(demo.budgets[i]),
            bar(spent(i), demo.budgets[i]),
          ]);
        }),
      ),
    ) +
    sublist("费用事件快照", "cost")
  );
}
function budget() {
  const input = (label, v, id) =>
    `<label class="field">${label}（元）<input class="input" type="number" min="1" max="999999999" required id="${id}" value="${v}"></label>`;
  open(
    "演示预算设置",
    `<form id="budget">${input("公司月预算", demo.company, "company")}${input("单笔审批限额", demo.limit, "limit")}${clouds.map((c, i) => input(c.label, demo.budgets[i], "budget" + i)).join("")}<p class="note">单笔、账号或公司任一限额超出时，运维批准后还需财务复核。</p><button class="btn primary">保存预算</button></form>`,
  );
  $("#budget").onsubmit = (e) => {
    e.preventDefault();
    demo.company = +$("#company").value;
    demo.limit = +$("#limit").value;
    demo.budgets = clouds.map((_, i) => +$("#budget" + i).value);
    save("已更新演示预算");
  };
}
function life() {
  return (
    card(
      "到期与续费计划",
      table(
        "资源 云账号 类型 到期日 剩余时间 续费估算 操作",
        assets.flatMap(([name, c, t, d, p], i) => {
          if (!matches(c) || d > [Infinity, 7, 30][tab]) return [];
          const date = new Date();
          date.setDate(date.getDate() + d);
          return [
            row(
              [
                name,
                brand(c),
                t,
                date.toLocaleDateString("zh-CN"),
                pill(d + " 天", d <= 7 ? "red" : d <= 30 ? "orange" : "green"),
                money(p),
                detailBtn("life", i, "续费计划"),
              ],
              "life",
              i,
            ),
          ];
        }),
      ),
      tabs(["全部", "7 天内", "30 天内"]),
    ) + sublist("到期提醒", "life")
  );
}
function security() {
  const list = events.filter((e) => e.mod === "security" && selected(e));
  return (
    metrics(
      [
        ["异常登录", "login", "key-round"],
        ["权限变更", "privilege", "shield-alert"],
        ["安全告警", "alert", "radar"],
        ["待复核", null, "clipboard-check"],
      ].map(([title, k, ic], i) => [
        title,
        k
          ? list.filter((e) => e.id === [1, 5, 9][i]).length
          : list.filter((e) => demo.states[e.id] < 2).length,
        k ? "近 24 小时" : "未解决事件",
        ic,
      ]),
    ) +
    card(
      "安全事件复核",
      eventTable(
        list.filter(
          (e) => tab === 0 || demo.states[e.id] === (tab === 1 ? 2 : 0),
        ),
      ),
      tabs(["全部", "已解决"]),
    )
  );
}
function opt() {
  return (
    card(
      "优化建议与容量预测",
      table(
        "资源 云账号 建议 CPU P95 使用峰值 7天预测 月节省 操作",
        optimizations.flatMap(([name, c, t, p, peak, pred, s], i) => {
          if (!matches(c) || (tab === 1 && !s) || (tab === 2 && s)) return [];
          return [
            row(
              [
                name,
                brand(c),
                t,
                ...[p, peak, pred].map((x) => (x == null ? "—" : x + "%")),
                s ? `<b class="good">${money(s)}</b>` : pill("容量风险", "red"),
                detailBtn("opt", i, "查看方案"),
              ],
              "opt",
              i,
            ),
          ];
        }),
      ),
      tabs(["全部", "节省费用", "容量风险"]),
    ) + sublist("资源利用率事件", "opt")
  );
}
function plan(kind, i) {
  const renew = kind === "life",
    [name, cloud, t, n, price, , saving, desc] = renew
      ? assets[i]
      : optimizations[i];
  return {
    kind,
    i,
    cloud,
    title: (renew ? "续费" : t) + " · " + name,
    fee: renew ? price : saving ? 0 : 1200,
    detail: renew
      ? `${t} 剩余 ${n} 天，请核实续费周期和资源归属。`
      : desc +
        "。预计每月节省 " +
        money(saving) +
        "。执行前需检查依赖、容量和回退方案。",
  };
}
function over(r) {
  return (
    r.fee > 0 &&
    (r.fee > demo.limit ||
      spent(r.cloud) + r.fee > demo.budgets[r.cloud] ||
      spent() + r.fee > demo.company)
  );
}
const steps = [
  "待运维审批",
  "待财务复核",
  "待模拟执行",
  "已模拟执行",
  "已驳回",
];
const reqState = (r) =>
  pill(steps[r.step], ["blue", "orange", "purple", "green", "gray"][r.step]);
function requestDetail(r) {
  const existing = demo.requests.find(
    (a) => a.kind === r.kind && a.i === r.i && a.step !== 4,
  );
  if (r.step == null && existing) r = existing;
  const id = demo.requests.indexOf(r);
  open(
    id < 0 ? "变更方案" : "审批详情",
    `<h2>${esc(r.title)}</h2>` +
      fields({
        云账号: brand(r.cloud),
        预计新增费用: money(r.fee),
        单笔限额: money(demo.limit),
        账号可用预算: money(demo.budgets[r.cloud] - spent(r.cloud)),
        公司可用预算: money(demo.company - spent()),
        ...(id >= 0 ? { 状态: reqState(r) } : {}),
      }) +
      soft("方案说明", esc(r.detail)) +
      soft(
        "审批流程",
        (r.finance ?? over(r))
          ? "运维审批 → 财务复核 → 模拟执行"
          : "运维审批 → 模拟执行",
      ) +
      `<div class="tools">${id < 0 ? btn("提交模拟审批", "submit", r.kind + "-" + r.i, "btn primary") : r.step < 2 ? btn(r.step ? "模拟财务批准" : "模拟运维批准", "approve", id, "btn primary") + btn("驳回", "reject", id, "btn danger") : r.step === 2 ? btn("模拟执行", "execute", id, "btn primary") : ""}${link("审批中心", "review")}</div><small>本机模拟角色和预算预留，不会扣款或修改云资源。</small>`,
  );
}
function review() {
  return (
    card(
      "变更申请",
      table(
        "变更内容 云账号 新增费用 提交时间 状态 操作",
        demo.requests
          .flatMap((r, i) =>
            selected(r)
              ? [
                  row(
                    [
                      esc(r.title),
                      brand(r.cloud),
                      money(r.fee),
                      time(r.at),
                      reqState(r),
                      detailBtn("review", i),
                    ],
                    "review",
                    i,
                  ),
                ]
              : [],
          )
          .reverse(),
      ),
      link("发起续费", "life"),
    ) +
    section(
      "<p>先在资源生命周期或资源优化中提交方案，再体验运维与财务分级审批。所有操作仅在浏览器内模拟。</p>",
    )
  );
}
function logs() {
  return (
    card(
      "浏览器演示记录",
      table(
        "时间 操作",
        demo.logs.map((l) => row([time(l.at), esc(l.text)])),
      ),
      btn(icon("rotate-ccw") + "重置演示", "reset"),
    ) +
    section(
      "<p>重置会还原演示事件、预算、审批与操作记录。容器内的巡检事件和 RSI 草案会保留。</p>",
    )
  );
}

async function api(path, post = false) {
  const res = await fetch(path, {
    method: post ? "POST" : "GET",
    headers: { "X-CloudOps": "local" },
    signal: AbortSignal.timeout(6000),
  });
  if (!res.ok) throw Error(String(res.status));
  return res.json();
}
function local() {
  if (!hasPage("pc")) {
    $("#local").parentElement.hidden = true;
    $("#local").removeAttribute("data-go");
    return;
  }
  const p = pc?.probe,
    ok =
      p?.success &&
      p.status === "ok" &&
      !pc.active &&
      !pc.remaining &&
      pc.now - p.success < 60;
  if (pc?.server) {
    $("#local").innerHTML =
      '<strong><i class="dot good"></i>运营后台已连接</strong><small>独立服务 · 仅管理后台</small>';
    return;
  }
  $("#local").innerHTML =
    `<strong><i class="dot ${ok ? "good" : "bad"}"></i>${!pc ? "本机未连接" : ok ? "本机巡检中" : pc.remaining ? "本机演练中" : "巡检待确认"} ${icon("chevron-right")}</strong><small>Docker · ${p ? "最近 " + time(p.checked).split(" ").at(-1) : "等待采样"}</small><svg class="pulse" viewBox="0 0 150 28" preserveAspectRatio="none"><path fill="none" stroke="${ok ? "#10b78b" : "#eb8b2c"}" stroke-width="1.6" stroke-linejoin="round" d="M0 17h20l5 -6 6 8 6 -4 6 2h13l5 -9 5 14 8 -20 7 24 6 -12 4 3h16l6 -5 5 7 7 -3 6 1H150"/></svg>`;
}
function pcPage() {
  if (pc?.server)
    return card(
      "运营后台",
      section(
        fields({
          部署方式: "独立 HTTPS 服务",
          本机演练: "仅桌面版提供",
          生产告警: "由独立监听器管理，本后台不启动监听",
          云数据: "按账号配置和授权范围采集",
        }),
      ),
    );
  if (!pc) return empty("暂未获取本机状态，请稍后刷新");
  const p = pc.probe;
  return (
    card(
      "Docker 巡检 · local-probe.js",
      section(
        fields({
          采样周期: "15 秒",
          最近采样: p ? time(p.checked) : "等待中",
          响应: p
            ? pc.active
              ? "检测到异常"
              : p.status === "ok"
                ? "采样成功"
                : "采样失败 · " + esc(p.status)
            : "—",
          未恢复事件: pc.active,
          复盘草案: pc.drafts,
        }) +
          soft(
            "本机故障演练",
            pc.remaining
              ? "测试脚本正在返回空内容，约 " + pc.remaining + " 秒后自动恢复。"
              : "开始后，测试脚本将在约 52 秒内返回空内容。下一次巡检会记录异常，恢复后可在 RSI 模块查看复盘草案。",
          ),
      ),
      btn(
        icon(pc.remaining ? "power" : "play") +
          (pc.remaining ? "提前恢复" : "开始演练"),
        "drill",
        pc.remaining ? "end" : "start",
        "btn primary",
      ),
    ) +
    card(
      "本机事件记录",
      table(
        "资源 发现时间 最近更新 观测次数 最近结果 状态 复盘",
        pc.events.map((e) =>
          row([
            esc(e.resource),
            time(e.opened),
            time(e.updated),
            e.repeats,
            esc(e.detail),
            e.state === "open"
              ? pill("异常", "orange")
              : pill("已恢复", "green"),
            e.draft && hasPage("rsi")
              ? detailBtn("case", esc(e.id), "查看草案")
              : "—",
          ]),
        ),
      ),
      link("RSI 自我改进", "rsi"),
    )
  );
}
function rsi() {
  if (!knowledge) return empty("暂未获取技能库，请刷新重试");
  return (
    learning.header() +
    card(
      "技能库 · " + knowledge.skills.length,
      table(
        "规则名称 技能标识 回放结果 操作",
        knowledge.skills.map(({ rule }, i) =>
          row([
            esc(skillNames[rule] || rule),
            esc(rule),
            learning.mark(rule, replays[rule]),
            `<span class="tools" style="justify-content:flex-end">${detailBtn("skill", i, "查看技能")}${detailBtn("replay", i, "运行回放")}</span>`,
          ]),
        ),
      ),
      link("本机演练", "pc"),
    ) +
    card(
      "复盘草案 · " +
        knowledge.drafts.filter((d) => d.state === "pending").length +
        " 份待审核",
      table(
        "关联事件 生成时间 文件核对 状态 操作",
        knowledge.drafts.map((d, i) =>
          row(
            [
              `<b>${esc(skillNames[d.rule] || d.rule)}</b><small>${esc(d.id)}</small>`,
              time(d.at),
              d.valid ? "3 份一致" : "需复核",
              learning.badge(d),
              detailBtn("draft", i, "阅读全文"),
            ],
            "draft",
            i,
          ),
        ),
      ),
    ) +
    section(
      "<small>这里展示最近 50 份本机草案。正常与异常样本通过、草案文件一致后可保留本机候选，运行中的规则和技能保持不变。</small>",
    )
  );
}
function nav() {
  $("#quick").innerHTML = ["health", "cost", "life", "security", "opt", "rsi"]
    .filter(hasPage)
    .map(
      (k) =>
        `<button data-go="${k}" class="${page === k ? "active" : ""}">${icon(modules[k][1])}${modules[k][0]}</button>`,
    )
    .join("");
  $("#nav").innerHTML = Object.entries(modules)
    .filter(([k]) => k !== "pc" && hasPage(k))
    .map(([k, [title, ic]]) => {
      const count = !current.full
        ? 0
        : realContext()
          ? k === "security"
            ? txUI.urgent(contextAccount())
            : k === "review"
              ? workUI.pending(contextAccount())
              : 0
          : k === "events"
            ? active().length
            : k === "review"
              ? pending().length
              : 0;
      return (
        (k === "health"
          ? '<div class="group">运营模块</div>'
          : k === "review"
            ? '<div class="group">协作管理</div>'
            : "") +
        `<button data-go="${k}" class="${k === page ? "active" : ""}" ${k === page ? 'aria-current="page"' : ""}>${icon(ic)}${k === "review" && !demoMode ? "运营复核" : title}${count ? `<em>${count}</em>` : ""}</button>`
      );
    })
    .join("");
  $("#quick").hidden = !$("#quick").children.length;
  $("#bell").hidden = !current.full && !hasPage("events");
  $("#bell").classList.toggle(
    "empty",
    !current.full ||
      (realContext()
        ? !txUI.urgent(contextAccount())
        : !active().length && !pending().length),
  );
  $("#current").textContent = !page
    ? "访问权限"
    : page === "review" && !demoMode
      ? "运营复核"
      : modules[page][0];
}
function eventCenter() {
  const list = events.filter(
    (e) =>
      selected(e) &&
      (level < 0 || e.level === level) &&
      (!tab || demo.states[e.id] === tab - 1),
  );
  return card(
    "事件列表 · " + list.length,
    eventTable(list),
    tabs(["全部", "待处理", "处理中", "已解决"]),
  );
}
const pages = {
  ...(can("members") ? { users: () => usersUI.view() } : {}),
  links: () => linksUI.view(),
  overview,
  accounts: () => cloudUI.view("accounts", account),
  events: eventCenter,
  health,
  cost,
  life,
  security,
  opt,
  rsi,
  review,
  logs,
  pc: pcPage,
};
const panelTools = {
  can,
  icon,
  esc,
  open,
  toast,
  card,
  table,
  row,
  section,
  btn,
  pill,
  time,
  fields,
  soft,
  render,
  api,
  drawer,
};
const costUI = costPanel(panelTools);
const cloudUI = cloudPanel(panelTools, costUI);
const workUI = workPanel(panelTools, costUI, cloudUI, go);
const txUI = txPanel(panelTools, costUI, workUI);
workUI.enable(txUI.detail);
const linksUI = integrations(panelTools, workUI);
const learning = learningPanel(panelTools);
const usersUI = membersPanel(panelTools);
const scopedUI = scopedPanel({ ...panelTools, metrics, brand }, cloudUI);
let demoMode = false;
const canSwitch = () =>
  current.full &&
  [
    "overview",
    "cost",
    "health",
    "life",
    "security",
    "opt",
    "events",
    "review",
    "logs",
  ].includes(page);
const isCloud = () =>
  page &&
  (current.full
    ? page === "accounts" || (canSwitch() && !demoMode)
    : !isLive());
const isLive = () => ["rsi", "pc", "links", "users"].includes(page);
const realContext = () => isCloud() || isLive();
const contextAccount = () => (isLive() || page === "logs" ? -1 : account);
function content() {
  if (!isCloud()) return pages[page]();
  if (!current.accounts.length && page !== "logs")
    return empty("尚未分配云账号，请联系管理员。");
  if (!current.full)
    return page === "cost" ? costUI.view(account, "") : scopedUI.view(account);
  if (page === "accounts") return cloudUI.view(page, account);
  if (["overview", "review", "logs"].includes(page))
    return workUI.view(page, account);
  const regional = txUI.view(page, account);
  if (page === "cost") return costUI.view(account, regional);
  if (page === "life")
    return (
      regional +
      (account === -1 || account === 2
        ? cloudUI.resources(2, true)
        : account === 3
          ? section("七牛云已接入财务数据，当前没有实例到期清单。")
          : "")
    );
  if (page === "health") return regional + workUI.view(page, account);
  return regional;
}
const chartObserver = new ResizeObserver(() => plot($(".plot"), days, account));
function render() {
  nav();
  local();
  chartObserver.disconnect();
  if (!page) {
    $("#main").innerHTML = card(
      "尚未分配功能模块",
      section(
        "<p>请联系管理员分配账号和模块。你仍可在个人设置中修改密码或退出登录。</p>" +
          btn("个人设置", "identity-profile"),
      ),
    );
    return;
  }
  $("#main").innerHTML =
    `<div class="bar"><div class="tick"><h1>${$("#current").textContent}</h1><span class="eyebrow">${isCloud() ? icon("shield-check") + "云端只读" : isLive() ? icon("container") + "本机数据" : icon("flask-conical") + "演示数据"}</span></div><div class="tools">
${canSwitch() ? tabs(["真实数据", "演示数据"], demoMode ? 1 : 0, "mode") : page === "accounts" ? btn(icon("plus") + "添加云服务", "cloud-add", "", "btn primary") : ""}
${page === "overview" && isCloud() ? linksUI.shortcut(account) : ""}
${page === "events" && demoMode ? select("level", ["全部等级", "高危", "中危", "低危"], level, "filter") : ""}
${isLive() || (page === "logs" && current.full) || !current.accounts.length ? "" : accountFilter(icon, account)}
<button class="btn square" data-act="refresh" title="刷新" aria-label="刷新">${icon("refresh-cw")}</button></div></div><div class="stack">${content()}</div>`;
  if ($(".plot")) chartObserver.observe($(".plot"));
}
async function refresh(force = false) {
  if (!page) return;
  const requested = page;
  if (!current.full && isCloud()) {
    if (!current.accounts.length && page !== "logs") return;
    const changed =
      page === "cost" ? await costUI.fresh(force) : await scopedUI.load();
    if (
      requested === page &&
      (changed || force) &&
      !drawer.open &&
      document.activeElement?.id !== "scope-query"
    )
      render();
    return;
  }
  if (page === "users") {
    const changed = await usersUI.load();
    if (page === "users" && (changed || force) && !drawer.open) render();
  }
  if (page === "links") {
    const changed = await linksUI.load();
    if (page === "links" && (changed || force) && !drawer.open) render();
  }
  if (current.full && realContext()) {
    const changed = (
      await Promise.all([
        costUI.fresh(force),
        workUI.load(),
        ...(["accounts", "overview", "health", "life"].includes(page)
          ? [cloudUI.load()]
          : []),
      ])
    ).some(Boolean);
    if (isCloud() && changed && !drawer.open) render();
  }
  try {
    if (hasPage("pc")) pc = await api("/local-status");
  } catch {
    pc = null;
  }
  let knowledgeChanged = false;
  if (
    page === "rsi" &&
    (force ||
      (await learning.load()) ||
      !knowledge ||
      (pc && knowledge.drafts.length !== Math.min(50, pc.drafts)))
  )
    try {
      knowledgeChanged = true;
      knowledge = await api("/console/knowledge");
    } catch {
      knowledge = null;
    }
  local();
  if (page === "rsi" && force) await learning.load(true);
  if ((page === "pc" || (page === "rsi" && knowledgeChanged)) && !drawer.open)
    render();
}
function route() {
  drawer.close();
  document.body.classList.remove("expanded");
  const hash = location.hash.slice(1);
  page =
    Object.hasOwn(pages, hash) && hasPage(hash)
      ? hash
      : current.modules.find((k) => Object.hasOwn(pages, k)) || "";
  if (hash !== page)
    history.replaceState(
      null,
      "",
      location.pathname + location.search + (page ? "#" + page : ""),
    );
  scopedUI.reset(page);
  if (!canSwitch()) demoMode = false;
  tab = 0;
  level = -1;
  window.scrollTo(0, 0);
  render();
  if (isLive() || isCloud()) refresh();
}
function go(k) {
  if (!hasPage(k)) return toast("没有该模块的访问权限");
  if (k === page) route();
  else location.hash = k;
}
function search(bell) {
  if (bell && !current.full) return go("events");
  open(
    bell ? (realContext() ? "多云 · 高风险提醒" : "通知中心 · 演示") : "搜索",
    (bell
      ? ""
      : '<input id="query" class="input" placeholder="搜索模块、事件、资源或云账号">') +
      '<div id="results"></div>',
  );
  function results(q) {
    const list = [];
    const add = (title, hint, action, info = "") => {
      if ((title + hint + info).toLowerCase().includes(q))
        list.push(
          `<button class="rowlink" ${action}><span>${esc(title)}<small>${esc(hint)}</small></span>${icon("chevron-right")}</button>`,
        );
    };
    if (!bell)
      Object.entries(modules)
        .filter(([k]) => Object.hasOwn(pages, k) && hasPage(k))
        .forEach(([k, [label]]) => add(label, "控制台", 'data-go="' + k + '"'));
    if (!current.full) {
      scopedUI.search(add);
      $("#results").innerHTML =
        list.slice(0, 100).join("") || empty("暂无匹配记录");
      return;
    }
    if (realContext()) {
      const { data, offline } = costUI.snapshot();
      txUI.results(contextAccount(), bell, q, add);
      if (!bell)
        clouds.forEach((c, i) =>
          add(
            c.label,
            can("credentials") ? "只读采集配置" : "连接详情",
            `data-act="cloud-config" data-id="${i}"`,
          ),
        );
      const notice = offline
        ? "采集服务暂不可用，请刷新后复核。"
        : !data
          ? "正在读取告警，请稍后重新打开。"
          : "";
      $("#results").innerHTML =
        (notice ? empty(notice) : "") +
        (list.join("") ||
          (notice
            ? ""
            : empty(bell ? "当前范围暂无高风险提醒" : "暂无匹配记录")));
      return;
    }
    pending().forEach((r) =>
      add(
        r.title,
        steps[r.step],
        `data-act="review" data-id="${demo.requests.indexOf(r)}"`,
      ),
    );
    for (const e of bell ? active() : events)
      add(
        e.title,
        clouds[e.cloud].label + " · " + e.res,
        `data-act="event" data-id="${e.id}"`,
      );
    if (!bell)
      for (const [act, items] of [
        ["life", assets],
        ["opt", optimizations],
        ["service", services],
      ])
        items.forEach(([name, c, t], i) =>
          add(
            name,
            clouds[c].label + " · " + t,
            `data-act="${act}" data-id="${i}"`,
          ),
        );
    $("#results").innerHTML = list.join("") || empty();
  }
  results("");
  if (!bell) {
    $("#query").focus();
    $("#query").oninput = (e) => results(e.target.value.trim().toLowerCase());
  }
}

async function act(action, id) {
  if (!allowed(action)) return toast("当前角色没有此项权限");
  if (action.startsWith("identity-") || action.startsWith("member-"))
    return usersUI.action(action, id);
  if (action.startsWith("scope-")) return scopedUI.action(action.slice(6), id);
  const i = Number(id);
  if (action.startsWith("learn-")) {
    await learning.action(action.slice(6));
    if (action === "learn-run") await refresh(true);
    return;
  }
  if (action.startsWith("draft-")) {
    await learning.decide(knowledge.drafts, id, action.slice(6));
    await refresh(true);
    return;
  }
  if (action.startsWith("links-")) return linksUI.action(action.slice(6), id);
  if (action.startsWith("work-")) return workUI.action(action.slice(5), id);
  if (action.startsWith("tx-")) return txUI.action(action.slice(3), id);
  if (action.startsWith("cost-")) return costUI.action(action.slice(5), id);
  if (action === "cloud-config" || action === "cloud-add") await cloudUI.load();
  if (action.startsWith("cloud-")) return cloudUI.action(action.slice(6), id);
  switch (action) {
    case "mode":
      if (!current.full) return;
      demoMode = !!i;
      tab = 0;
      render();
      if (!demoMode) await refresh();
      return;
    case "menu":
      document.body.classList.toggle(
        innerWidth <= 980 ? "expanded" : "collapsed",
      );
      return;
    case "search":
    case "bell":
      return search(action === "bell");
    case "close":
      return drawer.close();
    case "days":
      days = [7, 14, 30][i];
      break;
    case "tab":
      tab = i;
      break;
    case "account":
      account = i;
      tab = 0;
      break;
    case "refresh":
      await refresh(true);
      if (!current.full) {
        render();
        return toast("已刷新当前模块");
      }
      if (isCloud() || page === "links" || page === "users") {
        render();
        toast("已刷新本机数据");
        return;
      }
      toast(
        pc && !(page === "rsi" && !knowledge)
          ? isLive()
            ? "已刷新本机状态"
            : "已刷新本机状态，演示数据为固定样本"
          : "无法读取本机数据",
      );
      break;
    case "event":
      return eventDetail(i);
    case "claim":
    case "resolve":
      demo.states[i] = action === "claim" ? 1 : 2;
      return save(
        (action === "claim" ? "已认领 · " : "已解决 · ") + events[i].title,
      );
    case "budget":
      return budget();
    case "service": {
      const [name, c, t, cpu, mem, ms, eventId] = services[i];
      return open(
        "服务详情",
        fields({
          服务名称: name,
          类型: t,
          云账号: brand(c),
          CPU: cpu == null ? "—" : cpu + "%",
          内存: mem == null ? "—" : mem + "%",
          响应时间: ms + " ms",
        }) +
          (eventId == null
            ? pill("暂无关联事件", "green")
            : btn("查看关联事件", "event", eventId)),
      );
    }
    case "life":
    case "opt":
      return requestDetail(plan(action, i));
    case "submit": {
      const [kind, n] = id.split("-"),
        r = plan(kind, +n);
      demo.requests.push({ ...r, step: 0, at: now() });
      save("已提交审批 · " + r.title);
      return go("review");
    }
    case "review":
      return requestDetail(demo.requests[i]);
    case "approve":
    case "reject":
    case "execute": {
      const r = demo.requests[i];
      if (action === "reject") r.step = 4;
      else if (action === "execute") r.step = 3;
      else if (r.step === 0) {
        r.finance = over(r);
        r.step = r.finance ? 1 : 2;
      } else r.step = 2;
      return save(steps[r.step] + " · " + r.title);
    }
    case "reset":
      return open(
        "重置演示数据",
        "<p>还原浏览器内的预算、事件、审批和操作记录。保留本机巡检与复盘草案。</p>" +
          btn("确认重置", "confirm", "", "btn danger"),
      );
    case "confirm":
      demo = seed();
      localStorage.removeItem(key);
      account = -1;
      drawer.close();
      toast("演示已重置");
      return go("overview");
    case "drill":
      await api("/console/drill/" + id, true);
      await refresh();
      return toast(
        id === "start" ? "本机演练已启动" : "已停止演练，等待下一次采样",
      );
    case "skill": {
      const s = knowledge.skills[i];
      return open(
        esc(skillNames[s.rule]),
        soft("规则说明", esc(s.description)) +
          "<pre>" +
          esc(s.content) +
          "</pre>" +
          btn("运行回放", "replay", i, "btn primary"),
      );
    }
    case "case":
      knowledge = await api("/console/knowledge");
      return act(
        "draft",
        knowledge.drafts.findIndex((d) => d.id === id),
      );
    case "draft": {
      const d = knowledge.drafts[i];
      if (!d) return toast("暂未找到该事件的本机草案");
      const skillIndex = knowledge.skills.findIndex((s) => s.rule === d.rule);
      const current = knowledge.skills[skillIndex]?.content || "";
      const appended = current && d.skill?.startsWith(current);
      return open(
        "本机复盘文档",
        (d.text ? "<pre>" + esc(d.text) + "</pre>" : "") +
          (d.skill
            ? soft(
                appended ? "建议追加到 SKILL.md" : "技能修订草案",
                esc(
                  appended ? d.skill.slice(current.length).trim() : d.skill,
                ).replaceAll("\n", "<br>"),
              )
            : "") +
          (skillIndex >= 0 ? btn("对照当前技能", "skill", skillIndex) : "") +
          learning.controls(d),
      );
    }
    case "replay": {
      const rule = knowledge.skills[i].rule;
      replays[rule] = await api(
        "/console/replay/" + encodeURIComponent(rule),
        true,
      );
      drawer.close();
      toast(skillNames[rule] + " · 正常和异常样本均通过");
      break;
    }
  }
  render();
}
document.addEventListener("click", async (e) => {
  const el = e.target.closest("[data-act],[data-go],[data-item]");
  if (!el) return;
  const { go: target, act: action, item, id } = el.dataset;
  if (target) {
    if (!hasPage(target)) return;
    if (el.dataset.range) txUI.focus(target, el.dataset.range);
    if (el.dataset.month) await costUI.action("month", el.dataset.month);
    if (el.dataset.scope !== undefined) account = Number(el.dataset.scope);
    return go(target);
  }
  el.disabled = true;
  try {
    await act(action || item, id);
  } catch (err) {
    drawer.close();
    toast("操作未完成，请检查本机服务后重试");
    console.error(err);
  } finally {
    el.disabled = false;
  }
});
document.addEventListener("change", (e) => {
  if (!["account", "level"].includes(e.target.id)) return;
  if (e.target.id === "account") {
    account = current.accounts.includes(accountKeys[+e.target.value])
      ? +e.target.value
      : -1;
    scopedUI.filters();
    tab = 0;
  } else level = +e.target.value;
  render();
});
document.addEventListener("keydown", (e) => {
  if (e.target.matches?.("tr[data-item]") && ["Enter", " "].includes(e.key)) {
    e.preventDefault();
    e.target.click();
    return;
  }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    search(false);
  }
});
$("#shade").onclick = () => document.body.classList.remove("expanded");
$("#profile").innerHTML =
  `<span>${esc(current.name.slice(0, 2).toUpperCase())}</span><div>${esc(current.name)}<small>${roles[current.role]}</small></div>${icon("chevron-down")}`;
$("#profile").title =
  current.name + " · " + roles[current.role] + " · 账号与安全";
$("#menu").innerHTML = icon("panel-left");
$("#search").innerHTML =
  icon("search") + "<span>搜索模块、事件、资源</span><kbd>Ctrl K</kbd>";
$("#bell").innerHTML = icon("bell");
window.onhashchange = route;
route();
if (!isLive() && !isCloud()) refresh();
let lastSnapshot = 0;
setInterval(() => {
  if (document.hidden || page === "users") return;
  if (
    !current.full &&
    isCloud() &&
    !["cost", "accounts", "logs", "review"].includes(page)
  ) {
    if (Date.now() - lastSnapshot < 30000) return;
    lastSnapshot = Date.now();
  }
  refresh();
}, 5000);
