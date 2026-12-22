import { clouds } from "./data.js";

export function cloudPanel(ui) {
  const {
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
  } = ui;
  const money = (v) =>
    v == null
      ? "—"
      : (v / 100).toLocaleString("zh-CN", {
          style: "currency",
          currency: "CNY",
          minimumFractionDigits: 2,
        });
  const titles = {
    balance: "可用余额",
    bill: "本月账单",
    instances: "云服务器",
  };
  const txRights = [
    "DescribeAccountBalance",
    "DescribeBillSummaryByPayMode / DescribeBillResourceSummary / DescribeCostSummaryByResource / DescribeRenewInstances",
    "DescribeRegions / DescribeInstances / DescribeDisks / DescribeAddresses / DescribeSnapshots / DescribeLoadBalancers / DescribeDBInstances / SearchResources / GetMonitorData",
  ];
  const rights = [
    txRights,
    txRights,
    [
      "QueryBalanceAcct",
      "ListBillOverviewByProd / ListBillDetail",
      "DescribeInstances",
    ],
    ["GET 余额概览", "GET 月结算单详情 / 分账详情"],
  ];
  const basis = [
    "腾讯云折后费用",
    "腾讯云折后费用",
    "模型服务应付金额",
    "月结算单总费用",
  ];
  let data,
    offline = false,
    choice = "",
    seq = 0;
  async function load() {
    const id = ++seq;
    try {
      const value = await api("/console/accounts");
      if (id !== seq) return false;
      const changed = offline || JSON.stringify(data) !== JSON.stringify(value);
      data = value;
      offline = false;
      return changed;
    } catch {
      if (id !== seq) return false;
      const changed = !offline;
      offline = true;
      return changed;
    }
  }
  function status(a) {
    if (a.issue) return pill("配置无效", "red");
    if (a.source === "none") return pill("待授权", "gray");
    if (a.paused) return pill("已暂停", "gray");
    if (a.busy) return pill("同步中", "blue");
    const good = a.scopes.filter(
      (s) => a.results[s]?.at && !a.results[s]?.error,
    );
    if (good.length === a.scopes.length) return pill("已连接", "green");
    if (!Object.keys(a.results).length) return pill("待同步", "blue");
    return good.length ? pill("部分可用", "orange") : pill("需检查", "orange");
  }
  function value(a, k) {
    const r = a.results[k];
    if (!a.scopes.includes(k)) return "<small>未启用</small>";
    if (!r?.at)
      return r?.error ? '<small class="bad">' + esc(r.error) + "</small>" : "—";
    if (r.pending && !r.error)
      return `本月尚未出账<small>${r.period} 结算 ${money(r.value)}</small>`;
    return (
      (k === "instances"
        ? r.value.running + " / " + r.value.total + " 台"
        : money(r.value)) +
      `<small>${r.error || a.paused ? "上次成功 · " : ""}${k === "bill" ? esc(r.period) + " · " : ""}${time(r.at)}</small>`
    );
  }
  const months = (a) =>
    Object.keys(data.archive[a.id] || {})
      .sort()
      .reverse();
  const mark = (i) =>
    `<span class="avatar" style="--c:${clouds[i].color}">${icon(["cloud", "cloud", "zap", "boxes"][i])}</span>`;
  function accountTile(a, i) {
    const m = months(a)[0],
      hist = data.archive[a.id]?.[m];
    const live = a.results.bill?.at;
    return `<article class="card accTile" style="--vendor:${clouds[i].color}"><div class="line"><h3 class="tick">${mark(i)}${clouds[i].label}</h3>${status(a)}</div>
<div class="accMoney"><small>${live ? (a.results.bill.error || a.paused ? "上次成功 · " : a.results.bill.pending ? "上期结算 · " : "本月账单 · ") + esc(a.results.bill.period) : hist ? "历史账单 · " + esc(m) : "暂无账单"}</small><strong>${money(live ? a.results.bill.value : hist?.amount)}</strong>
<small>${live ? (a.results.bill.pending ? "本月尚未出账" : time(a.results.bill.at)) : hist ? basis[i] : "等待只读授权"}</small></div>
<div class="line"><small>${a.source === "file" ? "只读查询" : months(a).length + " 期历史"} · ${a.region === "global" ? "全局" : esc(a.region)}</small>${btn((a.source === "none" ? "配置" : "管理") + icon("chevron-right"), "cloud-config", i, "link")}</div></article>`;
  }
  function distribution(list) {
    const items = list.flatMap(([a, i]) => {
      const v = a.results.bill;
      return v?.at && !a.paused && !v.error && v.period === data.period
        ? [[i, v.value]]
        : [];
    });
    const total = items.reduce((n, [, x]) => n + x, 0);
    const max = Math.max(1, ...items.map(([, x]) => x));
    const fees = section(
      `<h2>${money(total)} <small>已获取 ${items.length} / ${list.length} 个账号 · 不含上期结算和过期数据</small></h2>` +
        items
          .map(
            ([i, x]) =>
              `<div><div class="line"><span>${clouds[i].label}</span><b>${money(x)}</b></div><div class="barline"><div style="background:${clouds[i].color};width:${Math.max(0, (x / max) * 100)}%"></div></div></div>`,
          )
          .join(""),
    );
    const nodes = list.filter(
      ([a]) =>
        !a.paused && a.results.instances?.at && !a.results.instances.error,
    );
    const sum = (f) =>
      nodes.reduce((n, [a]) => n + f(a.results.instances.value), 0);
    const instances = section(
      `<h2>${nodes.length ? sum((v) => v.running) + " / " + sum((v) => v.total) + " 台" : "暂无实例数据"}<small>运行中 / 已采集 · 仅限所选地域</small></h2>` +
        nodes
          .map(([a, i]) => {
            const v = a.results.instances.value;
            return `<div><div class="line"><span>${clouds[i].label} <small style="display:inline">${esc(a.region)}</small></span><b>${v.running} / ${v.total}</b></div><div class="barline"><div style="background:#11b28c;width:${(100 * v.running) / Math.max(1, v.total)}%"></div></div></div>`;
          })
          .join(""),
    );
    return `<div class="realCharts">${card("本月费用汇总", fees, `<small>${data.period} · 人民币</small>`)}${card("云服务器运行状态", instances, '<button data-go="health" class="link">查看服务</button>')}</div>`;
  }
  function archive(list) {
    const options = [...new Set(list.flatMap(([a]) => months(a)))]
      .sort()
      .reverse();
    const period = options.includes(choice) ? choice : "";
    const picker = `<label class="select">${icon("calendar-days")}${period || "各账号最近一期"}${icon("chevron-down")}<select id="bill-month" aria-label="历史账期"><option value="">各账号最近一期</option>${options.map((m) => `<option ${m === period ? "selected" : ""}>${esc(m)}</option>`).join("")}</select></label>`;
    return card(
      "历史费用 · 本机导入",
      data.archiveError
        ? section("未读取到本机汇总文件")
        : table(
            "云账号 账期 费用口径 月度走势 金额（元） 明细",
            list.map(([a, i]) => {
              const mm = months(a),
                m = period || mm[0],
                h = data.archive[a.id] || {},
                v = h[m],
                max = Math.max(1, ...mm.map((x) => h[x].amount));
              const bars = `<div class="histbars">${mm
                .slice()
                .reverse()
                .map(
                  (x) =>
                    `<button data-act="cloud-bill" data-id="${i}:${esc(x)}" title="${esc(x)} · ${money(h[x].amount)}" aria-label="${clouds[i].label} ${esc(x)}" style="--height:${Math.max(8, (h[x].amount / max) * 100)}%;--color:${clouds[i].color};opacity:${x === m ? 1 : 0.36}"></button>`,
                )
                .join("")}</div>`;
              return row([
                clouds[i].label,
                esc(m || "—"),
                basis[i],
                bars,
                v ? "<b>" + money(v.amount) + "</b>" : "无此期数据",
                v
                  ? btn("费用明细", "cloud-bill", i + ":" + esc(m), "link")
                  : "—",
              ]);
            }),
          ) +
            `<div class="section"><small>历史快照截至 2026 年 10 月 31 日，当月数据可能未结清。火山引擎仅含模型服务，七牛云 10 月未出账。点击柱形可查看各月明细。</small></div>`,
      picker,
    );
  }
  function view(page, filter) {
    if (offline) return section("账号服务连接失败，请刷新重试。");
    if (!data) return section("正在读取本机账号与账单…");
    const list = data.accounts
      .map((a, i) => [a, i])
      .filter(([a, i]) => filter < 0 || i === filter);
    const ready = list.filter(([a]) => a.source !== "none" && !a.paused);
    const controls = ready.length
      ? btn(icon("refresh-cw") + "同步已启用账号", "cloud-all", filter)
      : btn(icon("book-open") + "接入说明", "cloud-help");
    const cards = `<div class="accGrid">${list.map((args) => accountTile(...args)).join("")}</div>`;
    const live = card(
      "云端只读采集",
      table(
        "云账号 可用余额 账单 运行中/总数 操作",
        list.map(([a, i]) =>
          row(
            [
              `<b>${clouds[i].label}</b><small>${a.scopes.map((k) => titles[k]).join(" / ")}</small>`,
              value(a, "balance"),
              value(a, "bill"),
              i === 3 ? "—" : value(a, "instances"),
              btn(
                a.source === "none" ? "配置只读凭据" : "连接详情",
                "cloud-config",
                i,
                "link",
              ),
            ],
            "cloud-config",
            i,
          ),
        ),
      ) +
        `<div class="section"><small>${ready.length ? "已启用 " + ready.length + " 个账号，每小时同步一次。连接成功仅代表所选查询可用。" : "尚无启用的只读身份。可先查看下方的历史账单。"} “—” 表示尚无数据或不适用。</small></div>`,
      controls,
    );
    return page === "cost"
      ? live + archive(list)
      : cards +
          (page === "overview" ? distribution(list) : "") +
          live +
          archive(list);
  }
  function detail(id) {
    const [i, m] = id.split(":"),
      a = data.accounts[i],
      record = data.archive[a.id][m];
    open(
      clouds[i].label + " · " + esc(m),
      fields({
        账单来源: "本机历史快照",
        统计范围: basis[i],
        账单金额: money(record.amount),
      }) +
        `<div class="stack">${Object.entries(record.parts)
          .map(
            ([p, v]) =>
              `<div><div class="line"><span>${esc(p)}</span><strong>${money(v)}</strong></div><div class="barline"><div style="width:${Math.min(100, Math.max(0, (v / Math.max(1, record.amount)) * 100))}%;background:${clouds[i].color}"></div></div></div>`,
          )
          .join(
            "",
          )}</div><small>按产品汇总，金额四舍五入可能产生分差。</small>`,
    );
  }
  async function send(i, op, payload) {
    const a = data.accounts[i];
    const res = await fetch("/console/accounts/" + a.id + "/" + op, {
      method: "POST",
      headers: { "X-CloudOps": "local", "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
      signal: AbortSignal.timeout(8000),
    });
    if (!res.ok) throw Error("配置或操作无效，请核对凭据、地域与读取权限。");
  }

  function help() {
    open(
      "接入说明",
      soft(
        "凭据隔离",
        "云密钥仅保存在本机采集容器的独立数据卷中。更换凭据后在主机重新导入，再点击「重载凭据」。",
      ) +
        soft(
          "操作权限",
          "后台仅开放列出的查询，不能更改云资源或付款。现有凭据在云端的实际授权范围未核验。建议为每个账号单独签发最小权限的只读密钥。",
        ) +
        soft(
          "费用口径",
          "腾讯云为折后金额，火山引擎为应付金额，七牛云为结算单费用。各厂商的出账时间可能不同，未出账时单独显示上期结算金额。",
        ),
    );
  }
  function config(i) {
    const a = data.accounts[i],
      isFile = a.source === "file";
    const info = Object.entries(a.results)
      .map(
        ([k, r]) =>
          `<div class="soft"><div class="line"><b>${titles[k]}</b>${r.error ? pill("需检查", "orange") : pill("查询成功", "green")}</div><p>${value(a, k)}</p>${r.error && r.at ? '<small class="bad">' + esc(r.error) + "</small>" : ""}${r.pending ? "<small>获取于 " + time(r.at) + "</small>" : ""}${k === "instances" && r.at ? "<small>已知到期日 " + r.value.expires.length + " 台" + (r.value.expires.length ? " · 最早 " + esc(r.value.expires[0]) : "") + "</small>" : ""}</div>`,
      )
      .join("");
    open(
      clouds[i].label + " · 采集配置",
      fields({
        采集状态: status(a),
        身份来源: isFile ? "本机独立采集卷" : "未配置",
        下次采集: a.next ? time(a.next) : "—",
      }) +
        `<div class="tools">${isFile && !a.paused ? btn("立即同步", "cloud-sync", i, "btn primary") : ""}${isFile ? btn(a.paused ? "恢复采集" : "暂停采集", a.paused ? "cloud-resume" : "cloud-pause", i) : ""}${btn("重载凭据", "cloud-reload", i)}${btn("说明", "cloud-help", "", "link")}</div>
${a.issue ? '<p class="bad">' + esc(a.issue) + "</p>" : ""}
${
  isFile
    ? `<form id="acc-form">${i !== 3 ? `<label class="field">${i < 2 ? "概览探测地域" : "实例查询地域"}<select class="input" name="region">${a.regions.map((r) => `<option ${r === a.region ? "selected" : ""}>${esc(r)}</option>`).join("")}</select></label>` : ""}
${i < 2 ? "<p class='note'>账单、消耗和续费均按账号全地域读取。同时勾选账单和实例后，会逐地域查询云服务器和磁盘，补充其他产品清单与 CPU 监控。上方地域只影响概览的单区探测。</p>" : ""}
<h3>允许的查询</h3>${Object.keys(titles)
        .slice(0, rights[i].length)
        .map(
          (k, n) =>
            `<label class="scope"><input type="checkbox" name="scope" value="${k}" ${a.scopes.includes(k) ? "checked" : ""}>${i < 2 && n === 2 ? "资源清单与监控" : i < 2 && n === 1 ? "账单、消耗与续费" : titles[k]}<small>${rights[i][n]}</small></label>`,
        )
        .join("")}
<p class="note">仅影响本机采集范围，无法缩减密钥在云端的授权。每小时自动更新。</p><button class="btn primary">保存并启动采集</button><p id="acc-error" class="bad"></p></form>`
    : "请在本机导入凭据后重载。"
}${info}`,
    );
    const form = document.querySelector("#acc-form");
    if (form)
      form.onsubmit = async (e) => {
        e.preventDefault();
        const f = new FormData(form),
          scopes = f.getAll("scope");
        if (!scopes.length) {
          document.querySelector("#acc-error").textContent =
            "请至少选择一项查询，或选择暂停采集。";
          return;
        }
        form.querySelector("button").disabled = true;
        try {
          await send(i, "save", {
            scopes,
            region: f.get("region") || "global",
          });
          await finish("采集范围已更新");
        } catch {
          form.querySelector("button").disabled = false;
          form.querySelector("#acc-error").textContent =
            "保存失败，请检查采集服务。";
        }
      };
  }
  async function finish(msg) {
    drawer.close();
    await load();
    render();
    toast(msg);
  }
  async function action(op, id) {
    if (op === "config") return config(+id);
    if (op === "bill") return detail(id);
    if (op === "help") return help();
    if (op === "all") {
      await Promise.all(
        data.accounts.map((a, i) =>
          a.source === "file" && !a.paused && (+id === -1 || +id === i)
            ? send(i, "sync")
            : null,
        ),
      );
    } else await send(+id, op);
    await finish(
      op === "pause"
        ? "已暂停后续采集"
        : op === "reload"
          ? "已重新读取本机配置"
          : "已请求同步，请查看采集时间与结果",
    );
  }
  function resources(filter, life) {
    if (offline || !data)
      return section(offline ? "采集服务暂不可用" : "正在读取…");
    const list = data.accounts
      .map((a, i) => [a, i])
      .filter(([a, i]) => i !== 3 && (filter < 0 || filter === i));
    const rows = list.map(([a, i]) => {
      const r = a.results.instances,
        v = r?.value;
      return row([
        clouds[i].label,
        esc(a.region),
        v ? v.total : "—",
        v ? v.running : "—",
        v ? v.expires.length : "—",
        v?.expires[0] ? esc(v.expires[0]) : "—",
        r?.error || a.paused
          ? pill("需复核", "orange")
          : r?.at
            ? time(r.at)
            : "无数据",
        btn("配置", "cloud-config", i, "link"),
      ]);
    });
    const deadlines = list
      .flatMap(([a, i]) =>
        (a.results.instances?.value?.expires || []).map((d) => [
          d,
          i,
          a.region,
        ]),
      )
      .sort((a, b) => a[0].localeCompare(b[0]));
    const dates = {};
    for (const [d, i, r] of deadlines) {
      const key = d + "-" + i;
      dates[key] ??= { d, i, r, n: 0 };
      dates[key].n++;
    }
    return (
      card(
        "云服务器 · 已选地域",
        table(
          "云账号 地域 实例数 运行中 已知到期日 最早到期 采集时间 操作",
          rows,
        ) +
          section(
            "<small>仅查询腾讯云 CVM 和火山引擎 ECS 所选地域。运行状态不能代表应用可用性。七牛云本次仅接入财务查询。</small>",
          ),
      ) +
      (life
        ? card(
            "到期日分布",
            table(
              "云账号 地域 到期日期 实例数",
              Object.values(dates).map(({ d, i, r, n }) =>
                row([clouds[i].label, esc(r), esc(d), n]),
              ),
            ),
          )
        : "")
    );
  }
  document.addEventListener("change", (e) => {
    if (e.target.id === "bill-month") {
      choice = e.target.value;
      render();
    }
  });
  return { load, view, action, resources, snapshot: () => ({ data, offline }) };
}
