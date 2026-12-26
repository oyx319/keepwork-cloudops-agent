import { accountKeys, clouds } from "./data.js";
import { call as fetch } from "./session.js";
import { usableBill } from "./risk.js";

export function cloudPanel(ui, book) {
  const {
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
      // Provider-specific forms use canonical indices, even for a single authorized account.
      const indexed = [];
      for (const a of value.accounts) indexed[accountKeys.indexOf(a.id)] = a;
      value.accounts = indexed;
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
    if (!can("billing"))
      return a.healthy
        ? pill("已连接", "green")
        : pill(a.checked ? "待检查" : "待同步", "orange");
    const good = a.scopes.filter(
      (s) => a.results[s]?.at && !a.results[s]?.error,
    );
    if (good.some((k) => Date.now() / 1000 - a.results[k].at > 7500))
      return pill("快照过期", "orange");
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
    const { data: b, offline: off } = book.snapshot();
    const ledger = b?.accounts[a.id],
      m = b?.months.at(-1),
      r = ledger?.history[m];
    const warning = off || a.paused || r?.error || r?.stale;
    const collected = ledger?.assets || [];
    const total = collected.filter((x) => x.direct).length;
    const latest =
      m && r?.total != null
        ? m + " · " + (warning ? "上次快照" : "本月累计")
        : !ledger?.enabled
          ? "未启用账单"
          : a.results.bill?.pending
            ? "本月待出账"
            : "本月数据待核对";
    const coverage =
      a.source !== "file"
        ? "未配置只读凭据"
        : i < 2
          ? ledger?.inventory?.regions?.length
            ? ledger.inventory.regions.length +
              " 区 · " +
              total +
              " 项有费用或续费"
            : "地域清单待核查"
          : collected.length + " 条计费记录";
    return `<article class="card accTile" style="--vendor:${clouds[i].color}"><div class="line"><h3 class="tick">${mark(i)}${clouds[i].label}</h3>${status(a)}</div>
<div class="accMoney"><small>${esc(latest)}</small><strong>${money(r?.total)}</strong>
<small>${r?.total != null ? (r.at ? time(r.at) : "本机账本") : a.results.bill?.pending ? "最近结算 " + esc(a.results.bill.period) + " · " + money(a.results.bill.value) : a.issue ? esc(a.issue) : a.source === "none" ? "等待只读授权" : "请检查采集状态"}</small></div>
<div class="line"><small>${coverage}</small>${btn((a.source === "none" ? "配置凭据" : "管理") + icon("chevron-right"), "cloud-config", i, "link")}</div></article>`;
  }
  function matrix(list) {
    const { data: b, offline: off } = book.snapshot();
    if (!b) return section(off ? "本机账本暂不可用" : "正在读取近六个月账单…");
    const periods = b.months.slice(0, -1);
    let valid = 0;
    const rows = list.map(([a, i]) => {
      const h = b.accounts[a.id]?.history || {};
      let total = 0;
      const entries = periods.map((m) =>
        !usableBill(b.accounts[a.id], m) || a.paused ? null : h[m].total,
      );
      const peak = Math.max(1, ...entries.map((x) => Math.abs(x || 0)));
      const count = entries.filter((v) => v != null).length;
      valid += count;
      const cells = entries.map((v, n) => {
        if (v == null)
          return `<small>${a.paused ? "已暂停" : h[periods[n]]?.stale ? "过期" : h[periods[n]]?.error ? "待核对" : "—"}</small>`;
        total += v;
        return `<button class="ledger-cell" data-scope="${i}" data-go="cost" data-month="${periods[n]}" aria-label="${clouds[i].label} ${periods[n]} 成本明细">${money(v)}<span><i style="width:${(Math.abs(v) * 100) / peak}%;background:${clouds[i].color}"></i></span></button>`;
      });
      return row([
        `<b>${clouds[i].label}</b><small>${count}/6 期</small>`,
        ...cells,
        `<b>${money(count ? total : null)}${count && count !== periods.length ? "*" : ""}</b>`,
      ]);
    });
    return card(
      "近六个完整月账单",
      `<div class="account-ledger">${table("账号 " + periods.join(" ") + " 可用合计", rows)}</div>` +
        section(
          "<small>点击金额查看该账号当月成本。条形长度按同一账号的最高金额归一。* 表示只汇总可用月份，缺失和暂停均不计入。</small>",
        ),
      pill(
        off
          ? "离线快照"
          : valid + " / " + list.length * periods.length + " 期可用",
        off || valid !== list.length * periods.length ? "orange" : "green",
      ),
    );
  }
  function archive(list) {
    const options = [...new Set(list.flatMap(([a]) => months(a)))]
      .sort()
      .reverse();
    const period = options.includes(choice) ? choice : "";
    const picker = `<label class="select">${icon("calendar-days")}${period || "各账号最近一期"}${icon("chevron-down")}<select id="bill-month" aria-label="历史账期"><option value="">各账号最近一期</option>${options.map((m) => `<option ${m === period ? "selected" : ""}>${esc(m)}</option>`).join("")}</select></label>`;
    return card(
      "历史导入 · 单独对照",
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
            `<div class="section"><small>仅显示以往导入的本地快照，口径和账期可能与当前账本不同。此处金额不参与成本与预算汇总。</small></div>`,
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
                a.source === "none" ? "配置凭据" : "连接详情",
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
        `<div class="section"><small>${ready.length ? "已启用 " + ready.length + " 个账号，每小时同步一次。连接成功仅代表所选查询可用。" : can("credentials") ? "请选择「添加云服务」并填写专用只读凭据。" : "尚未启用账号，请联系管理员配置云服务。"} “—” 表示尚无数据或不适用。</small></div>`,
      controls,
    );
    const historical = list.some(([a]) => months(a).length)
      ? '<details class="card account-history"><summary>查看以往导入的历史快照</summary>' +
        archive(list) +
        "</details>"
      : "";
    return cards + live + matrix(list) + historical;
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
      signal: AbortSignal.timeout(op === "connect" ? 48000 : 8000),
      redirect: "error",
    });
    if (!res.ok) {
      const errors = {
        400: "请核对凭据格式、地域与读取范围。",
        408: "验证超时，未保存。请检查网络后重试。",
        409: "配置已变动，请刷新后重新打开。",
        412: "该访问标识已用于其他账号，请使用独立凭据。",
        422: "只读查询未通过，未保存。请核对凭据、权限、地域与出账状态。",
        423: "该账号正在验证凭据，请稍后重试。",
        507: "采集卷写入失败，请检查存储空间与文件权限。",
      };
      throw Error(errors[res.status] || "采集服务暂不可用，请刷新后核对状态。");
    }
  }

  function help() {
    open(
      "接入说明",
      soft(
        "凭据隔离",
        "点击「添加云服务」选择账号。凭据使用 AES-256-GCM 加密，主密钥与采集数据分卷存放。备份和迁移时请分别保管两者。",
      ) +
        soft(
          "操作权限",
          "后台仅开放列出的查询，不能更改云资源或付款。现有凭据在云端的实际授权范围未核验。建议为每个账号单独签发最小权限的只读密钥。",
        ) +
        (can("billing")
          ? soft(
              "费用口径",
              "腾讯云为折后金额，火山引擎为应付金额，七牛云为结算单费用。各厂商的出账时间可能不同，未出账时单独显示上期结算金额。",
            )
          : ""),
    );
  }
  function pickService() {
    open(
      "添加云服务",
      `<p class="note">选择要接入的云账号。每个账号使用一组独立的只读凭据。</p>
      ${data.accounts
        .map(
          (a, i) => `<div class="soft"><div class="line">
      <h3 class="tick">${mark(i)}${clouds[i].label}</h3>${status(a)}</div>
      <div class="line"><small>${i < 2 ? "腾讯云 CAM" : i === 2 ? "火山引擎 IAM" : "七牛云"} · ${i === 3 ? "余额与账单" : "余额、账单与实例"}</small>
      ${btn(a.source === "none" ? "配置凭据" : "更换凭据", "cloud-credentials", i, "link")}</div></div>`,
        )
        .join("")}
      <div class="section">${btn("接入说明", "cloud-help", "", "link")}</div>`,
    );
  }

  function scopeFields(a, i) {
    return `${i !== 3 ? `<label class="field">${i < 2 ? "概览探测地域" : "实例查询地域"}<select class="input" name="region">${a.regions.map((r) => `<option ${r === a.region ? "selected" : ""}>${esc(r)}</option>`).join("")}</select></label>` : ""}
${i < 2 ? "<p class='note'>账单、消耗和续费均按账号全地域读取。同时勾选账单和实例后，会逐地域查询云服务器和磁盘，补充其他产品清单与 CPU 监控。上方地域只影响概览的单区探测。</p>" : ""}
<h3>允许的查询</h3>${Object.keys(titles)
      .slice(0, rights[i].length)
      .map(
        (k, n) =>
          `<label class="scope"><input type="checkbox" name="scope" value="${k}" ${a.scopes.includes(k) ? "checked" : ""}>${i < 2 && n === 2 ? "资源清单与监控" : i < 2 && n === 1 ? "账单、消耗与续费" : titles[k]}<small>${rights[i][n]}</small></label>`,
      )
      .join("")}
<p class="note">仅影响本机采集范围，无法缩减密钥在云端的授权。每小时自动更新。</p>`;
  }

  function bindForm(a, i, op, success) {
    const form = drawer.querySelector("#acc-form");
    const submit = form.querySelector("button");
    const error = form.querySelector("[role=alert]");
    const original = submit.textContent;
    const clear = () =>
      form.querySelectorAll("input[type=password]").forEach((input) => {
        input.value = "";
      });
    drawer.addEventListener("close", clear, { once: true });
    form.onsubmit = async (e) => {
      e.preventDefault();
      if (submit.disabled) return;
      const payload = { revision: a.revision };
      const f = new FormData(form);
      if (op !== "forget") {
        payload.scopes = f.getAll("scope");
        payload.region = f.get("region") || "global";
        if (!payload.scopes.length) {
          error.textContent = "请至少选择一项查询。";
          return;
        }
      }
      if (op !== "save") payload.confirmed = f.has("confirm");
      if (op === "connect") {
        payload.ak = form.querySelector("#cloud-ak").value.trim();
        payload.sk = form.querySelector("#cloud-sk").value.trim();
        clear();
      }
      submit.disabled = true;
      submit.textContent = op === "connect" ? "正在验证只读查询…" : "处理中…";
      error.textContent = "";
      try {
        await send(i, op, payload);
      } catch (err) {
        error.textContent =
          err.name === "Error"
            ? err.message
            : "连接中断，请刷新后核对账号状态。";
        submit.textContent = original;
        submit.disabled = false;
        return;
      }
      await finish(success, drawer.contains(form));
    };
  }

  function credentials(i) {
    const a = data.accounts[i],
      replace = a.source !== "none";
    const names =
      i < 2
        ? ["SecretId", "SecretKey"]
        : i === 2
          ? ["Access Key ID", "Secret Access Key"]
          : ["AccessKey", "SecretKey"];
    open(
      clouds[i].label + (replace ? " · 更换凭据" : " · 配置凭据"),
      soft(
        replace ? "验证成功后替换现有凭据" : "只读接入",
        "请使用专用只读密钥。凭据在本机加密保存，页面不会回显。拥有 Docker 管理权限的人员仍能访问运行中的服务。",
      ) +
        `<form id="acc-form" autocomplete="off">
      ${names.map((name, n) => `<label class="field">${name}<input id="cloud-${n ? "sk" : "ak"}" class="input" type="password" minlength="8" maxlength="256" autocomplete="new-password" autocapitalize="off" spellcheck="false" required placeholder="请输入 ${name}"></label>`).join("")}
      ${scopeFields(a, i)}
      <label class="scope"><input type="checkbox" name="confirm" required>我已在云平台确认此密钥仅有读取权限</label>
      <p class="note">保存前将向${clouds[i].label}发起所选基础查询。成功后启动采集，失败时保留原配置。验证无法判断密钥是否还有写权限。</p>
      <button class="btn primary">验证并保存</button><p role="alert" class="bad"></p></form>`,
    );
    bindForm(a, i, "connect", "只读凭据已验证并保存，已启动采集");
  }

  function forget(i) {
    const a = data.accounts[i];
    open(
      "移除凭据 · " + clouds[i].label,
      soft(
        "仅移除本机凭据",
        "将停止后续采集并删除采集卷中的这组密钥。历史账单和复核记录会保留。云端密钥仍然有效，如需吊销请前往云平台。",
      ) +
        `<form id="acc-form"><label class="scope"><input type="checkbox" name="confirm" required>确认移除${clouds[i].label}的本机凭据</label>
      <button class="btn bad">确认移除</button><p role="alert" class="bad"></p></form>`,
    );
    bindForm(a, i, "forget", "已移除本机凭据，已停止后续采集");
  }

  function config(i) {
    const a = data.accounts[i];
    if (can("credentials") && a.source === "none" && !a.issue)
      return credentials(i);
    const isFile = a.source === "file";
    const info = Object.entries(a.results)
      .map(
        ([k, r]) =>
          `<div class="soft"><div class="line"><b>${titles[k]}</b>${r.error ? pill("需检查", "orange") : pill("查询成功", "green")}</div><p>${value(a, k)}</p>${r.error && r.at ? '<small class="bad">' + esc(r.error) + "</small>" : ""}${r.pending ? "<small>获取于 " + time(r.at) + "</small>" : ""}${k === "instances" && r.at && r.value?.expires ? "<small>已知到期日 " + r.value.expires.length + " 台" + (r.value.expires.length ? " · 最早 " + esc(r.value.expires[0]) : "") + "</small>" : ""}</div>`,
      )
      .join("");
    open(
      clouds[i].label + (can("credentials") ? " · 采集配置" : " · 连接详情"),
      fields({
        采集状态: status(a),
        身份来源: isFile ? "本机独立采集卷" : "未配置",
        凭据保护: a.encrypted
          ? pill("已加密 · AES-256-GCM", "green")
          : "未确认",
        下次采集: a.next ? time(a.next) : "—",
      }) +
        `<div class="tools">${isFile && !a.paused ? btn("立即同步", "cloud-sync", i, "btn primary") : ""}${isFile ? btn(a.paused ? "恢复采集" : "暂停采集", a.paused ? "cloud-resume" : "cloud-pause", i) : ""}${btn("说明", "cloud-help", "", "link")}</div>
<div class="tools">${btn("更换凭据", "cloud-credentials", i)}${btn("移除凭据", "cloud-forget", i, "link bad")}</div>
${a.issue ? '<p class="bad">' + esc(a.issue) + "</p>" : ""}
${!can("credentials") ? "<small>凭据、采集范围和暂停状态仅管理员可修改。</small>" : isFile ? `<form id="acc-form">${scopeFields(a, i)}<button class="btn primary">保存并启动采集</button><p role="alert" class="bad"></p></form>` : ""}${info}`,
    );
    if (isFile && can("credentials")) bindForm(a, i, "save", "采集范围已更新");
  }
  async function finish(msg, close = true) {
    if (close) drawer.close();
    await Promise.all([load(), can("billing") && book.fresh(true)]);
    render();
    toast(msg);
  }
  async function action(op, id) {
    if (op === "help") return help();
    if (offline || !data) return toast("采集服务不可用，请稍后重试。");
    if (op === "add") return pickService();
    if (op !== "all" && op !== "bill" && !data.accounts[+id]) return;
    if (op === "credentials") return credentials(+id);
    if (op === "forget") return forget(+id);
    if (op === "config") return config(+id);
    if (op === "bill") return detail(id);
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
  return {
    load,
    view,
    action,
    status,
    resources,
    snapshot: () => ({ data, offline }),
  };
}
