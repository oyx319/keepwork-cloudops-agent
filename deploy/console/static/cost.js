import { accountKeys as keys, clouds } from "./data.js";
import { current as user, call as fetch, can } from "./session.js";
import { usableBill } from "./risk.js";
const names = Object.fromEntries(keys.map((k, i) => [k, clouds[i].label]));
names.company = "公司总预算";
const color = (k) => clouds[keys.indexOf(k)].color;
const $ = (sel) => document.querySelector(sel);
const money = (n) =>
  n == null
    ? "—"
    : (n / 100).toLocaleString("zh-CN", {
        style: "currency",
        currency: "CNY",
        minimumFractionDigits: 2,
      });
const signed = (n) => (n == null ? "—" : (n > 0 ? "+" : "") + money(n));
const plain = (n) => (n == null ? "" : (n / 100).toFixed(2));
const sum = (list) => list.reduce((a, b) => a + b, 0);
const pct = (a, b) => (b ? ((a / b) * 100).toFixed(1) + "%" : "—");
const change = (a, b) =>
  a == null || b == null
    ? "不可比"
    : !b
      ? a
        ? "新增"
        : "持平"
      : a === b
        ? "持平"
        : (a > b ? "+" : "") + pct(a - b, Math.abs(b));
const cls = (n) => (n > 0 ? "bad" : n < 0 ? "good" : "muted");
const num = (m) => Number(m.slice(5)) + "月";
const styleWidth = (x) => Math.max(0, Math.min(100, x));
const safeCsv = (v) =>
  '"' +
  (/^[=+@\-\t\r]/.test(String(v).trimStart()) && typeof v !== "number"
    ? "'"
    : "") +
  String(v ?? "").replaceAll('"', '""') +
  '"';
export function costPanel({
  icon,
  esc,
  card,
  section,
  open,
  btn,
  drawer,
  render,
  toast,
  api,
  time,
  table,
  row,
  fields,
  soft,
}) {
  let data,
    filter = -1,
    period = "",
    mode = "product",
    sort = "movement",
    query = "",
    product = "",
    pageno = 0,
    offline = false,
    progress = {},
    renderedRows = [],
    requestId = 0;
  const visible = user.accounts;
  const full = visible.length === keys.length;
  const budgetKeys = full ? ["company", ...visible] : visible;
  const scope = () =>
    filter === -1 ? visible : visible.filter((k) => k === keys[filter]);
  const part = (k, m) => data.accounts[k].history[m];
  const has = (k, m) => usableBill(data.accounts[k], m);
  const current = () => data.months.at(-1);
  const closed = () => data.months.slice(0, -1);
  const previous = () => data.months[data.months.indexOf(period) - 1];
  const monthTotal = (m, group = scope()) => {
    const included = group.filter((k) => has(k, m));
    return {
      count: included.length,
      amount: included.length
        ? sum(included.map((k) => part(k, m).total))
        : null,
      complete: included.length === group.length,
    };
  };
  const option = (id, title, items, val) =>
    `<label class="select">${esc(items.find((x) => x[0] === val)?.[1] || title)} ${icon("chevron-down")}<select id="${id}" aria-label="${title}">${items.map(([x, label]) => `<option value="${esc(x)}" ${x === val ? "selected" : ""}>${esc(label)}</option>`).join("")}</select></label>`;
  const smallBtn = (label, act, id = "", c = "link") =>
    btn(label, "cost-" + act, id, c);
  const dot = (k) => `<i class="cdot" style="background:${color(k)}"></i>`;
  const goodPeriod = (m, acc) => !!m && acc.every((k) => has(k, m));
  const monthTitle = (m) => (m === current() ? m + " 本月" : m);
  const fresh = async (force = false) => {
    if (!can("billing")) return false;
    const tick = ++requestId;
    try {
      if (data && !force && !offline) {
        const p = await api("/console/costs/progress");
        if (tick !== requestId) return false;
        if (JSON.stringify(p) === JSON.stringify(progress)) return false;
      }
      const x = await api("/console/costs");
      if (tick !== requestId) return false;
      const changed =
        !data ||
        offline ||
        data.revision !== x.revision ||
        data.as_of !== x.as_of ||
        x.queued !== data.queued ||
        x.active.join() !== data.active.join() ||
        current() !== x.months.at(-1);
      data = x;
      offline = false;
      progress = {
        active: x.active,
        revision: x.revision,
        queued: x.queued,
        as_of: x.as_of,
      };
      if (!x.months.includes(period)) period = x.months.at(-2);
      return changed;
    } catch {
      const changed = !offline;
      offline = true;
      return changed;
    }
  };
  function metric(ic, c, title, value, sub) {
    return `<div class="metric"><div class="tick"><span class="avatar" style="--c:${c}">${icon(ic)}</span>${title}</div><strong>${value}</strong><small>${sub}</small></div>`;
  }
  function stats() {
    const months = closed(),
      monthsOK = months.filter((m) => monthTotal(m).complete);
    const total = monthsOK.length
      ? sum(monthsOK.map((m) => monthTotal(m).amount))
      : null;
    const selected = monthTotal(period),
      prior = monthTotal(previous()),
      live = monthTotal(current());
    const diff =
      selected.complete && prior.complete && period !== current()
        ? selected.amount - prior.amount
        : null;
    const complete = monthsOK.length === 6;
    const count = months.reduce((s, m) => s + monthTotal(m).count, 0);
    return `<div class="stats cstats">
${metric("wallet", "#315ff5", complete ? "近半年总费用" : "完整月份合计", money(total), count + " / " + scope().length * 6 + " 份月账单")}
${metric("calendar-range", "#815bf0", "完整月均费用", money(total == null ? null : Math.round(total / monthsOK.length)), months[0] + " 至 " + months.at(-1))}
${metric("chart-column", "#07a789", period + " 费用", money(selected.amount), diff === null ? (period === current() ? "本月累计 · 未结清" : "上月数据不足") : `上月环比 <b class="${cls(diff)}">${change(selected.amount, prior.amount)}</b>`)}
${metric("coins", "#df8c2d", "本月已出费用", money(live.amount), `覆盖 ${live.count} / ${scope().length} 个账号`)}
</div>`;
  }
  function chart() {
    const months = closed(),
      top = Math.max(
        1,
        ...months.map((m) =>
          sum(scope().map((k) => Math.max(0, part(k, m)?.total || 0))),
        ),
      );
    const bars = months
      .map((m) => {
        const a = monthTotal(m);
        const stack = scope()
          .filter((k) => has(k, m))
          .map((k) => {
            const n = part(k, m).total;
            return `<i style="height:${styleWidth((n * 100) / top)}%;background:${color(k)}"></i>`;
          })
          .join("");
        const hint = scope()
          .map((k) => names[k] + " " + money(part(k, m)?.total))
          .join(" · ");
        return `<button class="mbar ${period === m ? "chosen" : ""}" data-act="cost-month" data-id="${m}" title="${hint}" aria-label="${m} ${money(a.amount)}"><span class="mcap">${a.amount == null ? "—" : (a.amount / 100).toLocaleString("zh-CN", { maximumFractionDigits: 0 })}${a.complete ? "" : "*"}</span><span class="mstack">${stack}</span><span class="mlabel">${num(m)}</span></button>`;
      })
      .join("");
    return card(
      "月度费用趋势",
      `<div class="clegend">${scope()
        .map((k) => `<span>${dot(k)}${names[k]}</span>`)
        .join(
          "",
        )}</div><div class="costplot">${bars}</div><div class="cfoot">点击月份切换对比账期 · 柱顶按元取整</div>`,
      "<small>人民币 · 元</small>",
    );
  }
  let inspectPeriod = false;
  function budgetCard() {
    const bh = data.budgets.plans,
      live = inspectPeriod ? period : current(),
      plan = bh[live] || bh.default;
    const rows = budgetKeys
      .map((k) => {
        const spent = monthTotal(live, k === "company" ? keys : [k]);
        const limit = plan?.limits[k],
          p =
            limit == null || spent.amount == null
              ? null
              : (spent.amount / limit) * 100;
        const color =
          p == null
            ? "#c4cee0"
            : p >= 100
              ? "#e55256"
              : p >= plan.warning
                ? "#ef982e"
                : "#3464f6";
        const label = k === "company" ? "公司合计" : names[k];
        const alert =
          p == null || p < plan.warning
            ? ""
            : p > 100
              ? " · 超出 " + money(spent.amount - limit)
              : p === 100
                ? " · 达到上限"
                : " · 预警";
        return `<div class="budgetrow"><div class="line"><span>${k === "company" ? "" : dot(k)}${label}${!spent.complete ? "（不全）" : ""}</span><small>${money(spent.amount)} / ${limit == null ? "未设置" : money(limit)}</small></div><div class="line"><div class="barline"><div style="width:${styleWidth(p || 0)}%;background:${color}"></div></div><b style="color:${p == null ? "#8996a9" : color}">${p == null ? "—" : p.toFixed(1) + "%" + alert}</b></div></div>`;
      })
      .join("");
    const complete = monthTotal(live, visible).complete;
    return card(
      "预算使用",
      `<div class="budgetlist">${rows}</div><div class="cfoot">${complete ? (full ? "公司与账号独立核算" : "仅统计已授权账号") : "本期数据不全，仅计入可用账单"} · ${plan ? "预警线 " + plan.warning + "%" : "尚未配置月预算"}</div>`,
      period === current()
        ? "<small>本月</small>"
        : `<div class="tabs">${smallBtn("本月", "budget-view", "live", !inspectPeriod ? "active" : "")}${smallBtn(period, "budget-view", "selected", inspectPeriod ? "active" : "")}</div>`,
    );
  }
  function budgetForm(target = current()) {
    const plans = data.budgets.plans,
      def = target === "default",
      plan = plans[target] || plans.default,
      rev = data.budgets.rev;
    const all = budgetKeys;
    const inputs = all
      .map((k, i) => {
        const n = plan?.limits[k];
        const last = monthTotal(
          def ? closed().at(-1) : target,
          k === "company" ? keys : [k],
        );
        return `<label class="field"><div class="line"><b>${names[k]}</b><small>${def ? "上月" : "本期"}已出 ${money(last.amount)}</small></div><input class="input" name="${k}" aria-label="${names[k]}" type="number" min=".01" step=".01" max="100000000000" placeholder="不设限额" value="${plain(n)}"></label>`;
      })
      .join("");
    open(
      "预算设置",
      `<div class="line"><h3>预算适用范围</h3>${option(
        "budget-month",
        "预算适用范围",
        [
          ["default", "每月默认"],
          ...data.months
            .slice()
            .reverse()
            .map((m) => [m, monthTitle(m)]),
        ],
        target,
      )}</div>` +
        `<p class="note">${def ? "每月默认值用于没有单独设置的账期。" : plans[target] ? "本账期使用独立预算。" : "当前沿用每月默认值。保存后将单独设置这个账期。"} ${full ? "公司总额和各账号限额独立计算，单位为元。" : "仅修改以下账号，金额单位为元。统一预警线只读。"}</p>
<form id="limits">${inputs}${full ? `<label class="field">预警线（%）<input class="input" name="warning" type="number" value="${plan?.warning || 80}" min="1" max="100" step="1" required></label>` : `<p>预警线 · ${plan?.warning || 80}%</p>`}
<div id="limit-readout" class="soft"></div><p class="note">留空表示该项不设限额。只在本机显示预警，不会修改云端预算或触发扣款。</p><p id="limit-err" class="bad"></p><button class="btn primary">保存预算</button></form>`,
    );
    const form = $("#limits");
    const limits = () =>
      Object.fromEntries(
        all.map((k) => [
          k,
          form.elements[k].value
            ? Math.round(form.elements[k].valueAsNumber * 100)
            : null,
        ]),
      );
    function readout() {
      const l = limits(),
        allocated = sum(visible.map((k) => l[k] || 0));
      const delta = l.company - allocated;
      $("#limit-readout").innerHTML =
        `<div class="line">账号限额合计 <b>${money(allocated)}</b></div>` +
        (l.company
          ? `<div class="line ${delta < 0 ? "bad" : "muted"}">${delta < 0 ? "超过公司限额" : "公司限额余量"} <b>${money(Math.abs(delta))}</b></div>`
          : "");
    }
    readout();
    form.oninput = readout;
    $("#budget-month").onchange = (e) => budgetForm(e.target.value);
    form.onsubmit = async (e) => {
      e.preventDefault();
      const b = form.querySelector("button");
      b.disabled = true;
      try {
        const res = await post("budget", {
          rev,
          month: target,
          limits: limits(),
          ...(full ? { warning: form.elements.warning.valueAsNumber } : {}),
        });
        if (!res.ok) {
          $("#limit-err").textContent =
            res.status === 409
              ? "预算已被更新，请关闭后刷新重试"
              : "请核对金额和比例";
          return;
        }
        data.budgets = await res.json();
        drawer.close();
        render();
        toast((def ? "默认" : target) + "预算已保存到本机");
      } catch {
        $("#limit-err").textContent = "保存失败，请检查本机服务";
      } finally {
        b.disabled = false;
      }
    };
  }

  function series(kind) {
    const map = new Map();
    const ensure = (id, k, label, p, type, alias) => {
      if (!map.has(id))
        map.set(id, {
          id,
          k,
          label,
          p,
          type,
          alias,
          values: Object.fromEntries(
            data.months.map((m) => [m, has(k, m) ? 0 : null]),
          ),
        });
      const r = map.get(id);
      if (alias) r.alias = alias;
      return r;
    };
    for (const k of scope())
      for (const m of data.months) {
        const bill = part(k, m);
        if (kind === "account") {
          const obj = ensure(k, k, names[k], "", "云账号", "");
          obj.values[m] = has(k, m) ? bill.total : null;
        } else if (has(k, m) && bill?.lines) {
          for (const [p, resource, type, amount, alias, meta] of bill.lines) {
            const r =
              kind === "product"
                ? ensure(JSON.stringify([k, p]), k, p, p, "产品", "")
                : ensure(
                    JSON.stringify([
                      k,
                      p,
                      type,
                      resource,
                      meta?.region,
                      meta?.code,
                    ]),
                    k,
                    resource,
                    p,
                    type,
                    alias,
                  );
            if (kind === "resource") r.region = meta?.region;
            r.values[m] += amount;
          }
        }
      }
    return [...map.values()].map((r) => {
      const now = r.values[period],
        prev = r.values[previous()] ?? null;
      return {
        ...r,
        now,
        prev,
        delta: now == null || prev == null ? null : now - prev,
        six: closed().every((m) => r.values[m] != null)
          ? sum(closed().map((m) => r.values[m]))
          : null,
      };
    });
  }
  function order(rows) {
    const rank = (r) =>
      ({
        movement: Math.abs(r.delta ?? 0),
        high: r.now,
        up: r.delta,
        down: r.delta == null ? null : -r.delta,
        total: r.six,
      })[sort] ?? -Infinity;
    return rows
      .filter(
        (r) =>
          (!product || mode !== "resource" || r.p === product) &&
          [r.label, r.p, names[r.k], r.alias, r.type, r.region]
            .join(" ")
            .toLowerCase()
            .includes(query.toLowerCase().trim()),
      )
      .sort((a, b) => rank(b) - rank(a) || b.now - a.now);
  }
  function mini(r) {
    const top = Math.max(...Object.values(r.values).map(Math.abs), 1);
    return `<div class="histbars mini">${closed()
      .map((m) => {
        const n = r.values[m];
        return `<span title="${m} · ${money(n)}" style="height:${n == null ? 0 : Math.max(3, (Math.abs(n) * 100) / top)}%;background:${n < 0 ? "#18ac8b" : color(r.k)};opacity:${m === period ? 1 : 0.4}"></span>`;
      })
      .join("")}</div>`;
  }
  function tableBody() {
    const rows = (renderedRows = order(series(mode)));
    const total = rows.length,
      pages = Math.max(1, Math.ceil(total / 10));
    pageno = Math.max(0, Math.min(pageno, pages - 1));
    const last = previous();
    const cmp = last && period !== current();
    const first =
      mode === "product"
        ? "产品"
        : mode === "resource"
          ? "资源或计费项"
          : "云账号";
    const cols = [
      first,
      ...(mode === "account" ? [] : ["云账号"]),
      "半年走势",
      monthTitle(period) + "费用",
      ...(cmp ? [last + "费用", "增减额", "环比"] : []),
      "半年合计",
      "明细",
    ];
    const records = rows.slice(pageno * 10, pageno * 10 + 10).map((r, j) => {
      const id = pageno * 10 + j,
        desc =
          mode === "resource"
            ? `<small>${esc(r.p)} · ${esc(r.region || r.type)}${r.alias ? " · " + esc(r.alias) : ""}</small>`
            : "";
      return row(
        [
          `<div class="costname" title="${esc(r.label)}"><strong>${esc(r.label)}</strong>${desc}${mode === "account" ? "" : `<small class="mobile-account">${dot(r.k)}${names[r.k]}</small>`}</div>`,
          ...(mode === "account" ? [] : [`${dot(r.k)}${names[r.k]}`]),
          mini(r),
          "<b>" + money(r.now) + "</b>",
          ...(cmp
            ? [
                money(r.prev),
                `<span class="${cls(r.delta)}">${signed(r.delta)}</span>`,
                `<span class="${cls(r.delta)}">${change(r.now, r.prev)}</span>`,
              ]
            : []),
          money(r.six),
          smallBtn("分析", "detail", id),
        ],
        "cost-detail",
        id,
      );
    });
    return `<div class="tablewrap"><table class="costtable ${mode === "account" ? "peraccount" : "peritem"} ${cmp ? "comparing" : ""}"><thead><tr>${cols.map((c) => "<th>" + c + "</th>").join("")}</tr></thead><tbody>${records.join("")}</tbody></table>${total ? "" : section("没有符合条件的费用记录")}</div>
 <div class="costpager"><small>共 ${total} 项 · 每页 10 项</small><div class="tools"><button class="btn" data-act="cost-step" data-id="-1" ${pageno ? "" : "disabled"} aria-label="上一页">${icon("chevron-left")}</button>${pageno + 1} / ${pages}<button class="btn" data-act="cost-step" data-id="1" ${pageno + 1 === pages ? "disabled" : ""} aria-label="下一页">${icon("chevron-right")}</button></div></div>`;
  }
  function spotlight() {
    if (!previous() || period === current()) return "";
    const comparable = series("product").filter(
      (r) =>
        r.delta != null &&
        r.delta !== 0 &&
        !["分位舍入", "汇总与明细差额"].includes(r.label),
    );
    const cards = [
      ["增幅来源", 1],
      ["降幅来源", -1],
    ]
      .map(([title, n]) => {
        const r = comparable
          .filter((x) => n * x.delta > 0)
          .sort((a, b) => n * (b.delta - a.delta))[0];
        if (!r) return "";
        return `<div><span class="${cls(n)}">${icon(n > 0 ? "trending-up" : "trending-down")}</span><small>${n > 0 ? "增加最多" : "减少最多"}</small><b>${esc(r.label)}</b><small>${names[r.k]}</small><b class="${cls(n)}">${signed(r.delta)}</b></div>`;
      })
      .join("");
    return cards ? `<div class="spotlight">${cards}</div>` : "";
  }
  function dimensions() {
    const tabs = `<div class="tabs">${[
      ["product", "按产品"],
      ["resource", "按资源"],
      ["account", "按账号"],
    ]
      .map(([k, v]) => smallBtn(v, "dim", k, k === mode ? "active" : ""))
      .join("")}</div>`;
    const options = [
      ["high", "当期费用最高"],
      ["total", "半年费用最高"],
    ];
    if (previous() && period !== current())
      options.unshift(
        ["movement", "变动最大"],
        ["up", "增加最多"],
        ["down", "减少最多"],
      );
    if (!options.some((o) => o[0] === sort)) sort = options[0][0];
    const prods = [...new Set(series("product").map((x) => x.p))].sort();
    if (!prods.includes(product)) product = "";
    const filters = `<div class="cfilters">${tabs}
 ${mode === "resource" ? option("c-product", "按产品筛选", [["", "全部产品"], ...prods.map((p) => [p, p])], product) : ""}
 ${option("c-sort", "排序方式", options, sort)}
 <input type="search" id="cost-query" placeholder="搜索产品、账号或资源" aria-label="搜索费用明细" class="input" value="${esc(query)}"></div>`;
    return card(
      "费用变化分析",
      spotlight() + filters + `<div id="cost-rows">${tableBody()}</div>`,
      smallBtn(icon("download") + "导出 CSV", "export", "", "btn"),
    );
  }
  function detail(i) {
    const r = renderedRows[i];
    if (!r) return;
    const cmp = previous() && period !== current() && r.delta != null;
    const fields1 = {
      云账号: names[r.k],
      ...(mode === "resource"
        ? { 所属产品: esc(r.p), 明细类型: esc(r.type) }
        : {}),
      ...(r.alias ? { 资源名称: esc(r.alias) } : {}),
      ...(r.region ? { 地域: esc(r.region) } : {}),
      [period + " 费用"]: money(r.now),
      ...(cmp
        ? { 较上月: signed(r.delta) + "（" + change(r.now, r.prev) + "）" }
        : {}),
      半年合计: money(r.six),
    };
    const top = Math.max(...Object.values(r.values).map(Math.abs), 1);
    const bars = data.months
      .map(
        (m) =>
          `<div class="costline"><small>${m}</small><div class="barline"><div style="width:${(Math.abs(r.values[m]) * 100) / top}%;background:${color(r.k)}"></div></div><b>${money(r.values[m])}</b></div>`,
      )
      .join("");
    const children =
      mode === "resource"
        ? []
        : series(mode === "account" ? "product" : "resource")
            .filter((x) => x.k === r.k && (mode === "account" || r.p === x.p))
            .sort((a, b) =>
              cmp ? Math.abs(b.delta) - Math.abs(a.delta) : b.now - a.now,
            );
    const topRows = children.length
      ? `<h3>${mode === "account" ? "产品" : "资源 / 计费项"} · ${cmp ? "变动最大" : "当期费用最高"}</h3>` +
        children
          .slice(0, 6)
          .map(
            (c) =>
              `<div class="line"><span class="costname">${esc(c.label)}<small>${esc(c.type)} ${esc(c.alias)}</small></span><b class="${cmp ? cls(c.delta) : ""}">${cmp ? signed(c.delta) : money(c.now)}</b></div>`,
          )
          .join("")
      : "";
    open(
      "费用明细",
      `<h3 style="overflow-wrap:anywhere">${esc(r.label)}</h3>` +
        fields(fields1) +
        soft("月度走势", bars) +
        topRows +
        (mode === "product"
          ? smallBtn("查看全部关联明细", "drill", i, "btn primary")
          : "") +
        "<small>未出账显示为 —。本月累计单列，不计入半年合计。</small>",
    );
  }
  function exportRows() {
    const cols = [
      "云账号",
      "维度",
      "产品",
      "资源或计费项",
      "名称",
      "地域",
      ...data.months.map(monthTitle),
      "半年合计",
      "对比月",
      "月度变化额",
    ];
    const rows = renderedRows.map((r) => [
      names[r.k],
      r.type,
      r.p,
      mode === "resource" ? r.label : "",
      r.alias,
      r.region,
      ...data.months.map((m) => plain(r.values[m])),
      plain(r.six),
      period,
      period === current() ? "" : plain(r.delta),
    ]);
    const csv = [cols, ...rows]
      .map((row) =>
        row
          .map((v, i) =>
            safeCsv(i >= 6 && /^-?\d+\.\d{2}$/.test(v) ? Number(v) : v),
          )
          .join(","),
      )
      .join("\r\n");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(
      new Blob(["\uFEFF" + csv], { type: "text/csv;charset=utf-8" }),
    );
    a.download = "CloudOps-" + period + "-" + mode + ".csv";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1500);
  }
  function notes() {
    const body = scope().map((k) =>
      row([
        names[k],
        ...data.months.map((m) => {
          const r = part(k, m);
          return r?.total != null
            ? `${money(r.total)}<small>${r.error || r.stale || data.accounts[k].paused ? "历史快照" : r.gap ? "差额 " + signed(r.gap) : "已核对"}</small>`
            : `<small>${esc(r?.error || "暂无数据")}</small>`;
        }),
      ]),
    );
    body.push(
      row([
        "合计",
        ...data.months.map((m) => {
          const { amount, count } = monthTotal(m);
          return `<b>${money(amount)}</b><small>${count} / ${scope().length} 个账号</small>`;
        }),
      ]),
    );
    const basis = [
      scope().some((k) => k.startsWith("xiong")) && "腾讯云采用折后总额。",
      scope().includes("volc") && "火山引擎采用应付金额。",
      scope().includes("qiniu") &&
        "七牛云采用月结算单金额，没有分账明细时展示计费项。",
    ]
      .filter(Boolean)
      .join("");
    return `<details class="card costnotes"><summary>月账单核对与统计口径</summary>${table("云账号 " + data.months.join(" "), body)}${section("<p>" + basis + "账期按北京时间划分。本月数据可能延迟，未出账不计为零。实例或资源费用按计费 ID 汇总。汇总与明细的舍入或其他差异以独立行列出，避免重复统计。</p>")}</details>`;
  }
  function view(idx, regional = "") {
    if (filter !== idx) {
      filter = idx;
      query = "";
      product = "";
      pageno = 0;
    }
    if (!data)
      return section(
        offline ? "账单服务暂不可用，请刷新重试。" : "正在读取真实账单…",
      );
    const archived = scope().some(
      (k) =>
        data.accounts[k].paused ||
        !data.accounts[k].enabled ||
        closed().some((m) => !has(k, m) || part(k, m)?.error) ||
        (part(k, current())?.total != null && !has(k, current())) ||
        (part(k, current())?.error &&
          part(k, current()).error !== "账单未出或无明细"),
    );
    const times = scope().flatMap((k) =>
      Object.values(data.accounts[k].history).map((x) => x.at || 0),
    );
    const syncing = data.queued || data.active.length;
    return `<div id="cost-live" class="stack">
 <div class="line ctools"><div class="tick">${option(
   "c-period",
   "分析账期",
   data.months
     .slice()
     .reverse()
     .map((m) => [m, monthTitle(m)]),
   period,
 )}<small>${syncing ? "正在汇总云账单…" : times.some(Boolean) ? "最近采集 " + time(Math.max(...times)) : "暂无可用账单"}</small></div><div class="tools">${smallBtn(icon("refresh-cw") + (syncing ? "同步中" : "同步账单"), "sync", "", "btn")}${smallBtn(icon("settings-2") + "管理预算", "budget", "", "btn primary")}</div></div>
 ${offline || archived ? `<div class="costwarn">${offline ? "无法连接采集服务，正在显示最近缓存。" : "部分查询已暂停、未启用或缺少数据。请查看月账单核对表。"}</div>` : ""}
 ${stats()}<div class="cgrid">${chart()}${budgetCard()}</div>${regional}${dimensions()}${notes()}</div>`;
  }
  async function post(op, payload) {
    return fetch("/console/costs/" + op, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CloudOps": "local" },
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(8000),
    });
  }
  function chooseMonth(m) {
    period = m;
    pageno = 0;
    sort = previous() && period !== current() ? "movement" : "high";
    render();
  }
  async function action(op, id) {
    switch (op) {
      case "month":
        return chooseMonth(id);
      case "dim":
        mode = id;
        product = "";
        query = "";
        pageno = 0;
        break;
      case "budget-view":
        inspectPeriod = id === "selected";
        break;
      case "budget":
        return budgetForm(
          inspectPeriod
            ? period
            : data.budgets.plans[current()]
              ? current()
              : "default",
        );
      case "detail":
        return detail(+id);
      case "drill": {
        const r = renderedRows[+id];
        drawer.close();
        mode = "resource";
        product = r.p;
        query = names[r.k];
        pageno = 0;
        break;
      }
      case "step":
        pageno += Number(id);
        $("#cost-rows").innerHTML = tableBody();
        return;
      case "export":
        return exportRows();
      case "sync": {
        if (data.queued || data.active.length) return toast("正在同步，请稍候");
        const result = await post("sync", {});
        if (!result.ok)
          return toast(
            result.status === 409 ? "请稍后再同步" : "请求失败，请检查采集服务",
          );
        await fresh(true);
        toast("已开始同步账单");
        break;
      }
    }
    render();
  }
  document.addEventListener("change", (e) => {
    const id = e.target.id;
    if (id === "c-period") return chooseMonth(e.target.value);
    if (id === "c-sort") sort = e.target.value;
    else if (id === "c-product") product = e.target.value;
    else return;
    pageno = 0;
    render();
  });
  document.addEventListener("input", (e) => {
    if (e.target.id !== "cost-query") return;
    query = e.target.value;
    pageno = 0;
    $("#cost-rows").innerHTML = tableBody();
  });
  return { view, fresh, action, snapshot: () => ({ data, offline, period }) };
}
