"use client";
import { useEffect, useState } from "react";
import { money, period, coverage, type Dashboard } from "../lib/data";

type Range = "yesterday" | "three" | "seven" | "day";
const RANGES: [Range, string][] = [["yesterday", "昨日"], ["three", "近三日"], ["seven", "近七日"], ["day", "某一日"]];
const KEY = "spend-range";
const DAY = 86_400_000;
const shift = (iso: string, days: number) => new Date(Date.parse(iso + "T12:00:00Z") + days * DAY).toISOString().slice(0, 10);
const md = (iso: string) => `${Number(iso.slice(5, 7))} 月 ${Number(iso.slice(8, 10))} 日`;
/** 洛杉矶日历的今天（看板按这个时区记账） */
function todayLA() {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "America/Los_Angeles", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
}
const worst = (list: string[]) => list.includes("unavailable") ? (list.every(c => c === "unavailable") ? "unavailable" : "partial")
  : list.includes("partial") ? "partial" : "complete";

/** 总览第一张卡：默认昨日消费，可切近三日、近七日或某一日。已入账口径同近七日（已扣分摊），再加上这几天的待入账并注明；
 * 银行还没入账的日子（比如昨天）就直接显示待入账，不会显示 $0。 */
export function SpendCard({ d }: { d: Dashboard }) {
  const recent = d.recentDays ?? [];
  const [range, setRange] = useState<Range>("yesterday");
  const [picked, setPicked] = useState<string>("");
  const [yesterday, setYesterday] = useState<string>("");
  useEffect(() => {
    // 演示站（NEXT_PUBLIC_DEMO_FROZEN=1）的合成数据停在固定日期：把数据截止日当作“昨天”，否则一打开就是“未提供”
    setYesterday(process.env.NEXT_PUBLIC_DEMO_FROZEN === "1" && d.sourceMode === "demo" ? d.cutoff : shift(todayLA(), -1));
    try { const v = localStorage.getItem(KEY); if (v && RANGES.some(([r]) => r === v)) setRange(v as Range); } catch { /* 可选 */ }
  }, [d.sourceMode, d.cutoff]);
  const choose = (r: Range) => { setRange(r); try { localStorage.setItem(KEY, r); } catch { /* 隐私模式 */ } };
  const first = recent[0]?.date, last = recent[recent.length - 1]?.date ?? d.cutoff;
  const day = picked || (yesterday && yesterday <= last ? yesterday : last);

  // 没有逐日数据（旧版本看板）：照旧显示近七日
  const useWeek = !recent.length;
  let from: string, through: string;
  if (useWeek) { from = d.week.period.from; through = d.week.period.through; }
  else if (range === "three") { from = shift(last, -2); through = last; }
  else if (range === "seven") { from = shift(last, -6); through = last; }
  else if (range === "day") { from = through = day; }
  else { from = through = yesterday || last; }
  const rows = recent.filter(r => r.date >= from && r.date <= through);
  const missing = !useWeek && through > last;     // 银行还没更新到这一天
  const cov = useWeek ? d.week.coverage : missing ? (rows.length ? "partial" : "unavailable") : worst(rows.map(r => r.coverage));
  const known = rows.filter(r => r.personalNetCents != null);
  const posted = useWeek ? d.week.personalNetCents : known.length ? known.reduce((a, r) => a + (r.personalNetCents ?? 0), 0) : null;
  const pending = (d.spending.pendingDays ?? []).filter(p => p.date >= from && p.date <= through).reduce((a, p) => a + p.totalCents, 0);
  const total = pending > 0 ? (posted ?? 0) + pending : posted;
  const onlyPending = pending > 0 && (posted == null || (!useWeek && known.every(r => r.personalNetCents === 0)));
  const title = useWeek ? "近七日消费" : RANGES.find(([r]) => r === range)![1] + "消费";

  return <article className="week-card">
    <div className="week-head">
      <span>{title}</span>
      {onlyPending ? <em className="week-tag">待入账</em> : cov !== "complete" && <em className="week-tag">{coverage(cov)}</em>}
    </div>
    {recent.length > 0 && <div className="spend-range" role="group" aria-label="消费区间">
      {RANGES.map(([r, label]) => <button key={r} type="button" aria-pressed={range === r} onClick={() => choose(r)}>{label}</button>)}
      {range === "day" && <input type="date" aria-label="选择日期" min={first} max={last} value={day}
        onChange={e => e.target.value && setPicked(e.target.value)} />}
    </div>}
    <div className="week-main">
      <strong>{money(total)}</strong>
      <small>
        {from === through ? md(from) : period({ from, through })}
        {useWeek || range === "seven" ? <> · 已扣分摊 <b>{money(d.week.zelleSplitCents)}</b></> : null}
        {missing && <> · 银行数据截至 {md(last)}</>}
        {pending > 0 && (onlyPending ? <> · 全部为待入账</> : <> · 含待入账 <b>{money(pending)}</b></>)}
      </small>
    </div>
    <div className="week-more">
      {([["本月", d.month], ["本年", d.year]] as const).map(([label, t]) => t && (
        <div key={label}>
          <span>{label}{t.coverage !== "complete" && <em>{coverage(t.coverage)}</em>}</span>
          <b>{money(t.personalNetCents)}</b>
        </div>
      ))}
    </div>
  </article>;
}
