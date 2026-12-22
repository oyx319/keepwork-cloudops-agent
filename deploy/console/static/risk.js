export function usableBill(account, month) {
  const bill = account?.history?.[month];
  return Boolean(
    account?.enabled &&
      !account.paused &&
      bill?.total != null &&
      !bill.error &&
      !bill.stale,
  );
}
export function coverageCounts(rows) {
  const counts = { instance: 0, renewal: 0, finance: 0, total: 0, stale: 0 };
  for (const r of rows) {
    if (!r.direct) continue;
    counts.total++;
    counts[
      ["instance", "renewal"].includes(r.coverage) ? r.coverage : "finance"
    ]++;
    if (r.stale) counts.stale++;
  }
  return counts;
}
export const windows = ["已到期", "3 天内到期", "4 至 7 天", "8 至 30 天"];
export const expiring = (r) =>
  r.days != null && r.days <= 30 && r.warnings.some((w) => w.kind === "到期");
export function windowOf(r) {
  if (!expiring(r)) return "";
  if (r.days < 0 || r.warnings.some((w) => w.title === "已过到期时间"))
    return windows[0];
  return windows[r.days <= 3 ? 1 : r.days <= 7 ? 2 : 3];
}
export function buckets(rows) {
  const grouped = windows.map((name) => ({ name, n: 0, attention: 0 }));
  for (const r of rows) {
    const key = windowOf(r);
    if (!key) continue;
    const bucket = grouped[windows.indexOf(key)];
    bucket.n++;
    if (r.renewal !== "自动续费") bucket.attention++;
  }
  return grouped;
}
export function csvCell(x) {
  const value = String(x ?? "");
  const prefix =
    /^[=+@-]/.test(value.trimStart()) ||
    /^[\t\r\n]/.test(value) ||
    /^\d{15,}$/.test(value)
      ? "'"
      : "";
  return '"' + prefix + value.replaceAll('"', '""') + '"';
}
