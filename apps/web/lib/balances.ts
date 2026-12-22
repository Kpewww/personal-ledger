import type { Connection, Dashboard } from "./data";

export function balanceRows(connections: Connection[], creditOnly: boolean) {
  const rows = connections.flatMap(c => c.accounts
    .filter(a => !creditOnly || a.kind === "credit_card")
    .map(a => ({ ...a, institution: c.institution })));
  if (creditOnly)   // 未还信用卡：按欠款从高到低
    return rows.sort((a, b) => Math.max(0, -(b.positionCents ?? 0)) - Math.max(0, -(a.positionCents ?? 0)));
  // 净资产：资产（正数）在前、按金额从大到小；欠款（负数）在后、欠得多的在前
  return rows.sort((a, b) => {
    const pa = a.positionCents ?? 0, pb = b.positionCents ?? 0;
    if ((pa >= 0) !== (pb >= 0)) return pb >= 0 ? 1 : -1;
    return Math.abs(pb) - Math.abs(pa);
  });
}

/** 这些连接里最近一次成功从 Plaid 读取的时间。 */
export function lastRead(connections: Connection[]) {
  return connections.map(c => c.appLastSuccessfulReadAt).filter((x): x is string => !!x).sort().at(-1) ?? null;
}

const shortStamp = (s: string) => new Intl.DateTimeFormat("zh-CN", {
  timeZone: "America/Los_Angeles", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
}).format(new Date(s));

export function balanceStatus(d: Dashboard, creditOnly: boolean, syncingId?: string, readFailed = false) {
  const relevant = d.connections.filter(c => !creditOnly || !c.accounts.length ||
    c.accounts.some(a => a.kind === "credit_card"));
  const rows = balanceRows(relevant, creditOnly);
  if (readFailed || relevant.some(c => ["failed", "unavailable", "reauth_required"].includes(c.status)))
    return { tone: "red", label: "待更新" };
  if (relevant.some(c => c.status === "syncing" || c.id === syncingId))
    return { tone: "amber", label: "更新中" };
  if (d.balanceCoverage !== "complete" || relevant.some(c => c.status === "partial"))
    return { tone: "red", label: "覆盖不全" };
  if (!rows.length) return { tone: "neutral", label: "无账户" };
  if (relevant.some(c => c.status !== "ready")) return { tone: "red", label: "待更新" };
  if (rows.some(a => a.positionCents === null)) return { tone: "red", label: "余额缺失" };
  // 正常时直接写上次同步时间：一天内为绿，更早为黄
  const read = lastRead(relevant);
  if (!read) return { tone: "neutral", label: "未同步" };
  const fresh = Date.now() - new Date(read).getTime() < 24 * 3600_000;
  return { tone: fresh ? "green" : "amber", label: "同步于 " + shortStamp(read) };
}
