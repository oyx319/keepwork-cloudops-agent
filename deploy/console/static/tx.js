import {
  windows,
  windowOf,
  expiring as due,
  csvCell,
  usableBill,
} from "./risk.js";
import { accountKeys as keys } from "./operations.js";
const actualState = (a) =>
  a.evidence === "实例清单"
    ? status[a.state] || a.state || "未核实"
    : a.evidence === "续费清单"
      ? "仅续费登记"
      : "未核实";
const names = ["腾讯云 A", "腾讯云 B", "火山引擎", "七牛云"];
const labels = ["未触发", "关注", "需复核", "高风险"];
const hues = ["gray", "blue", "orange", "red"];
const status = {
  RUNNING: "运行中",
  NORMAL: "正常",
  ATTACHED: "已挂载",
  BIND: "已绑定",
  ISOLATED: "已隔离",
  UNBIND: "未绑定",
  UNATTACHED: "未挂载",
  STOPPED: "已关机",
  ARREARS: "欠费",
};
const byPage = {
  events: [
    "风险事件",
    "风险依据",
    "按资源合并当前提醒。打开详情可查看全部原因，标记跟进后仍会保留提醒。",
  ],
  life: [
    "续费与保留期限",
    "到期日",
    "按风险和到期日排序。随主机续费的磁盘和快照保留期限单独标注。",
  ],
  opt: [
    "资源优化清单",
    "优化机会",
    "按实际监控、闲置状态和账单变化筛查。建议需复核业务负载，未估算无依据的节省金额。",
  ],
  security: [
    "付费资源风险",
    "风险依据",
    "覆盖到期、状态、成本、网络和备份风险。未触发规则不代表无风险，未进行漏洞扫描。",
  ],
  cost: [
    "全地域资源明细",
    "费用风险",
    "按分析账期统计折后费用。当月消耗为分摊金额，不再计入账单。",
  ],
};
const sum = (arr, f) => arr.reduce((s, x) => s + (f(x) || 0), 0);
const money = (n) =>
  n == null
    ? "—"
    : "¥" +
      (n / 100).toLocaleString("zh-CN", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      });
const uniq = (arr) =>
  [...new Set(arr)].sort((a, b) => a.localeCompare(b, "zh"));
const has = (r, kind) => r.warnings.some((w) => w.kind === kind);
const markKey = (r) => "cloudops.tx.v1." + r.id;
const legacy = (r) => !!localStorage.getItem(markKey(r));
const low = (r) => has(r, "优化") && r.cpu;
const searchable = (r) =>
  [
    names[r.idx],
    r.product,
    r.ref,
    r.name,
    r.code,
    r.region,
    r.evidence,
    r.parent,
    r.renewal,
    ...r.zones,
    ...r.warnings.map((w) => w.title),
  ]
    .join(" ")
    .toLowerCase();
const makeFilters = (marked) => ({
  全部提醒: (r) => r.level > 0,
  待跟进: (r) => r.level > 0 && !marked(r),
  关注: (r) => r.level === 1,
  全部记录: () => true,
  有费用或续费: (r) => r.direct,
  已匹配实例清单: (r) => r.direct && r.coverage === "instance",
  付费项待核实: (r) => r.direct && r.coverage === "finance",
  仅历史账单: (r) => r.evidence === "历史账单",
  仅财务记录: (r) => !["实例清单", "续费清单"].includes(r.evidence),
  仅本月消耗: (r) => r.evidence === "本月消耗",
  仅续费登记: (r) => r.evidence === "续费清单",
  高风险: (r) => r.level === 3,
  需复核: (r) => r.level === 2,
  "30 天内到期": due,
  ...Object.fromEntries(
    windows.map((label) => [label, (r) => windowOf(r) === label]),
  ),
  待人工续费确认: (r) => due(r) && r.renewal !== "自动续费",
  费用增加: (r) => has(r, "费用"),
  低负载主机: low,
  优化建议: (r) => has(r, "优化"),
  备份保留: (r) => has(r, "备份") || r.renewal === "快照保留",
  网络复核: (r) => has(r, "网络"),
  状态待核实: (r) => has(r, "核验"),
  随主机续费: (r) => r.renewal === "随主机",
  未触发规则: (r) => r.level === 0,
  已标记跟进: marked,
});
export function txPanel(
  {
    btn,
    esc,
    open,
    fields,
    soft,
    pill,
    table,
    row,
    card,
    section,
    icon,
    time,
    render,
    toast,
  },
  book,
  work,
) {
  const marked = (r) => work.tracked(r) || legacy(r);
  const filters = makeFilters(marked);
  let selected;
  function focus(route, group) {
    if (Object.hasOwn(filters, group)) selected = { route, group };
  }
  let page,
    filter,
    data,
    period,
    items = [],
    accounts = [],
    state = {},
    expanded = false,
    shown = [],
    searchHits = [],
    current;
  const button = (title, op, id = "", cls = "link") =>
    btn(title, "tx-" + op, id, cls);
  const available = (idx) => (idx < 0 ? [0, 1, 2, 3] : [idx]);
  const list = (idx) =>
    available(idx).flatMap((i) =>
      (book.snapshot().data?.accounts[keys[i]]?.assets || []).map((a) => ({
        ...a,
        idx: i,
      })),
    );
  const urgent = (idx) => list(idx).filter((r) => r.level === 3).length;
  const tag = (a) => pill(labels[a.level], hues[a.level]);
  const def = () => ({
    region: "全部地域",
    product: "全部产品",
    group: page === "events" ? "全部提醒" : "全部记录",
    sort:
      page === "cost" ? "账期费用" : page === "opt" ? "优化优先" : "风险优先",
    q: "",
    n: 0,
  });
  const amount = (r, m) =>
    !usableBill(data.accounts[keys[r.idx]], m) ? null : (r.bills[m] ?? 0);
  const half = (r) =>
    data.months.slice(0, -1).some((m) => amount(r, m) != null)
      ? sum(data.months.slice(0, -1), (m) => amount(r, m))
      : null;
  const option = (field, title, opts) =>
    `<label class="select"><span>${esc(state[field])}</span>${icon("chevron-down")}<select aria-label="${title}" data-tx="${field}">${opts.map((o) => `<option ${state[field] === o ? "selected" : ""}>${esc(o)}</option>`).join("")}</select></label>`;
  function controls() {
    return `<div class="cfilters tx-filters">${option("region", "资源地域", ["全部地域", ...uniq(items.map((r) => r.region))])}${option("product", "资源产品", ["全部产品", ...uniq(items.map((r) => r.product))])}${option("group", "风险和范围", Object.keys(filters))}${option("sort", "资源排序", ["风险优先", "到期时间", "账期费用", "半年费用", "本月消耗", "优化优先"])}<input class="input" type="search" id="tx-query" aria-label="搜索付费资源" placeholder="资源 ID、名称或风险" value="${esc(state.q)}">${button("重置", "reset")}</div>`;
  }
  const best = (r) =>
    page === "opt" && r.level !== 3
      ? r.warnings.find((w) => ["优化", "性能", "费用"].includes(w.kind)) ||
        r.warnings[0]
      : r.warnings[0];
  function summary() {
    const cvm = items.filter((a) => a.sources.includes("CVM"));
    const direct = items.filter((a) => a.direct);
    const cards =
      page === "events"
        ? [
            ["全部提醒", items.length, "有提醒的记录", "按资源合并"],
            [
              "高风险",
              items.filter(filters.高风险).length,
              "高风险",
              "优先处理",
            ],
            [
              "需复核",
              items.filter(filters.需复核).length,
              "需复核",
              "核对业务影响",
            ],
            [
              "已标记跟进",
              items.filter(marked).length,
              "已标记跟进",
              "本地跟进记录",
            ],
          ]
        : [
            [
              "全部记录",
              items.length,
              "全地域记录",
              uniq(items.map((a) => a.region)).length + " 个地域分类",
            ],
            [
              "有费用或续费",
              direct.length,
              "有费用或续费",
              uniq(direct.map((a) => a.code)).length + " 类产品",
            ],
            ...(page === "opt"
              ? [
                  [
                    "低负载主机",
                    items.filter(low).length,
                    "低负载主机",
                    cvm.filter((r) => r.cpu).length + " 台有 CPU 样本",
                  ],
                  [
                    "费用增加",
                    items.filter((r) => has(r, "费用")).length,
                    "费用增加",
                    "查看账单依据",
                  ],
                ]
              : [
                  [
                    "高风险",
                    items.filter((r) => r.level === 3).length,
                    "高风险",
                    "优先处理",
                  ],
                  page === "security"
                    ? [
                        "需复核",
                        items.filter((r) => r.level === 2).length,
                        "需复核",
                        "查看风险原因",
                      ]
                    : [
                        "30 天内到期",
                        items.filter(due).length,
                        "30 天内到期",
                        "独立续费项",
                      ],
                ]),
          ];
    return `<div class="tx-tiles">${cards.map(([group, n, title, hint]) => button(`<span>${title}</span><strong class="${group === "高风险" && n ? "bad" : ""}">${n}</strong><small>${hint}</small>`, "filter", Object.keys(filters).indexOf(group), "tx-tile" + (state.group === group ? " on" : ""))).join("")}</div>`;
  }
  function coverage() {
    const details = accounts
      .map(([i, a]) => {
        const s = a.inventory;
        if (!s) return soft(names[i], "未配置账号或未开启账单查询。");
        const list = work.list(i);
        const counts = Object.entries(s.sources).reduce((m, [k, v]) => {
          const key = k.split(" ")[0];
          m[key] = (m[key] || 0) + v;
          return m;
        }, {});
        if (i >= 2)
          return soft(
            names[i] +
              " · " +
              (a.paused ? "已暂停" : s.at ? time(s.at) : "待采集"),
            "已采集 " +
              data.months.filter((m) => usableBill(a, m)).length +
              " / 7 期，共 " +
              list.length +
              " 条财务记录。" +
              (i === 2
                ? "实例编号也可能是计量分组，ECS 状态另行查询。"
                : "月结算单未出时单独标记，产品分账缺失时保留计费项。") +
              "财务记录不能证明资源仍在使用。",
          );
        const namesOfKeys = Object.keys(s.failures);
        return `<div class="soft"><h3>${names[i]} · ${a.paused ? "已暂停 · " : ""}${s.at ? time(s.at) : "待采集"}</h3>
    <p>${esc(
      Object.entries(counts)
        .map(([k, v]) => k + " " + v)
        .join(" · "),
    )}。其中 ${list.filter((r) => r.cpu).length} 台 CVM 有 CPU 样本。</p>
    ${namesOfKeys.length ? `<p class="bad">${esc(namesOfKeys.map((k) => k + " " + s.failures[k]).join(" · "))}</p>` : ""}
    <p>地域清单（${s.regions.length}） · ${esc(s.regions.join("、"))}</p>
    <p>最近六个完整月与本月，已核对 ${data.months.filter((m) => usableBill(a, m)).length} / 7 期。月度精度和对账差额合计 ${money(sum(Object.values(a.adjustments || {}), (x) => x))}，单列在成本分析中。</p></div>`;
      })
      .join("");
    open(
      "覆盖范围与风险规则",
      details +
        soft(
          "数据来源",
          "账号级账单、消耗和续费不限制地域。CVM、CBS 逐地域查询，轻量服务器、快照、MySQL、负载均衡和公网 IP 按发现的产品与地域查询。没有实例清单的项目保留财务记录，不能据此断言在用或已释放。",
        ) +
        soft(
          "统计口径",
          "同账号、产品、地域和计费 ID 合并。账单或本月消耗非零、或出现在续费清单的记录归入“有费用或续费”。其他记录包含随主机计费的磁盘、汇总付费的快照和零元项目。不同记录可能指向同一个业务。",
        ) +
        soft(
          "只读筛查",
          "7 天内未确认自动续费为高风险，30 天内提示核实。最近完整月或本月累计较前一整月增加至少 100 元且增幅至少 30% 时提示。CPU 近 7 天小时样本覆盖至少 80% 时，P95 ≤ 10% 且最高样本 < 30% 提示低负载，P95 ≥ 85% 提示高负载。",
        ),
    );
  }

  const orderByRisk = (a, b) =>
    b.level - a.level || (a.days ?? 1e6) - (b.days ?? 1e6);
  function regionalCosts() {
    if (page !== "cost") return "";
    const regions = uniq(items.map((a) => a.region));
    const totals = (list, m) =>
      list.some((a) => amount(a, m) != null)
        ? sum(list, (a) => amount(a, m))
        : null;
    const lines = regions.map((name, i) => {
      const list = items.filter((a) => a.region === name);
      return row([
        button(esc(name), "region", i),
        list.filter((a) => a.direct).length,
        ...data.months.map((m) => money(totals(list, m))),
      ]);
    });
    const collected = (m) => accounts.filter(([, a]) => usableBill(a, m));
    lines.push(
      row([
        "精度与对账差额",
        "—",
        ...data.months.map((m) =>
          money(
            collected(m).length
              ? sum(collected(m), ([, a]) => a.adjustments?.[m])
              : null,
          ),
        ),
      ]),
    );
    lines.push(
      row([
        "可用账单合计",
        "—",
        ...data.months.map(
          (m) =>
            "<b>" +
            money(
              collected(m).length
                ? sum(collected(m), ([, a]) => a.history[m].total)
                : null,
            ) +
            "</b>",
        ),
      ]),
    );
    return `<details class="costnotes tx-regions"><summary>按地域对比月账单 · 点击地域筛选下方资源</summary>${table("地域 有费用或续费 " + data.months.join(" "), lines)}<div class="tx-sub"><small>按已选账号汇总，不随下方筛选变化。本月为累计值，缺少账单时仅汇总可用金额。</small></div></details>`;
  }
  function body() {
    const rank = (r) =>
      ({
        账期费用: amount(r, period) ?? -1e15,
        半年费用: half(r) ?? -1e15,
        本月消耗: r.used ?? -1e15,
        到期时间: -(r.days ?? 1e6),
        优化优先: low(r)
          ? 4
          : has(r, "优化") && r.level >= 2
            ? 3
            : has(r, "费用") || has(r, "性能")
              ? 2
              : has(r, "优化")
                ? 1
                : 0,
      })[state.sort] ?? r.level;
    shown = items
      .filter(
        (r) =>
          (state.region === "全部地域" || r.region === state.region) &&
          (state.product === "全部产品" || r.product === state.product) &&
          filters[state.group](r) &&
          searchable(r).includes(state.q.trim().toLowerCase()),
      )
      .sort(
        (a, b) => rank(b) - rank(a) || orderByRisk(a, b) || half(b) - half(a),
      );
    const pages = Math.max(1, Math.ceil(shown.length / 12));
    state.n = Math.max(0, Math.min(state.n, pages - 1));
    const total = shown.some((r) => amount(r, period) != null)
      ? sum(shown, (r) => amount(r, period))
      : null;
    const part = accounts.some(([, a]) => !usableBill(a, period));
    const rows = shown.slice(state.n * 12, state.n * 12 + 12).map((a, i) => {
      const index = i + state.n * 12;
      const id = `<span class="tx-id"><b>${esc(a.name || a.ref)}</b><small>${esc(a.product)} · ${names[a.idx]} / ${esc(a.region)}</small></span>`;
      const finding = best(a);
      const warning = `<div class="tx-why">${tag(a)}${work.stage(a) !== "new" ? work.badge(a) : legacy(a) ? "<small>原浏览器标记</small>" : ""}<small>${esc(finding?.title || "未触发已启用规则")}${a.warnings.length > 1 ? " +" + (a.warnings.length - 1) : ""}</small></div>`;
      const expiry = `${esc(a.expire?.slice(0, 10) || "—")}<small>${esc(a.renewal === "—" ? a.evidence : a.renewal)}</small>`;
      const usage = `${money(a.used)}<small>${a.cpu ? "CPU P95 · " + a.cpu.p95 + "%" : esc(a.evidence === "实例清单" ? actualState(a) : a.evidence)}</small>`;
      const bill = `<b>${money(amount(a, period))}</b><small>半年 ${money(half(a))}</small>`;
      const statusCell = `${esc(actualState(a))}<small>${a.evidence}</small>`;
      const cells =
        page === "life"
          ? [id, expiry, warning, statusCell, bill]
          : page === "opt"
            ? [id, warning, usage, bill, expiry]
            : page === "cost"
              ? [id, bill, warning, usage, expiry]
              : [id, warning, statusCell, expiry, bill];
      return row(
        [...cells, button("查看", "detail", index)],
        "tx-detail",
        index,
      );
    });
    const cols =
      page === "life"
        ? "到期日 风险提示 状态 " + period
        : page === "opt"
          ? "优化依据 本月消耗 " + period + " 到期日"
          : page === "cost"
            ? period + " 风险提示 本月消耗 到期日"
            : "风险依据 状态 到期日 " + period;
    return (
      `<div class="tx-sub"><span>${shown.length} 项 · ${period} ${part ? "可用账单" : "筛选小计"} <b>${money(total)}</b>${page !== "events" && shown.length === items.length && total != null ? " · 另计精度与对账差额 " + money(sum(accounts, ([, a]) => (usableBill(a, period) ? a.adjustments?.[period] : 0))) : ""}</span><small>${byPage[page][2]}</small></div>` +
      table("资源与地域 " + cols + " 明细", rows) +
      `<div class="costpager"><small>每页 12 项 · 金额单位为元</small><div class="tools"><button class="btn" aria-label="上一页资源" data-act="tx-page" data-id="-1" ${state.n ? "" : "disabled"}>${icon("chevron-left")}</button>${state.n + 1} / ${pages}<button class="btn" aria-label="下一页资源" data-act="tx-page" data-id="1" ${state.n + 1 >= pages ? "disabled" : ""}>${icon("chevron-right")}</button></div></div>`
    );
  }
  function detail(a) {
    if (!a) return;
    current = a;
    const source = book.snapshot().data;
    data = source;
    const acct = data.accounts[keys[a.idx]];
    const summary = fields({
      "账号 / 地域": names[a.idx] + " · " + esc(a.region),
      产品: esc(a.product),
      "资源或计费 ID": esc(a.ref),
      ...(a.zones.length ? { 可用区: esc(a.zones.join("、")) } : {}),
      数据来源: esc(a.sources.join(" · ")),
      记录类型: esc(a.kind || "资源"),
      最近采集: acct.inventory?.at ? time(acct.inventory.at) : "—",
      实例状态: esc(actualState(a)),
      计费方式: esc(a.modes.join("、") || "未提供"),
      ...(a.parent ? { 关联主机: esc(a.parent) } : {}),
      "到期 / 保留至": esc(a.expire || "—"),
      续费方式: esc(a.renewal),
      ...(a.cpu
        ? {
            "近 7 天 CPU": `P95 ${a.cpu.p95}% · 最高 ${a.cpu.peak}%<small>${a.cpu.samples} 个小时样本</small>`,
          }
        : {}),
      "本月消耗（分摊）": money(a.used),
      半年账单合计: money(half(a)),
    });
    const billRows = data.months.map((m, i) => {
      const b = amount(a, m),
        prev = amount(a, data.months[i - 1]);
      return row([
        m + (i === 6 ? " 累计" : ""),
        money(b),
        b == null || prev == null || i === 6 ? "—" : money(b - prev),
      ]);
    });
    open(
      "资源详情 · " + names[a.idx],
      `<h3 class="tx-break">${esc(a.name || a.ref)}</h3>` +
        (a.warnings.length
          ? a.warnings
              .map((w) =>
                soft(
                  pill(labels[w.level], hues[w.level]) + " " + esc(w.title),
                  esc(w.action),
                ),
              )
              .join("")
          : soft(
              "未触发规则",
              "当前可用数据未触发已启用的风险规则，仍需定期核对使用情况。",
            )) +
        work.detail(a) +
        (legacy(a) ? button("移除旧浏览器标记", "mark") : "") +
        summary +
        table("账期 费用 较上月", billRows) +
        `<small>账单未出显示 —。当月没有该 ID 的明细按 0 元展示，可能由主机或产品合并计费。分摊消耗不重复计入预算。时间以北京时间为准。</small>` +
        (a.actions.length
          ? soft("账单操作类型", esc(a.actions.join("、")))
          : ""),
    );
  }
  function exportRisks() {
    if (!shown.length) return toast("所选范围没有风险记录");
    const first = [
      "云账号",
      "地域",
      "产品",
      "资源或计费标识",
      "记录来源",
      "付费或续费",
      "风险级别",
      "风险类别",
      "风险依据",
      "核查建议",
      "到期日",
      "续费方式",
      "本机进度",
      "采集时间",
      "快照状态",
    ];
    const rows = shown.map((r) => {
      const acct = data.accounts[keys[r.idx]];
      const source = acct.inventory;
      return [
        names[r.idx],
        r.region,
        r.product,
        r.ref,
        r.evidence,
        r.direct ? "是" : "否",
        labels[r.level],
        r.warnings.map((w) => w.kind).join(" / "),
        r.warnings.map((w) => w.title).join(" / "),
        r.warnings.map((w) => w.action).join(" / "),
        r.expire || "",
        r.renewal,
        work.stageTitle(r),
        source?.at ? time(source.at) : "",
        acct.paused ? "已暂停" : r.stale ? "需复查" : "按可用证据",
      ];
    });
    const csv = [first, ...rows]
      .map((row) => row.map(csvCell).join(","))
      .join("\r\n");
    const href = URL.createObjectURL(
      new Blob(["\ufeff", csv], { type: "text/csv;charset=utf-8" }),
    );
    const link = document.createElement("a");
    link.href = href;
    link.download = "cloudops-risks-" + data.months.at(-1) + ".csv";
    link.click();
    setTimeout(() => URL.revokeObjectURL(href), 3000);
    toast("已导出当前筛选的 " + shown.length + " 条记录，请妥善保管");
  }
  function view(p, idx) {
    const s = book.snapshot();
    data = s.data;
    if (!data)
      return section(
        s.offline
          ? "资源服务暂不可用，请刷新重试。"
          : "正在加载多云资源与计费清单…",
      );
    if (
      page !== (p === "overview" || p === "health" ? "life" : p) ||
      filter !== idx
    ) {
      page = ["overview", "health"].includes(p) ? "life" : p;
      filter = idx;
      state = def();
      expanded = false;
    }
    if (selected?.route === p) {
      state = { ...def(), group: selected.group };
      if (p === "life") state.sort = "到期时间";
      selected = null;
    }
    period = p === "cost" ? s.period : data.months.at(-2);
    accounts = available(idx).map((i) => [i, data.accounts[keys[i]]]);
    items = list(idx);
    if (page === "events") items = items.filter(filters.全部提醒);
    const high = items.filter((r) => r.level === 3).sort(orderByRisk);
    const issue = accounts.some(
      ([i, a]) =>
        !a.enabled ||
        a.paused ||
        !a.inventory?.at ||
        (i < 2 && Date.now() / 1000 - a.inventory.at > 7500) ||
        Object.keys(a.inventory.failures).some((k) => k !== "资源中心") ||
        data.months.some(
          (m) =>
            !(
              i === 3 &&
              m === data.months.at(-1) &&
              a.history[m]?.error === "账单未出或无明细"
            ) && !usableBill(a, m),
        ),
    );
    const disabled = accounts.some(
      ([, a]) => a.inventory?.failures["资源中心"],
    );
    const partial = s.offline
      ? "离线缓存"
      : issue
        ? "查询暂停、缺失或快照过期"
        : disabled
          ? "腾讯云资源中心不可用"
          : "按可用接口汇总";
    const scan = accounts
      .map(([i, a]) => {
        if (i >= 2)
          return (
            names[i] +
            " " +
            (a.assets?.length || 0) +
            " 条" +
            (i === 3 &&
            a.history[data.months.at(-1)]?.error === "账单未出或无明细"
              ? "（待出账）"
              : "")
          );
        const inv = a.inventory;
        const n =
          inv?.regions.filter((reg) =>
            ["CVM", "CBS"].every(
              (k) =>
                inv.sources[k + " " + reg] != null &&
                !inv.failures[k + " " + reg],
            ),
          ).length || 0;
        return (
          names[i] +
          " CVM/CBS " +
          n +
          "/" +
          (inv?.regions.length || "—") +
          " 区"
        );
      })
      .join(" · ");
    const alert = high.length
      ? button(
          `${high.length} 项高风险${high[0].expire ? " · 最早 " + esc(high[0].expire.slice(5, 10)) : ""}`,
          "high",
          "",
          "tx-alarm",
        )
      : "";
    const mini = `<div class="tx-banner card"><div><h2>多云资源与计费项</h2><small>${scan} · ${items.filter((r) => r.direct).length} 项有费用或续费${s.offline || issue ? " · " + partial : ""}</small></div><div class="tools">${alert}${button(expanded ? "收起清单" : "查看清单", "toggle", "", "btn")}</div></div>`;
    const compact = ["cost", "overview", "health"].includes(p);
    if (compact && !expanded) return mini;
    const scope = `<div class="tx-scope"><span>${scan}　${partial}</span><span class="tools">${button("覆盖范围与规则", "coverage")}${button(icon("download") + "导出筛选结果", "export")}</span></div>`;
    return (
      (compact ? mini : "") +
      `<div class="stack tx-block">${summary()}${card((idx < 0 ? "多云" : names[idx]) + " · " + byPage[page][0], scope + regionalCosts() + controls() + '<div id="tx-results">' + body() + "</div>", `<div class="tools">${!compact ? btn(icon("refresh-cw") + (data.queued || data.active.length ? "同步中" : "同步资源"), "cost-sync", "", "btn") : ""}</div>`)}</div>`
    );
  }
  function redraw() {
    const el = document.getElementById("tx-results");
    if (el) el.innerHTML = body();
  }
  function action(op, id) {
    switch (op) {
      case "export":
        return exportRisks();
      case "detail":
        return detail(shown[+id]);
      case "search":
        return detail(searchHits[+id]);
      case "coverage":
        return coverage();
      case "region":
        state = { ...def(), region: uniq(items.map((a) => a.region))[+id] };
        render();
        document
          .querySelector(".tx-filters")
          ?.scrollIntoView({ block: "nearest" });
        return;
      case "mark":
        localStorage.removeItem(markKey(current));
        render();
        return detail(current);
      case "filter":
        state = { ...def(), group: Object.keys(filters)[+id] };
        break;
      case "reset":
        state = def();
        break;
      case "toggle":
        expanded = !expanded;
        state = def();
        break;
      case "high":
        expanded = true;
        state = { ...def(), group: "高风险" };
        break;
      case "page":
        state.n += +id;
        redraw();
        document
          .querySelector(".tx-filters")
          ?.scrollIntoView({ block: "nearest" });
        return;
    }
    render();
  }
  function results(idx, bell, q, add) {
    searchHits = list(idx)
      .filter((r) => (bell ? r.level === 3 : !!q && searchable(r).includes(q)))
      .sort(orderByRisk);
    searchHits
      .slice(0, 50)
      .forEach((r, i) =>
        add(
          r.name || r.ref,
          names[r.idx] +
            " · " +
            r.product +
            " / " +
            r.region +
            " · " +
            (r.warnings[0]?.title || r.evidence),
          `data-act="tx-search" data-id="${i}"`,
          searchable(r),
        ),
      );
  }
  document.addEventListener("input", (e) => {
    if (e.target.id === "tx-query") {
      state.q = e.target.value;
      state.n = 0;
      redraw();
    }
  });
  document.addEventListener("change", (e) => {
    if (e.target.dataset.tx) {
      state[e.target.dataset.tx] = e.target.value;
      state.n = 0;
      render();
    }
  });
  return { view, action, urgent, results, detail, focus };
}
