"use client";
import { clock, stamp, type Dashboard } from "../lib/data";
import { lastRead } from "../lib/balances";

const AUTO_PULL_MINUTES = 10;   // 打开页面时，距上次读取超过 10 分钟就自动从 Plaid 拉取

/** 总览顶部：这页数据是什么时候同步的、页面什么时候刷新的、下次什么时候会再同步。 */
export function SyncBar({ d, refreshedAt, busy, onRefresh }: {
  d: Dashboard; refreshedAt: Date | null; busy: boolean; onRefresh: () => void;
}) {
  const read = lastRead(d.connections);
  const bank = d.connections.map(c => c.transactionSourceUpdatedAt).filter((x): x is string => !!x).sort().at(-1) ?? null;
  const next = read ? new Date(new Date(read).getTime() + AUTO_PULL_MINUTES * 60_000) : null;
  return (
    <div className="sync-bar">
      <span>数据同步于 <b>{stamp(read)}</b></span>
      {bank && <span>银行交易更新 {stamp(bank)}</span>}
      {refreshedAt && <span>页面刷新于 {clock(refreshedAt)}</span>}
      {next && <span>下次自动同步：{next.getTime() <= Date.now() ? "现在打开或刷新页面即可" : `${clock(next)} 之后打开或刷新页面`}</span>}
      <button type="button" className="secondary" disabled={busy} onClick={onRefresh}>{busy ? "刷新中…" : "刷新"}</button>
    </div>
  );
}
