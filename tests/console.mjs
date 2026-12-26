import assert from "node:assert/strict";
import test from "node:test";
import { integrations } from "../deploy/console/static/links.js";
import {
  buckets,
  coverageCounts,
  csvCell,
  usableBill,
  windowOf,
  windows,
} from "../deploy/console/static/risk.js";

const exp = (days, renewal = "手动续费", title = "检查到期") => ({
  days,
  renewal,
  warnings: [{ kind: "到期", title }],
});

test("each expiring record appears in exactly one window", () => {
  const rows = [
    exp(-1),
    exp(0, "手动续费", "已过到期时间"),
    exp(0),
    exp(3),
    exp(4, "自动续费"),
    exp(7),
    exp(8),
    exp(30, "自动续费"),
    exp(31),
  ];
  const ledger = buckets(rows);
  assert.deepEqual(
    ledger.map((x) => x.n),
    [2, 2, 2, 2],
  );
  assert.deepEqual(
    ledger.map((x) => x.attention),
    [2, 2, 1, 1],
  );
  assert.equal(windowOf(exp(3)), windows[1]);
  assert.equal(windowOf(exp(4)), windows[2]);
  assert.equal(windowOf(exp(31)), "");
});

test("exclude associated disks and snapshot retention from independent renewals", () => {
  for (const kind of ["备份", "关联", "费用"]) {
    assert.equal(windowOf({ days: 2, warnings: [{ kind }] }), "");
  }
  assert.equal(windowOf({ ...exp(0), days: undefined }), "");
});

test("local CSV treats resource labels as literal text", () => {
  for (const cell of [
    " +123",
    "=bad()",
    "-123",
    "@test",
    "\rnew",
    "000180012345678900",
  ]) {
    assert.ok(csvCell(cell).startsWith("\"'"));
  }
  assert.equal(csvCell('a"b,c'), '"a""b,c"');
  assert.equal(csvCell(null), '""');
});

test("budget, overview and account totals share the same evidence", () => {
  const m = "2026-12";
  const valid = { enabled: true, history: { [m]: { total: 0 } } };
  assert.ok(usableBill(valid, m));
  assert.ok(!usableBill(valid, "2026-11"));
  for (const flag of [{ enabled: false }, { paused: true }])
    assert.ok(!usableBill({ ...valid, ...flag }, m));
  for (const sample of [
    { total: null },
    { total: 1, stale: true },
    { total: 1, error: "过期" },
  ])
    assert.ok(!usableBill({ ...valid, history: { [m]: sample } }, m));
});

test("one paid item has one type of evidence, including stale items", () => {
  const data = coverageCounts([
    { direct: true, coverage: "instance" },
    { direct: true, coverage: "renewal" },
    { direct: true, coverage: "finance", stale: true },
    { direct: false, coverage: "instance" },
    { direct: true },
  ]);
  assert.deepEqual(data, {
    total: 4,
    instance: 1,
    renewal: 1,
    finance: 2,
    stale: 1,
  });
});

test("robot settings mask inputs, clear them on save and keep the real stream off", async (t) => {
  const oldDocument = globalThis.document;
  globalThis.document = { addEventListener() {} };
  t.after(() => {
    if (oldDocument === undefined) delete globalThis.document;
    else globalThis.document = oldDocument;
  });
  const state = {
    ai: { mode: "off", profiles: [], encrypted: true },
    ding: {
      mode: "local",
      roles: [],
      scenarios: [],
      credentials: {
        revision: "test-revision",
        configured: false,
        encrypted: false,
      },
    },
  };
  const controls = {
    client_id: { value: "sample-id" },
    client_secret: { value: "sample-secret" },
    robot_code: { value: "sample-code" },
  };
  const button = {};
  const form = {
    querySelector: (key) =>
      key === "button" ? button : controls[key.slice(7)],
    querySelectorAll: () => Object.values(controls),
  };
  const drawer = {
    addEventListener() {},
    querySelector: () => form,
    contains: () => true,
    close() {},
  };
  let markup = "",
    sent;
  const render = (v) => v;
  const panel = integrations(
    {
      drawer,
      api: async () => state,
      esc: render,
      icon: render,
      btn: render,
      pill: render,
      card: (title, body) => body,
      section: render,
      soft: (title, text) => text,
      open: (title, body) => {
        markup = body;
      },
      render,
      toast: render,
    },
    { plugins() {} },
  );
  const mocked = t.mock.method(globalThis, "fetch", async (path, options) => {
    sent = { path, options };
    state.ding.credentials = {
      revision: "later",
      configured: true,
      encrypted: true,
    };
    return { ok: true, json: async () => ({ ok: true }) };
  });
  await panel.load();
  assert.match(panel.view(), /配置机器人凭据/);
  await panel.action("robot-save");
  assert.equal(markup.match(/type="password"/g).length, 3);
  assert.doesNotMatch(markup, /sample-/);
  await form.onsubmit({ preventDefault() {} });
  assert.equal(mocked.mock.callCount(), 1);
  assert.equal(sent.path, "/console/stream/credentials/save");
  assert.equal(sent.options.method, "POST");
  assert.equal(sent.options.redirect, "error");
  assert.equal(JSON.parse(sent.options.body).client_secret, "sample-secret");
  assert.ok(Object.values(controls).every((element) => !element.value));
  assert.match(panel.view(), /更换机器人凭据/);
  assert.doesNotMatch(panel.view(), /sample-secret/);
  await panel.action("robot-remove");
  assert.match(markup, /type="checkbox" required/);
  state.ding.mode = "subscribed";
  assert.doesNotMatch(panel.view(), /更换机器人凭据|移除凭据/);
});
