import { accountKeys, clouds } from "./data.js";
import { call as fetch } from "./session.js";
import { buckets, expiring, usableBill, coverageCounts } from "./risk.js";

export { accountKeys };
const fmt = (v) =>
  v == null
    ? "—"
    : "¥" +
      (v / 100).toLocaleString("zh-CN", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      });
const sum = (a, get) => a.reduce((t, v) => t + get(v), 0);
const stateLabel = {
  new: "待跟进",
  tracking: "跟进中",
  pending: "待复核",
  reviewed: "已复核",
  changed: "风险已更新",
};
const stateColor = {
  new: "gray",
  tracking: "blue",
  pending: "orange",
  reviewed: "green",
  changed: "red",
};
const moneyShort = (v) =>
  Math.abs(v) < 1000000
    ? Math.round(v / 100).toLocaleString("zh-CN")
    : (v / 1000000).toFixed(2) + "万";
const ages = (t) =>
  !t
    ? "未采集"
    : Math.max(0, Math.floor(Date.now() / 60000 - t / 60)) < 1
      ? "刚刚"
      : Math.floor(Date.now() / 60000 - t / 60) < 60
        ? Math.floor(Date.now() / 60000 - t / 60) + " 分钟前"
        : Math.floor((Date.now() / 1000 - t) / 3600) + " 小时前";
const late = (t) => !t || Date.now() / 1000 - t > 7500;
const caps = { balance: "可用余额", bill: "月账单", instances: "实例状态" };
const byRisk = (a, b) => b.level - a.level || (a.days ?? 1e6) - (b.days ?? 1e6);
export function workPanel(
  {
    icon,
    esc,
    api,
    btn,
    pill,
    render,
    drawer,
    toast,
    table,
    card,
    row,
    section,
    fields,
    open,
    soft,
  },
  book,
  cloud,
  go,
) {
  let cache,
    offline = false,
    seq = 0,
    tab = "all",
    logTab = 0,
    handler,
    extra = () => "",
    addon = () => "";
  const enable = (cb) => {
    handler = cb;
  };
  const plugins = (slot, f) => {
    if (slot === "detail") extra = f;
    else addon = f;
  };
  const cached = () => cache || { cases: {}, history: [] };
  async function load() {
    const n = ++seq;
    try {
      const v = await api("/console/work");
      if (seq !== n) return false;
      const changed = offline || JSON.stringify(v) !== JSON.stringify(cache);
      cache = v;
      offline = false;
      return changed;
    } catch {
      if (n !== seq) return false;
      const changed = !offline;
      offline = true;
      return changed;
    }
  }
  const list = (idx) =>
    accountKeys.flatMap((k, i) =>
      idx === -1 || idx === i
        ? (book.snapshot().data?.accounts[k]?.assets || []).map((a) => ({
            ...a,
            idx: i,
          }))
        : [],
    );
  const entry = (a) => cached().cases[a.id];
  const stage = (a) => {
    const c = entry(a);
    return !c || c.state === "new"
      ? "new"
      : c.signal !== a.signal
        ? "changed"
        : c.state;
  };
  const badge = (a) => pill(stateLabel[stage(a)], stateColor[stage(a)]);
  const tracked = (a) => !["new", "changed"].includes(stage(a));
  const link = (t, target) =>
    `<button data-go="${target}" class="link">${t} ${icon("arrow-right")}</button>`;
  const op = (t, k, id = "", c = "link") => btn(t, "work-" + k, id, c);
  const find = (id) => list(-1).find((r) => r.id === id);
  const stamp = (t) =>
    t
      ? new Date(t * 1000).toLocaleString("zh-CN", {
          hour12: false,
          timeZone: "Asia/Shanghai",
        })
      : "—";
  const short = (k) => clouds[accountKeys.indexOf(k)]?.label || "本机";
  const openCase = (id) => {
    const a = find(id);
    if (!a) return toast("资源不在当前清单，请刷新后重试");
    handler(a);
  };
  const pending = (idx) =>
    list(idx).filter((r) => stage(r) === "pending").length;
  const showShortcut = (r) => (r?.id ? op("详情", "case", r.id) : "");
  function detail(a) {
    const s = stage(a),
      actions = [];
    if (offline || !cache || !a.signal)
      return soft("只读快照", "当前无法访问跟进记录，稍后刷新再试。");
    if (book.snapshot().data.accounts[accountKeys[a.idx]].paused)
      return soft("账号已暂停", "恢复采集后可更新本机跟进记录。");
    const add = (text, action, primary = false) =>
      actions.push(op(text, action, a.id, primary ? "btn primary" : "btn"));
    if (s === "pending") {
      add("记录复核结果", "confirm", true);
      add("退回跟进", "return");
    } else {
      if (s === "tracking") add("取消跟进", "untrack");
      else add(s === "reviewed" ? "重新跟进" : "开始跟进", "track", true);
      add("提交复核", "submit", s === "tracking");
    }
    const recent = entry(a);
    return (
      `<div class="work-box"><div class="line"><h3>本机跟进</h3>${badge(a)}</div>
    <small>${s === "changed" ? "风险依据有变化，请重新核对。" : recent ? stamp(recent.updated) + " · 协作记录保存在本机数据卷。" : "本地复核仅记录进展，不改变云端状态。"}</small><div class="tools">${actions.join("")}</div></div>` +
      extra(a)
    );
  }
  async function action(k, id) {
    if (k === "case") return openCase(id);
    if (k === "tab") {
      tab = id;
      render();
      return;
    }
    if (k === "history") {
      logTab += Number(id);
      render();
      return;
    }
    if (k === "month") {
      await book.action("month", id);
      go("cost");
      return;
    }
    const a = find(id);
    if (!a) return toast("当前记录不可用");
    if (k === "confirm")
      return open(
        "记录本地复核结果",
        soft(
          "确认已核对当前风险",
          esc(a.product) + " · " + esc(a.name || a.ref),
        ) +
          fields({
            云账号: clouds[a.idx].label,
            地域: esc(a.region),
            风险项: a.warnings.length,
          }) +
          soft(
            "复核范围",
            "确认后保留原始告警和观测数据，不会授权或执行续费、变更、付款。风险级别、关键证据或到期日变化时重新提醒。",
          ) +
          `<div class="tools">${op("已核对，记录复核", "review", id, "btn primary")}${op("返回详情", "case", id, "btn")}</div>`,
      );
    const res = await fetch("/console/work/" + id + "/" + k, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CloudOps": "local" },
      body: JSON.stringify({
        version: entry(a)?.version || 0,
        signal: a.signal,
      }),
      signal: AbortSignal.timeout(12000),
    });
    if (!res.ok) {
      await Promise.all([load(), book.fresh(true)]);
      drawer.close();
      render();
      toast(
        res.status === 409
          ? "记录或风险依据已变化，请重新打开详情"
          : "未能记录，请核对采集状态",
      );
      return;
    }
    await load();
    render();
    openCase(id);
    toast("已更新本机记录，云端未变更");
  }
  function review(idx) {
    if (!cache)
      return section(offline ? "协作记录暂不可用" : "正在加载复核清单…");
    const items = list(idx)
      .filter((a) => stage(a) !== "new")
      .sort(byRisk);
    const options = [
      ["all", "全部"],
      ["pending", "待复核"],
      ["tracking", "跟进中"],
      ["changed", "风险已更新"],
      ["reviewed", "已复核"],
    ];
    const tabs = `<div class="tabs work-tabs">${options.map(([k, l]) => op(l + " " + items.filter((r) => k === "all" || stage(r) === k).length, "tab", k, tab === k ? "active" : "")).join("")}</div>`;
    const rows = items
      .filter((a) => tab === "all" || stage(a) === tab)
      .map((a) =>
        row(
          [
            `<div class="costname"><b>${esc(a.product)}</b><small>${esc(a.name || a.ref)}</small></div>`,
            clouds[a.idx].label + "<small>" + esc(a.region) + "</small>",
            badge(a),
            `<span class="tx-id">${esc(a.warnings[0]?.title || "未触发规则")}</span>`,
            stamp(entry(a).updated),
            showShortcut(a),
          ],
          "work-case",
          a.id,
        ),
      );
    return (
      card(
        "运营复核",
        `<div class="cfilters">${tabs}</div>` +
          (rows.length
            ? table("资源 账号 状态 主要风险 最近处理 详情", rows)
            : section(
                soft(
                  "当前范围暂无记录",
                  "在事件中心打开一条资源提醒，选择「开始跟进」或「提交复核」。",
                ),
              )) +
          section(
            "<small>仅记录本机复核，未启用生产审批或云端变更。已暂停或不再返回的资源可通过操作记录追溯。</small>",
          ),
        link("事件中心", "events"),
      ) + audit(5)
    );
  }
  function audit(limit = 15) {
    const rows = cached().history;
    const n = Math.max(1, Math.ceil(rows.length / limit));
    const sub = limit !== 15;
    logTab = Math.min(Math.max(0, logTab), n - 1);
    const logs = rows
      .slice(sub ? 0 : logTab * limit, sub ? limit : (logTab + 1) * limit)
      .map((l) =>
        row([
          stamp(l.at),
          `<div class="scope-name">${esc(l.event)}</div>`,
          esc(short(l.account)),
          esc(l.actor),
          find(l.ref) ? op("查看", "case", l.ref) : l.ref ? esc(l.ref) : "—",
        ]),
      );
    return card(
      "本机操作记录",
      logs.length
        ? table("时间 操作 范围 操作人 对象", logs) +
            (sub
              ? ""
              : `<div class="costpager"><small>保留最近 ${rows.length} 条可见操作</small><div class="tools">${op("上一页", "history", "-1")} ${logTab + 1} / ${n} ${op("下一页", "history", "1")}</div></div>`)
        : section(
            "<small>还没有本机协作记录。采集配置、预算、跟进及回放操作会记录在这里。</small>",
          ),
      sub
        ? link("全部记录", "logs")
        : "<small>按时间倒序 · 仅显示最近 150 条</small>",
    );
  }

  function view(page, idx) {
    if (page === "logs") return audit();
    if (page === "review") return review(idx);
    const { data: b, offline: billOff } = book.snapshot(),
      { data: c, offline: cloudOff } = cloud.snapshot();
    if (!b || !c)
      return section(
        billOff || cloudOff
          ? "未能连接采集服务，请检查本机容器。"
          : "正在汇总只读采样…",
      );
    const accounts = c.accounts
      .map((a, i) => ({ ...a, i, cost: b.accounts[a.id] }))
      .filter((a) => idx === -1 || idx === a.i);
    const resources = list(idx),
      months = b.months.slice(0, -1),
      m = b.months.at(-1);
    const amount = (a, m) => a.cost.history[m]?.total;
    const ready = (a, m) => usableBill(a.cost, m) && !a.paused;
    const total = (m) => {
      const set = accounts.filter((a) => ready(a, m));
      return {
        value: set.length ? sum(set, (a) => amount(a, m)) : null,
        count: set.length,
      };
    };
    const selected = total(m),
      last = total(months.at(-1)),
      past = total(months.at(-2));
    const severe = resources.filter((a) => a.level === 3).sort(byRisk);
    const due = resources.filter(expiring);
    const groups = buckets(due);
    const manual = groups.reduce((count, g) => count + g.attention, 0);
    const lifecycle = card(
      "续费日程",
      `<div class="renewal-track">${groups.map((g, i) => `<button data-go="life" data-range="${g.name}" class="renewal-window ${i < 2 && g.n ? "priority" : ""}"><span>${g.name}${icon("chevron-right")}</span><strong>${g.n}<small> 项</small></strong><small>人工确认 ${g.attention} · 自动续费 ${g.n - g.attention}</small></button>`).join("")}</div><div class="renewal-caption">仅统计有到期提醒的独立续费项。随主机到期的磁盘与快照保留期单独核验。${due.length ? `<button class="link" data-go="life" data-range="30 天内到期">全部 ${due.length} 项${icon("arrow-right")}</button>` : ""}</div>`,
      `<button class="link" data-go="life" data-range="待人工续费确认">人工确认 ${manual} 项 ${icon("arrow-right")}</button>`,
    );
    const checks = accounts.flatMap((a) =>
      a.scopes.map((key) => {
        const result = a.results[key];
        const state = a.paused
          ? "已暂停"
          : a.source === "none"
            ? "未配置"
            : result?.error
              ? "需复查"
              : !result?.at
                ? "待采集"
                : late(result.at)
                  ? "快照过期"
                  : result.pending
                    ? "待出账"
                    : "已更新";
        return { key, a, result, state };
      }),
    );
    const failures = checks.filter(
      (q) => !["已更新", "待出账"].includes(q.state),
    );
    const covered = accounts.filter(
      (a) => !failures.some((q) => q.a === a) && a.scopes.length > 0,
    ).length;
    const budget = b.budgets.plans[m] || b.budgets.plans.default;
    const limit = budget?.limits[idx < 0 ? "company" : accountKeys[idx]];
    const pct =
      limit && selected.value != null ? (selected.value * 100) / limit : null;
    const coverageText =
      selected.count + "/" + accounts.length + " 个账号已出账";
    const tile = (label, v, sub, ic, color, to) =>
      `<button class="op-tile card" data-go="${to}" ${to === "security" ? 'data-range="高风险"' : to === "cost" ? 'data-month="' + m + '"' : ""}><span>${icon(ic)}${label}</span><strong class="${color}">${v}</strong><small>${sub}</small></button>`;
    const lead = `<div class="op-tiles">
    ${tile("本月累计", fmt(selected.value), coverageText, "wallet", "", "cost")}
    ${tile("高风险", severe.length, "30 天内到期 " + due.length + " 项", "shield-alert", severe.length ? "bad" : "", "security")}
    ${tile("基础查询", covered + " / " + accounts.length, failures.length ? "有 " + failures.length + " 项需检查" : "已启用账号 · 每小时更新", "cloud", failures.length ? "warn" : "good", "health")}
    ${tile(idx < 0 ? "公司预算" : "账号预算", pct == null ? (limit ? "待出账" : "未设置") : pct.toFixed(1) + "%", limit ? (selected.count < accounts.length ? "数据不全 · " : "") + "月限额 " + fmt(limit) : "设置限额与预警比例", "gauge", pct >= 100 ? "bad" : pct != null && pct >= budget?.warning ? "warn" : "", "cost")}</div>`;
    const columns = accounts.map((a) => {
      const q = checks.filter((x) => x.a === a);
      const v = a.cost.inventory;
      const relevant = resources.filter((x) => x.idx === a.i);
      const expiries = relevant.filter(expiring);
      const districts = v?.regions?.length;
      const problems = q.filter((x) => failures.includes(x));
      const missing = Object.entries(v?.failures || {}).map(([k, d]) =>
        esc(k + " · " + d),
      );
      const tag = problems.length
        ? pill(problems[0].state, "orange")
        : a.busy
          ? pill("同步中", "blue")
          : pill("基础查询正常", "green");
      return row(
        [
          `<b class="brand"><i class="dot" style="background:${clouds[a.i].color}"></i>${clouds[a.i].label}</b><small>${a.paused ? "已暂停" : a.source === "none" ? "未配置" : districts ? "CVM / CBS · " + districts + " 区" : a.i === 3 ? "财务接口" : esc(a.region)}</small>`,
          tag +
            `<small class="op-wrap">${problems.length ? esc(problems.map((x) => caps[x.key]).join("、")) + "需检查" : missing[0] || (q.map((x) => x.state).includes("待出账") && "本月待出账") || "已启用查询均成功"}</small>`,
          `<b>${fmt(amount(a, m))}</b><small>${ready(a, m) ? "本月累计" : amount(a, m) != null ? "历史快照" : "本月暂无账单"}</small>`,
          `${fmt(a.results.balance?.value)}<small>${a.results.balance?.error || a.paused ? "历史快照" : ages(a.results.balance?.at)}</small>`,
          `${relevant.length || "—"}<small>${expiries.length ? expiries.length + " 项近期到期" : relevant.length ? "已归集记录" : "暂无清单"}</small>`,
          btn("管理", "cloud-config", a.i, "link"),
        ],
        "cloud-config",
        a.i,
      );
    });
    const accountTable = card(
      "云账号概况",
      '<div class="op-coverage">' +
        table("云账号 查询状态 本月账单 可用余额 资源记录 设置", columns) +
        "</div>",
      link("账号配置", "accounts"),
    );
    const warn = [
      offline ? "跟进日志不可用" : null,
      billOff ? "账单服务离线，显示缓存" : null,
      cloudOff ? "采集服务离线，显示缓存" : null,
    ].filter(Boolean);
    const banner = warn.length
      ? '<div class="costwarn">' + warn.join(" · ") + "</div>"
      : "";
    if (page === "health") {
      const coverageRows = accounts.map((a) => {
        const count = coverageCounts(resources.filter((r) => r.idx === a.i));
        const inv = a.cost.inventory;
        const controls = (group, n) =>
          n
            ? `<button class="link" data-go="security" data-scope="${a.i}" data-range="${group}" aria-label="${clouds[a.i].label} ${group} ${n} 项">${n} ${icon("chevron-right")}</button>`
            : "—";
        const valid = months.filter((m) => ready(a, m)).length;
        const regional = inv?.regions.filter((region) =>
          ["CVM", "CBS"].every(
            (key) =>
              inv.sources[key + " " + region] != null &&
              !inv.failures[key + " " + region],
          ),
        ).length;
        const state = a.paused
          ? "已暂停 · 历史快照"
          : !a.cost.enabled
            ? "费用查询未启用"
            : count.stale
              ? count.stale + " 项快照待核实"
              : a.i < 2
                ? "CVM / CBS " +
                  (regional ?? 0) +
                  "/" +
                  (inv?.regions.length || "—") +
                  " 区"
                : "按计费项归集";
        return row([
          `<b>${clouds[a.i].label}</b><small>${state}</small>`,
          valid + " / 6",
          controls("有费用或续费", count.total),
          controls("已匹配实例清单", count.instance),
          controls("仅续费登记", count.renewal),
          controls("付费项待核实", count.finance),
        ]);
      });
      const coverageCard = card(
        "付费项核验范围",
        table(
          "账号 完整月账单 有费用或续费 匹配实例 仅续费登记 仅财务记录",
          coverageRows,
        ) +
          section(
            "<small>点击数字查看风险依据。按去重计费记录统计，后三列互斥。财务记录包含历史费用和计量分组，无法据此判断资源是否仍在运行。</small>",
          ),
        link("全部风险", "security"),
      );
      const results = [...checks]
        .sort(
          (x, y) => Number(failures.includes(y)) - Number(failures.includes(x)),
        )
        .map(({ a, result: r, state, key }) => {
          const stale = state !== "已更新" && state !== "待出账";
          const val = !r?.at
            ? "—"
            : key === "instances"
              ? r.value.running + " / " + r.value.total + " 台运行中"
              : fmt(r.value);
          return row([
            `${clouds[a.i].label}<small>${caps[key]}${key === "instances" ? " · " + esc(a.region) : ""}</small>`,
            pill(state, stale ? "orange" : r.pending ? "blue" : "green"),
            val +
              `<small>${stale && r?.at ? "上次成功 · " : ""}${key === "bill" ? esc(r?.period || "") : ""}</small>`,
            `<span title="${stamp(r?.at)}">${ages(r?.at)}</span>`,
            `<span class="op-wrap">${esc(r?.error || (r?.pending ? "上月结算，等待本月出账" : a.paused ? "已暂停" : r?.at ? stamp(r.at) : "待采集"))}</span>`,
            btn("检查", "cloud-config", a.i, "link"),
          ]);
        });
      return (
        banner +
        card(
          "数据源健康",
          table("采集项 结果 数值 最近成功 状态说明 配置", results) +
            section(
              "<small>基础查询与资源清单分开核验。实例运行状态不能证明应用可用。</small>",
            ),
          link("本机巡检", "pc"),
        ) +
        coverageCard +
        accountTable
      );
    }
    const max = Math.max(
      1,
      ...months.map((x) =>
        sum(accounts, (a) => (ready(a, x) ? Math.max(0, amount(a, x)) : 0)),
      ),
    );
    const years = months
      .map((x) => {
        const data = total(x);
        const pieces = accounts
          .filter((a) => ready(a, x))
          .map(
            (a) =>
              `<i title="${clouds[a.i].label} · ${fmt(amount(a, x))}" style="height:${(Math.max(0, amount(a, x)) / max) * 100}%;background:${clouds[a.i].color}"></i>`,
          )
          .join("");
        return op(
          `<b>${data.value != null ? moneyShort(data.value) : "—"}${data.count === accounts.length ? "" : "*"}</b><span>${pieces}</span><small>${+x.slice(-2)}月</small>`,
          "month",
          x,
          "op-vertical",
        ).replace("<button", `<button title="${x} 账期 · ${fmt(data.value)}"`);
      })
      .join("");
    const change =
      last.count === accounts.length &&
      past.count === accounts.length &&
      past.value > 0
        ? ((last.value - past.value) / past.value) * 100
        : null;
    const chart = card(
      "六个月费用",
      `<div class="op-chart">${years}</div><div class="op-key">${accounts.map((a) => `<span><i class="dot" style="background:${clouds[a.i].color}"></i>${clouds[a.i].label.split(" · ").at(-1)}</span>`).join("")}<small>${months.some((x) => total(x).count !== accounts.length) ? "* 账单不完整" : "完整自然月 · 元"}</small></div>`,
      change == null
        ? link("费用明细", "cost")
        : `<small>${months.at(-1)} 环比 <b class="${change > 0 ? "bad" : "good"}">${change > 0 ? "+" : ""}${change.toFixed(1)}%</b></small>`,
    );
    const priorities = resources
      .filter((a) => a.level > 1)
      .sort(byRisk)
      .slice(0, 5);
    const urgentBox = card(
      "优先处理",
      `<div class="op-list">${priorities.map((a) => `<button class="op-next" data-act="work-case" data-id="${a.id}"><span class="op-severity ${a.level === 3 ? "high" : ""}">${icon(a.days != null ? "calendar-clock" : "circle-alert")}</span><span><b>${esc(a.product)} · ${esc(a.warnings[0].title)}</b><small>${clouds[a.idx].label} / ${esc(a.region)} · ${esc(a.name || a.ref)}</small></span>${icon("chevron-right")}</button>`).join("") || '<p class="note">当前可用数据没有紧急和需复核项。请同时核实采集范围。</p>'}</div>`,
      link("全部事件", "events"),
    );
    const footer = `<div class="op-strip"><b>${icon("radar")}巡检范围</b><span>${resources.length} 条资源及计费记录</span><span>${resources.filter(tracked).length} 条已跟进</span><span>${b.active.length || b.queued ? "正在同步账单和清单" : failures.length ? "存在查询缺口" : "基础查询已完成"}</span>${link("查看数据源", "health")}</div>`;
    return (
      banner +
      lead +
      `<div class="op-grid">${chart}${urgentBox}</div>` +
      lifecycle +
      accountTable +
      footer +
      addon()
    );
  }
  return {
    load,
    view,
    tracked,
    stage,
    stageTitle: (r) => stateLabel[stage(r)],
    pending,
    detail,
    action,
    enable,
    plugins,
    list,
    badge,
    openCase,
  };
}
