import { accountKeys, clouds, modules } from "./data.js";
import { current, hasPage, mutate } from "./session.js";
import { csvCell } from "./risk.js";

const pages = {
  overview: "仅统计授权云账号中的资源和运行风险。",
  events: "按风险等级排序，同一资源的多条提醒合并显示。",
  health: "核查运行状态、采集异常与 CPU 负载。缺少样本时请结合云端监控复核。",
  life: "查看独立到期日、关联主机及快照保留提醒。到期时间采用北京时间。",
  security: "网络、隔离和备份信号仅供排查，不能据此认定公网暴露。",
  opt: "核对负载、关机状态和未绑定资源。调整前请确认业务依赖。",
  review: "跟进和复核只记录在本机，不会变更云端资源。",
};
const states = {
  new: ["待跟进", "gray"],
  tracking: ["跟进中", "blue"],
  pending: ["待复核", "orange"],
  reviewed: ["已复核", "green"],
};
const transitions = {
  new: ["track", "submit"],
  tracking: ["untrack", "submit"],
  pending: ["return", "review"],
  reviewed: ["track", "submit"],
};
const actions = {
  track: "开始跟进",
  untrack: "取消跟进",
  submit: "提交复核",
  return: "退回跟进",
  review: "完成复核",
};
const severity = [
  ["无提醒", "gray"],
  ["提示", "blue"],
  ["需复核", "orange"],
  ["高风险", "red"],
];
const indexOf = (k) => accountKeys.indexOf(k);
const cloud = (key) => clouds[indexOf(key)].label;
const size = 25;

export function accountFilter(icon, index) {
  const options = [-1, ...current.accounts.map(indexOf)];
  const label = (i) => (i < 0 ? "全部授权账号" : clouds[i].label);
  return `<label class="select">${icon("cloud")}${label(index)}${icon("chevron-down")}<select id="account" aria-label="云账号">${options.map((i) => `<option value="${i}" ${i === index ? "selected" : ""}>${label(i)}</option>`).join("")}</select></label>`;
}

export function scopedPanel(ui, cloudUI) {
  const {
    api,
    brand,
    pill,
    drawer,
    open,
    btn,
    row,
    table,
    card,
    section,
    fields,
    soft,
    time,
    icon,
    esc,
    metrics,
    toast,
    render,
  } = ui;
  let page,
    response,
    records = [],
    selection = [],
    error = false,
    seq = 0,
    pageNo = 0,
    term = "",
    region = "",
    kind = "",
    currentItem;
  const choose = (k, filter) => filter < 0 || k === accountKeys[filter];
  const label = (a) => a.name || a.ref || a.product;
  const step = (name, id = "", title = "", cls = "link") =>
    btn(title, "scope-" + name, id, cls);
  const state = (a) => pill(...states[a.stateLabel]);
  const risk = (a) => pill(...severity[a.level]);
  const cpu = (a) => (a.cpu?.p95 == null ? "—" : esc(a.cpu.p95) + "%");
  const note = () =>
    `<p class="scope-note">${icon("shield-check")}${pages[page]}</p>`;
  function reset(key) {
    page = key;
    seq++;
    response = null;
    error = false;
    records = [];
    selection = [];
    currentItem = null;
    filters();
  }
  function filters() {
    pageNo = 0;
    term = region = kind = "";
  }
  async function load() {
    if (page === "accounts") return cloudUI.load();
    if (!Object.hasOwn(pages, page) && page !== "logs") return false;
    const ticket = ++seq;
    try {
      const result = await api(
        page === "logs" ? "/console/work" : "/console/resources/" + page,
      );
      if (ticket !== seq) return false;
      const changed =
        error || JSON.stringify(response) !== JSON.stringify(result);
      response = result;
      error = false;
      return changed;
    } catch {
      if (ticket !== seq) return false;
      const changed = !error;
      error = true;
      response = null;
      return changed;
    }
  }
  function accounts(filter) {
    const { data, offline } = cloudUI.snapshot();
    if (!data || offline)
      return section(
        offline ? "暂时无法读取云账号，请刷新重试。" : "正在读取云账号…",
      );
    const rows = current.accounts
      .filter((k) => choose(k, filter))
      .map((k) => {
        const i = indexOf(k),
          a = data.accounts[i];
        if (!a) return "";
        const v = a.results.instances?.value;
        return row(
          [
            brand(i),
            cloudUI.status(a),
            esc(a.region || "—"),
            v ? esc(v.running) + " / " + esc(v.total) + " 台" : "—",
            a.checked ? time(a.checked) : "—",
            btn("管理", "cloud-config", i, "link"),
          ],
          "cloud-config",
          i,
        );
      });
    return card(
      "云账号 · " + rows.length,
      table("云账号 连接状态 区域 运行中/总数 最近采集 操作", rows) +
        section(
          "<small>仅显示已授权账号。实例数量按配置的采集区域统计。</small>",
        ),
      btn(icon("refresh-cw") + "同步账号", "cloud-all", filter, "btn"),
    );
  }
  function summary(entries) {
    const total = (k) => entries.reduce((n, [, a]) => n + a[k], 0);
    const live = entries.filter(([, a]) => a.enabled && !a.paused);
    const badge = (a) =>
      a.paused
        ? pill("已暂停", "gray")
        : !a.enabled
          ? pill("未启用", "gray")
          : a.at
            ? pill("已采集", "green")
            : pill("待同步", "blue");
    return (
      metrics([
        [
          "已启用账号",
          live.length + " / " + entries.length,
          "当前授权范围",
          "cloud",
        ],
        ["已识别资源", total("count"), "含待核验记录", "boxes"],
        ["需复核", total("attention"), "含高风险资源", "bell-ring"],
        ["高风险", total("critical"), "优先核查", "shield-check"],
      ]) +
      card(
        "账号概览",
        table(
          "云账号 采集状态 地域数 资源数 需复核 高风险 最近采集",
          entries.map(([k, a]) =>
            row([
              brand(indexOf(k)),
              badge(a),
              a.regions,
              a.count,
              a.attention,
              a.critical ? pill(a.critical, "red") : "0",
              a.at ? time(a.at) : "—",
            ]),
          ),
        ) + note(),
        hasPage("events")
          ? '<button class="link" data-go="events">查看事件</button>'
          : "",
      )
    );
  }
  function option(id, name, values, v) {
    return `<select id="scope-${id}" class="input" aria-label="${name}"><option value="">${name}</option>${values.map(([key, text]) => `<option value="${esc(key)}" ${v === key ? "selected" : ""}>${esc(text)}</option>`).join("")}</select>`;
  }
  function list() {
    const regions = [
      ...new Set(records.map((a) => a.region).filter(Boolean)),
    ].sort();
    const choices =
      page === "review"
        ? Object.entries(states).map(([k, v]) => [k, v[0]])
        : severity.map(([text], idx) => [String(idx), text]).reverse();
    const tools = `<div class="scope-filters"><input type="search" id="scope-query" class="input" value="${esc(term)}" placeholder="搜索资源、产品或风险" aria-label="搜索资源">
        ${option(
          "region",
          "全部地域",
          regions.map((r) => [r, r]),
          region,
        )}
        ${option("kind", page === "review" ? "全部状态" : "全部等级", choices, kind)}</div>`;
    return card(
      (page === "review" ? "运营复核" : modules[page][0]) +
        " · " +
        records.length,
      tools + `<div id="scope-list">${results()}</div>` + note(),
      step("export", "", icon("download") + "导出", "btn"),
    );
  }
  function results() {
    const q = term.trim().toLowerCase();
    selection = records.filter(
      (a) =>
        (!region || a.region === region) &&
        (!kind ||
          (page === "review" ? a.stateLabel : String(a.level)) === kind) &&
        [
          a.name,
          a.ref,
          a.product,
          a.region,
          a.state,
          cloud(a.account),
          ...a.warnings.map((w) => w.title),
        ]
          .join(" ")
          .toLowerCase()
          .includes(q),
    );
    const count = selection.length,
      n = Math.max(1, Math.ceil(count / size));
    pageNo = Math.min(Math.max(0, pageNo), n - 1);
    const headers = {
      life: "到期时间",
      review: "跟进状态",
      health: "CPU/P95",
      opt: "CPU/P95",
    };
    const rows = selection
      .slice(pageNo * size, (pageNo + 1) * size)
      .map((a) => {
        const extra =
          page === "life"
            ? esc(a.expire || "—")
            : page === "review"
              ? state(a)
              : cpu(a);
        return row(
          [
            `<div class="scope-name"><b>${esc(label(a))}</b><small>${esc(a.product)}</small></div>`,
            brand(indexOf(a.account)),
            esc(a.region || "—"),
            ...(headers[page] ? [extra] : []),
            risk(a),
            esc(a.warnings[0]?.title || a.state || "待核实"),
            step("detail", a.id, "详情"),
          ],
          "scope-detail",
          a.id,
        );
      });
    return (
      table(
        "资源与产品 云账号 地域 " +
          (headers[page] ? headers[page] + " " : "") +
          "风险等级 主要信号 操作",
        rows,
      ) +
      `<div class="scope-pages"><small>共 ${count} 条 · 第 ${pageNo + 1} / ${n} 页</small><div class="tools">${pageNo ? step("step", "-1", "上一页") : ""}${pageNo + 1 < n ? step("step", "1", "下一页") : ""}</div></div>`
    );
  }
  function instances(filter) {
    if (response.instances === undefined) return "";
    if (!response.instances) return section("所选区域的实例清单暂时不可用。");
    const groups = Object.entries(response.instances).filter(([k]) =>
      choose(k, filter),
    );
    if (!groups.length) return "";
    const life = page === "life";
    const rows = groups.map(([k, r]) => {
      const dates = [...(r.expires || [])].sort();
      return row([
        brand(indexOf(k)),
        esc(r.region || "—"),
        r.total ?? "—",
        ...(life ? [dates.length, esc(dates[0] || "—")] : [r.running ?? "—"]),
        r.paused || r.failed
          ? pill("需复核", "orange")
          : r.at
            ? time(r.at)
            : "待采集",
      ]);
    });
    let dates = "";
    if (life) {
      const rows = groups
        .flatMap(([k, r]) => {
          const counts = new Map();
          for (const d of r.expires || [])
            counts.set(d, (counts.get(d) || 0) + 1);
          return Array.from(counts, ([d, n]) => ({ d, n, k }));
        })
        .sort((a, b) => a.d.localeCompare(b.d))
        .map(({ d, n, k }) => row([brand(indexOf(k)), esc(d), n]));
      if (rows.length)
        dates = `<details class="scope-dates"><summary>查看到期日分布</summary>${table("云账号 到期日期 实例数", rows)}</details>`;
    }
    return card(
      "云服务器 · 采集区域",
      table(
        "云账号 地域 实例数 " +
          (life ? "已知到期日 最早到期" : "运行中") +
          " 最近采集",
        rows,
      ) +
        dates +
        section(
          "<small>仅汇总各账号所选地域的实例，与资源清单可能重叠。</small>",
        ),
    );
  }
  function view(filter) {
    if (page === "accounts") return accounts(filter);
    if (error || !response)
      return section(
        error ? "暂时无法读取数据，请刷新重试。" : "正在读取已授权数据…",
      );
    if (page === "logs") {
      const rows = response.history
        .filter((r) => filter < 0 || choose(r.account, filter))
        .map((r) =>
          row([
            time(r.at),
            esc(r.actor),
            r.account ? brand(indexOf(r.account)) : "个人",
            esc(r.event),
            esc(r.ref || "—"),
          ]),
        );
      return card(
        "操作记录",
        table("时间 操作人 范围 事件 对象", rows) +
          section("<small>仅显示已授权的操作和本人的登录记录。</small>"),
      );
    }
    const entries = Object.entries(response.accounts).filter(([k]) =>
      choose(k, filter),
    );
    if (page === "overview") return summary(entries);
    records = entries
      .flatMap(([k, a]) =>
        (a.assets || []).map((x) => ({
          ...x,
          account: k,
          paused: a.paused || !a.enabled,
        })),
      )
      .filter((a) => page !== "events" || a.warnings.length)
      .sort(
        (a, b) => b.level - a.level || (a.days ?? 99999) - (b.days ?? 99999),
      );
    const count = (fn) => records.filter(fn).length;
    const stale = entries.filter(([, a]) => a.paused || !a.enabled || !a.at);
    return (
      metrics([
        ["当前账号", entries.length, "按上方账号筛选", "cloud"],
        ["资源条目", records.length, "当前模块可见", "boxes"],
        ["需复核", count((a) => a.level >= 2), "含高风险资源", "bell-ring"],
        page === "review"
          ? [
              "待复核",
              count((a) => a.stateLabel === "pending"),
              "已提交待处理",
              "clipboard-check",
            ]
          : ["高风险", count((a) => a.level === 3), "优先核查", "shield-check"],
      ]) +
      (stale.length
        ? `<div class="costwarn">${stale.map(([k]) => cloud(k)).join("、")} 暂停采集或缺少最新快照，数据可能不完整。</div>`
        : "") +
      instances(filter) +
      list()
    );
  }
  function detail(a) {
    currentItem = a;
    const info = {
      云账号: brand(indexOf(a.account)),
      产品: esc(a.product),
      资源标识: esc(a.ref || "—"),
      地域: esc(a.region || "—"),
      运行状态: esc(a.state || "待核实"),
      风险等级: risk(a),
    };
    if (a.expire) info["到期时间"] = esc(a.expire);
    if (a.renewal) info["续费方式"] = esc(a.renewal);
    if (a.cpu) info["CPU P95 / 峰值"] = cpu(a) + " / " + esc(a.cpu.peak) + "%";
    if (a.stateLabel) info["跟进状态"] = state(a);
    const controls =
      page === "review" && !a.paused
        ? transitions[a.stateLabel]
            .map((k) => step(k, a.id, actions[k], "btn"))
            .join("")
        : "";
    open(
      "资源详情",
      `<h3>${esc(label(a))}</h3>` +
        fields(info) +
        a.warnings
          .map((w) => soft(esc(w.title), esc(w.action || "请核实当前状态")))
          .join("") +
        (a.paused ? "<small>已暂停采集，仅显示历史快照。</small>" : "") +
        `<div class="tools">${controls}${btn("AI 核查建议", "links-resource", a.id)}</div>` +
        (controls ? "<small>仅记录本地处理进度，不执行云端变更。</small>" : ""),
    );
  }
  function exportRows() {
    if (!selection.length) return toast("当前没有可导出的记录");
    const rows = [
      [
        "云账号",
        "地域",
        "名称",
        "标识",
        "产品",
        "状态",
        "风险",
        "提醒",
        "到期时间",
        "跟进状态",
      ],
      ...selection.map((a) => [
        cloud(a.account),
        a.region,
        a.name,
        a.ref,
        a.product,
        a.state,
        severity[a.level][0],
        a.warnings.map((w) => w.title).join(" / "),
        a.expire,
        states[a.stateLabel]?.[0],
      ]),
    ];
    const blob = new Blob(
      ["\ufeff" + rows.map((r) => r.map(csvCell).join(",")).join("\r\n")],
      { type: "text/csv;charset=utf-8" },
    );
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "cloudops-" + page + ".csv";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 500);
  }
  async function action(op, id) {
    if (op === "export") return exportRows();
    if (op === "step") {
      pageNo += Number(id);
      return render();
    }
    if (op === "detail") {
      const a = records.find((r) => r.id === id);
      return a ? detail(a) : toast("记录已更新，请刷新");
    }
    if (
      page !== "review" ||
      currentItem?.id !== id ||
      !Object.hasOwn(actions, op)
    )
      return;
    const { signal, version } = currentItem;
    try {
      await mutate("/console/work/" + id + "/" + op, { signal, version });
      drawer.close();
      toast("已更新本机跟进状态");
    } catch (e) {
      drawer.close();
      toast(e.message);
    }
    await load();
    render();
  }
  document.addEventListener("input", (e) => {
    const { id, value } = e.target;
    if (!["scope-query", "scope-region", "scope-kind"].includes(id)) return;
    if (id === "scope-query") term = value;
    if (id === "scope-region") region = value;
    if (id === "scope-kind") kind = value;
    pageNo = 0;
    document.querySelector("#scope-list").innerHTML = results();
  });
  function search(add) {
    for (const a of records)
      add(
        label(a),
        cloud(a.account) + " · " + a.product,
        `data-act="scope-detail" data-id="${a.id}"`,
        a.ref,
      );
    if (page === "accounts")
      for (const k of current.accounts)
        add(
          cloud(k),
          "连接详情",
          `data-act="cloud-config" data-id="${indexOf(k)}"`,
        );
  }
  return { load, view, action, reset, filters, search };
}
