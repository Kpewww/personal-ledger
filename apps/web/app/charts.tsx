"use client";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  money,
  percent,
  type Spending,
  type Series,
  type Total,
} from "../lib/data";
// 管家信笺配色：墨蓝、黄铜、苔绿、梅紫、砖红、石板灰（浅色与深色底上都可读）
const colors = [
  "#3c6496",
  "#b8893c",
  "#4f8a6a",
  "#8a6a90",
  "#b5604a",
  "#7a8796",
];
type Anchor = { x: number; y: number };
/** 浮动说明：默认放在指针正上方，指针（箭头朝左上、往右下延伸约 20px）不会盖住它；
 *  上方放不下时放到指针下方、让开箭头。先按尺寸量好再显示，避免闪一下。 */
function Tip({ at, children }: { at: Anchor; children: React.ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const { width: w, height: h } = el.getBoundingClientRect();
    const vw = document.documentElement.clientWidth, vh = window.innerHeight;
    const left = Math.max(6, Math.min(at.x - w / 2, vw - w - 6));
    const above = at.y - h - 14;
    const top = above >= 6 ? above : Math.min(at.y + 26, vh - h - 6);
    setPos(p => (p && p.left === left && p.top === top ? p : { left, top }));
  }, [at.x, at.y, children]);
  return (
    <div ref={ref} role="tooltip" className="tooltip"
      style={pos ? { left: pos.left, top: pos.top } : { left: 0, top: 0, visibility: "hidden" }}>
      {children}
    </div>
  );
}
const valid = (v: number | null | undefined): v is number =>
  v != null && Number.isFinite(v);
function linePath(
  s: Series | undefined,
  x: (d: number) => number,
  y: (n: number) => number,
) {
  let previous = -2;
  return (s?.points ?? [])
    .map((p) => {
      if (!valid(p.cumulativeCents)) {
        previous = -2;
        return "";
      }
      const op = previous + 1 === p.day ? "L" : "M";
      previous = p.day;
      return op + x(p.day) + " " + y(p.cumulativeCents);
    })
    .join(" ");
}
function monthLength(month: string) {
  const [year, number] = month.split("-").map(Number);
  return new Date(Date.UTC(year, number, 0)).getUTCDate();
}

export function Trend({ spending: s, cutoff, monthCoverage }: { spending: Spending; cutoff: string; monthCoverage: string }) {
  const [custom, setCustom] = useState(false);
  const currentMonth = cutoff.slice(0, 7);
  const cutoffDay = Number(cutoff.slice(8));
  const meanId = s.options.find(o => o.id === "historical_mean")?.seriesId;
  const months = new Map<string, Series>();
  for (const line of s.series) {
    const [month] = line.sourceMonths;
    if (line.sourceMonths.length !== 1 || month > currentMonth || line.id === meanId) continue;
    const dated = line.points.filter(p => p.date?.startsWith(month + "-") && valid(p.cumulativeCents));
    if (!dated.length) continue;
    const previous = months.get(month);
    if (!previous || dated.length > previous.points.length) months.set(month, { ...line, points: dated });
  }
  const monthKeys = [...months.keys()].sort().reverse();
  const [first, setFirst] = useState(monthKeys[0] ?? "");
  const [second, setSecond] = useState(monthKeys[1] ?? "");
  const paired = custom && months.has(first) && months.has(second) && first !== second;
  const limit = first === currentMonth || second === currentMonth ? cutoffDay : 31;
  function clipped(month: string) {
    const line = months.get(month)!;
    return { ...line, points: line.points.filter(p => p.day <= Math.min(limit, monthLength(month))) };
  }
  const [choice, choose] = useState(s.defaultOptionId);
  const [focus, setFocus] = useState<{ day: number; at: Anchor } | null>(null);
  const [lastDay, setLastDay] = useState<number | null>(null);
  const ref = useRef<SVGSVGElement>(null);
  const [width, setWidth] = useState(640);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const observer = new ResizeObserver(() =>
      setWidth(Math.max(200, el.clientWidth)),
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  const option = s.options.find((o) => o.id === choice);
  const current = paired ? clipped(first) : s.series.find((z) => z.id === s.currentSeriesId);
  const comparison = paired ? clipped(second) : s.series.find((z) => z.id === option?.seriesId);
  const series = [current, comparison];
  // 待入账占位：本月累计 + 截至当天的待入账，画成虚线（不计入任何合计）
  const pendingByDay = new Map((!paired ? s.pendingDays ?? [] : []).filter(p => p.date.startsWith(currentMonth + "-"))
    .map(p => [Number(p.date.slice(8)), p.totalCents] as const));
  const pendingTotal = [...pendingByDay.values()].reduce((a, b) => a + b, 0);
  // 每天的值 = 截至当天最近一个已入账累计（月初银行还没数据时为 0）+ 截至当天的待入账；只画到截止日
  const withPending: Series | undefined = (() => {
    if (!pendingTotal || !current) return undefined;
    const byDay = new Map(current.points.map(p => [p.day, p]));
    let base = 0, carried = 0;
    const points = Array.from({ length: cutoffDay }, (_, i) => {
      const day = i + 1, p = byDay.get(day);
      if (p && valid(p.cumulativeCents)) base = p.cumulativeCents!;
      carried += pendingByDay.get(day) ?? 0;
      return { day, date: p?.date ?? `${currentMonth}-${String(day).padStart(2, "0")}`, sampleCount: p?.sampleCount ?? 1,
        cumulativeCents: base + carried };
    });
    return { ...current, id: "with-pending", points };
  })();
  const defaultIds = new Set([s.currentSeriesId, ...s.options.map(o => o.seriesId)]);
  const axes = paired ? [current!, comparison!] : s.series.filter(z => defaultIds.has(z.id));
  const lines = [...axes, ...(withPending ? [withPending] : [])];
  const values = lines.flatMap((z) =>
    z.points.map((p) => p.cumulativeCents).filter(valid),
  );
  const lo = Math.min(0, ...values),
    hi = Math.max(lo === 0 ? 100 : 0, ...values);
  const days = paired ? Math.min(limit, Math.max(monthLength(first), monthLength(second))) : Math.max(
    1,
    ...axes.flatMap((line) => line.points.map((p) => p.day)),
  );
  const left = 66,
    right = width - 15,
    top = 12,
    bottom = 198;
  // 每天花了多少：本月（或基准月）累计的逐日差值，画成底部的浅色柱；待入账叠在上面用虚线框
  const dailyOf = (line: Series | undefined) => {
    const out = new Map<number, number>();
    let prev = 0;
    for (const p of line?.points ?? []) {
      if (!valid(p.cumulativeCents)) continue;
      out.set(p.day, p.cumulativeCents! - prev);
      prev = p.cumulativeCents!;
    }
    return out;
  };
  const daily = dailyOf(current);
  const barTop = Math.max(1, ...[...new Set([...daily.keys(), ...pendingByDay.keys()])].map(d =>
    Math.max(0, daily.get(d) ?? 0) + Math.max(0, pendingByDay.get(d) ?? 0)));
  const barH = (n: number) => (Math.max(0, n) / barTop) * 46;   // 柱子最高 46px，不和折线抢视线
  const x = (day: number) =>
    left + ((day - 1) * (right - left)) / Math.max(1, days - 1);
  const y = (n: number) => bottom - ((n - lo) * (bottom - top)) / (hi - lo);
  const commonDays = paired ? current!.points.filter(p =>
    comparison!.points.some(other => other.day === p.day)).length : option?.commonDays ?? 0;
  const incomplete = paired && series.some((line, i) => line!.points.length < Math.min(
    limit, monthLength(i === 0 ? first : second)));
  function hover(e: React.PointerEvent<SVGSVGElement>) {
    const rect = e.currentTarget.getBoundingClientRect();
    const day = Math.max(
      1,
      Math.min(
        days,
        Math.round(
          ((e.clientX - rect.left - left) / (right - left)) * (days - 1),
        ) + 1,
      ),
    );
    setLastDay(day);
    setFocus({ day, at: { x: e.clientX, y: e.clientY } });
  }
  return (
    <section className="panel trend">
      <header>
        <h2>月度趋势</h2>
        <button className="compare-toggle" aria-pressed={paired} disabled={monthKeys.length < 2}
          onClick={() => { setCustom(!paired); setLastDay(null); setFocus(null); }}>自选月份</button>
      </header>
      {paired ? <div className="compare-controls">
        {([first, second] as const).map((value, i) => <label key={i}>{i ? "对照月份" : "基准月份"}
          <select value={value} onChange={e => {
            const next = e.target.value;
            if (i === 0) { if (next === second) setSecond(first); setFirst(next); }
            else { if (next === first) setFirst(second); setSecond(next); }
            setLastDay(null);
            setFocus(null);
          }}>{monthKeys.map(m => <option key={m} value={m}>{m}</option>)}</select>
        </label>)}
      </div> : <div className="compare-controls"><label>同期对照
        <select
          aria-label="同期对照"
          value={choice}
          onChange={(e) => {
            choose(e.target.value);
            setLastDay(null);
            setFocus(null);
          }}
        >
          {s.options.map((o) => (
            <option key={o.id} value={o.id} disabled={!o.seriesId}>
              {o.label}
              {o.unavailableReason ? " · " + o.unavailableReason : ""}
            </option>
          ))}
        </select></label></div>}
      <div className="legend">
        {series.map(
          (z, i) =>
            z && (
              <span key={i}>
                <i style={{ background: colors[i] }} />
                {z.label}
              </span>
            ),
        )}
        {(daily.size > 0 || pendingByDay.size > 0) && <span className="legend-daily"><i />柱：每天花费</span>}
        {withPending && <span className="legend-pending"><i style={{ borderColor: colors[0] }} />含待入账 {money(pendingTotal)}（未计入）</span>}
      </div>
      <svg
        className="plot"
        ref={ref}
        viewBox={"0 0 " + width + " 230"}
        role="group"
        tabIndex={0}
        aria-label="累计净消费，使用左右方向键逐日读取"
        onPointerMove={hover}
        onPointerDown={hover}
        onPointerLeave={() => setFocus(null)}
        onBlur={() => setFocus(null)}
        onKeyDown={(e) => {
          if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key))
            return;
          e.preventDefault();
          const day =
            e.key === "Home"
              ? 1
              : e.key === "End"
                ? days
                : Math.max(
                    1,
                    Math.min(
                      days,
                      (focus?.day ?? lastDay ?? 0) + (e.key === "ArrowRight" ? 1 : -1),
                    ),
                  );
          const rect = e.currentTarget.getBoundingClientRect();
          setLastDay(day);
          setFocus({ day, at: { x: rect.left + x(day), y: rect.top + 92 } });
        }}
      >
        {[0, 1, 2, 3].map((i) => {
          const n = lo + ((hi - lo) * i) / 3;
          return (
            <g key={i}>
              <line
                x1={left}
                x2={right}
                y1={y(n)}
                y2={y(n)}
                className="gridline"
                stroke="#e6dfd2"
                strokeDasharray="3 4"
              />
              <text x={left - 7} y={y(n) + 4} textAnchor="end">
                {money(n)}
              </text>
            </g>
          );
        })}
        {Array.from({ length: days }, (_, i) => i + 1)
          .filter(
            (d) => d === 1 || d === days || (d - 1) % Math.ceil(days / 7) === 0,
          )
          .map((d) => (
            <text key={d} x={x(d)} y="221" textAnchor="middle">
              {d}日
            </text>
          ))}
        <g className="daily-bars" aria-hidden="true">
          {[...new Set([...daily.keys(), ...[...pendingByDay.keys()].filter(d => d <= cutoffDay)])].sort((a, b) => a - b).map(d => {
            const n = daily.get(d) ?? 0;
            const w = Math.max(3, Math.min(14, ((right - left) / Math.max(1, days)) * 0.5));
            const pend = pendingByDay.get(d) ?? 0;
            return <g key={d}>
              {n > 0 && <rect data-day={d} x={x(d) - w / 2} y={bottom - barH(n)} width={w} height={barH(n)} rx={1.5} className="daily-bar" />}
              {pend > 0 && <rect x={x(d) - w / 2} y={bottom - barH(n) - barH(pend)} width={w} height={barH(pend)} rx={1.5}
                className="daily-bar pending" />}
            </g>;
          })}
        </g>
        {withPending && (
          <path data-series="with-pending" d={linePath(withPending, x, y)} fill="none" stroke={colors[0]}
            strokeWidth={2} strokeDasharray="5 5" strokeOpacity={0.55} strokeLinejoin="round" />
        )}
        {series.map(
          (z, i) =>
            z && (
              <path
                key={i}
                data-series={z.id}
                d={linePath(z, x, y)}
                fill="none"
                stroke={colors[i]}
                strokeWidth={i === 1 ? 2.5 : 3.2}
                strokeLinejoin="round"
              />
            ),
        )}
        {/* 只有一个点时连不成线：画一个小圆点 */}
        {[...series.map((z, i) => [z, colors[i], false] as const), ...(withPending ? [[withPending, colors[0], true] as const] : [])]
          .map(([z, color, dashed], i) => {
            const pts = (z?.points ?? []).filter(p => valid(p.cumulativeCents));
            return pts.length === 1 && <circle key={"dot" + i} data-series={dashed ? "with-pending-dot" : z!.id + "-dot"}
              cx={x(pts[0].day)} cy={y(pts[0].cumulativeCents!)} r={dashed ? 4 : 4.5}
              fill={dashed ? "none" : color} stroke={color} strokeWidth={2} strokeDasharray={dashed ? "2 2" : undefined} />;
          })}
        {focus && (
          <line
            data-guide=""
            x1={x(focus.day)}
            x2={x(focus.day)}
            y1={top}
            y2={bottom}
            className="guide"
            stroke="#a8803a"
            strokeDasharray="4 3"
          />
        )}
      </svg>
      {focus && (
        <Tip at={focus.at}>
          {series.map((z, i) => {
            if (!z) return null;
            const p = z.points.find((p) => p.day === focus.day);
            return (
              <div key={i}>
                {p?.date ?? (paired && focus.day > monthLength(z.sourceMonths[0]) ? z.label + "已结束" : z.label + " · " + focus.day + "日")}　
                <b>{paired && focus.day > monthLength(z.sourceMonths[0]) ? "—" : money(p?.cumulativeCents)}</b>
                {z.id ===
                  s.options.find((o) => o.id === "historical_mean")?.seriesId &&
                p
                  ? "（" + p.sampleCount + "个月）"
                  : ""}
              </div>
            );
          })}
          {daily.has(focus.day) && <div className="tip-daily">当天花费　<b>{money(daily.get(focus.day))}</b></div>}
          {withPending && (() => {
            const p = withPending.points.find(p => p.day === focus.day);
            const today = pendingByDay.get(focus.day);
            return p && valid(p.cumulativeCents) && <div className="tip-pending">含待入账　<b>{money(p.cumulativeCents)}</b>
              {today ? "（当天待入账 " + money(today) + "）" : ""}</div>;
          })()}
        </Tip>
      )}
      <small>
        {paired && (limit < 31 && (first === currentMonth || second === currentMonth) ? "截至 " + cutoffDay + " 日 · " : "按自然月 · ")}共同覆盖 {commonDays} 天
        {!paired && comparison?.sourceMonths.length
          ? " · 对照 " + comparison.sourceMonths.join("、")
          : ""}
      </small>
      {incomplete && <p className="muted">部分日序缺数据，空白处暂无已核实累计值。</p>}
      {!current?.points.some((p) => valid(p.cumulativeCents)) && (
        <p>本月累计数据未提供</p>
      )}
      {days === 1 && current?.points.some((p) => valid(p.cumulativeCents)) && (
        <p>
          仅有第 1 日记录，累计 {money(current?.points[0]?.cumulativeCents)}
          ，尚无折线区段。
        </p>
      )}
      {!comparison && <p>{option?.unavailableReason ?? "同期数据未提供"}</p>}
      <DayBreakdown spending={s} month={paired ? first : currentMonth} cutoff={cutoff}
        day={lastDay ?? (paired ? Math.min(days, monthLength(first)) : null)} monthCoverage={monthCoverage} />
    </section>
  );
}
const categoryLabel = (s: Spending, id: string) => s.categories.find((c) => c.id === id)?.label ?? id;

function DayBreakdown({ spending: s, month, cutoff, day, monthCoverage }: {
  spending: Spending; month: string; cutoff: string; day: number | null; monthCoverage: string;
}) {
  const isReportMonth = month === cutoff.slice(0, 7);
  const days = isReportMonth ? s.dayItems : undefined;
  const fallback = isReportMonth ? days?.at(-1)?.date ?? cutoff : month + "-" + monthLength(month);
  const selected = day ?? Number(fallback.slice(8));
  const ended = selected > monthLength(month);
  const date = month + "-" + String(selected).padStart(2, "0");
  const weekday = ended ? "" : "日一二三四五六"[new Date(date + "T00:00:00Z").getUTCDay()];
  const items = days?.find(d => d.date === date)?.items ?? [];
  const pending = isReportMonth ? s.pendingDays?.find(d => d.date === date)?.items ?? [] : [];
  const incomes = isReportMonth ? s.incomeDays?.find(d => d.date === date)?.items ?? [] : [];
  const total = items.reduce((sum, item) => sum + item.amountCents, 0);
  const knownEmpty = days != null && monthCoverage === "complete" && date <= cutoff;
  return (
    <div className="day-breakdown" aria-live="polite" aria-atomic="true">
      <div className="day-head">
        <b>{ended ? month + " 已结束" : (isReportMonth ? "" : month.slice(0, 4) + " 年 ") + Number(month.slice(5)) + " 月 " + selected + " 日（周" + weekday + "）花在哪"}</b>
        {items.length > 0 && <span>分类净额 {money(total)}</span>}
      </div>
      {!items.length && !pending.length && !incomes.length && <small>{ended ? "该月没有这一日。" : knownEmpty
        ? "这天没有计入的消费" : "这天的消费明细未提供"}</small>}
      {items.slice(0, 5).map((i, n) => (
        <div className="day-row" key={n}>
          <span className="day-merchant" title={i.merchant}>{i.merchant}</span>
          <small>{categoryLabel(s, i.categoryId)}</small>
          <b>{money(i.amountCents)}</b>
        </div>
      ))}
      {items.length > 5 && <small>另有 {items.length - 5} 笔，合计 {money(items.slice(5).reduce((a, i) => a + i.amountCents, 0))}</small>}
      {pending.map((i, n) => (
        <div className="day-row pending" key={"p" + n}>
          <span className="day-merchant" title={i.merchant}>{i.merchant}</span>
          <small className="pending-tag">待入账</small>
          <b>{money(i.amountCents)}</b>
        </div>
      ))}
      {incomes.map((i, n) => (
        <div className="day-row income" key={"i" + n}>
          <span className="day-merchant" title={i.merchant}>{i.merchant}</span>
          <small className="income-tag">收入</small>
          <b>+{money(i.amountCents)}</b>
        </div>
      ))}
    </div>
  );
}

/** 分类展开后的逐笔明细：来自本月 spending.dayItems（含退款冲减），按金额从大到小，全部列出。 */
export type LineItem = { key: string; date: string; merchant: string; categoryId: string; amountCents: number;
  reason?: string; pending?: boolean };

/** 每笔交易的本机标识（契约里没有交易 id）：日期、类别、商户、金额、是否待入账，再加同样几笔里的序号。 */
function keyItems<T extends Omit<LineItem, "key">>(items: T[]): (T & { key: string })[] {
  const seen = new Map<string, number>();
  return items.map(i => {
    const base = [i.date, i.categoryId, i.merchant, i.amountCents, i.pending ? "p" : ""].join("|");
    const n = seen.get(base) ?? 0; seen.set(base, n + 1);
    return { ...i, key: base + "|" + n };
  });
}

function ItemToggle({ item, off, onToggle }: { item: LineItem; off: boolean; onToggle: (key: string) => void }) {
  return <button type="button" className="item-toggle" aria-pressed={off}
    aria-label={(off ? "加回 " : "去掉 ") + item.merchant + " " + money(item.amountCents)}
    title={off ? "加回这一笔" : "这一笔不算进合计和饼图"}
    onClick={e => { e.preventDefault(); e.stopPropagation(); onToggle(item.key); }}>{off ? "加回" : "去掉"}</button>;
}

function CategoryItems({ rows, pending, netCents, labels, hasDetail, excluded, onToggle }: {
  rows: LineItem[]; pending: LineItem[]; netCents: number; labels: Record<string, string>; hasDetail: boolean;
  excluded: Set<string>; onToggle: (key: string) => void;
}) {
  if (!hasDetail && !pending.length) return null;
  rows = [...rows].sort((a, b) => b.amountCents - a.amountCents || b.date.localeCompare(a.date));
  if (!rows.length && !pending.length) return <p className="category-items-note">这个月没有逐笔明细。</p>;
  const total = rows.reduce((sum, r) => sum + r.amountCents, 0);
  const md = (iso: string) => Number(iso.slice(5, 7)) + "/" + Number(iso.slice(8, 10));
  const weekday = (iso: string) => "日一二三四五六"[new Date(iso + "T00:00:00Z").getUTCDay()];
  return (
    <div className="category-items">
      <div className="category-items-head"><span>{rows.length + pending.length} 笔 · 点一笔看详情，“去掉”可不算这一笔</span><span>消费日 · 商户 · 金额</span></div>
      {pending.map(r => {
        const off = excluded.has(r.key);
        return (
          <div className={"category-item pending" + (off ? " off" : "")} key={r.key}>
            <span className="category-item-date">{md(r.date)}</span>
            <span className="category-item-merchant" title={r.merchant}>{r.merchant} <small className="pending-tag">待入账</small></span>
            <b>{money(r.amountCents)}</b>
            <ItemToggle item={r} off={off} onToggle={onToggle} />
          </div>
        );
      })}
      {rows.map(r => {
        const off = excluded.has(r.key);
        return (
          <details className={"category-item-detail" + (off ? " off" : "")} key={r.key}>
            <summary className="category-item">
              <span className="category-item-date">{md(r.date)}</span>
              <span className="category-item-merchant" title={r.merchant}>{r.merchant}</span>
              <b className={r.amountCents < 0 ? "refund" : undefined}>{money(r.amountCents)}</b>
              <ItemToggle item={r} off={off} onToggle={onToggle} />
            </summary>
            <dl className="item-facts">
              <dt>消费日</dt><dd>{r.date}（周{weekday(r.date)}）</dd>
              <dt>商户</dt><dd>{r.merchant}</dd>
              <dt>金额</dt><dd>{money(r.amountCents)}{r.amountCents < 0 ? "（退款或抵扣）" : ""}</dd>
              <dt>类别</dt><dd>{labels[r.categoryId] ?? r.categoryId}</dd>
              {r.reason && <><dt>分类依据</dt><dd>{r.reason === "已入账日常支出" ? "按银行（Plaid）给的类别" : r.reason}</dd></>}
              {off && <><dt>状态</dt><dd>已去掉，不算进上面的合计和饼图（只影响本机显示）</dd></>}
            </dl>
          </details>
        );
      })}
      {rows.length > 0 && total !== netCents && <p className="category-items-note">已入账逐笔合计 {money(total)}，与分类净额不一致，请以分类净额为准。</p>}
    </div>
  );
}

type Arc = { a0: number; a1: number };
const TWEEN_MS = 280;
/** 饼图角度补间：去掉的扇区收拢到中线并淡出，其余扇区平滑地铺开；加回时反过来。减少动态效果时直接跳到结果。 */
function useArcTween(targets: Record<string, Arc>) {
  const [shown, setShown] = useState<Record<string, Arc & { gone?: boolean }>>(targets);
  const current = useRef(shown);
  const key = JSON.stringify(targets);
  useEffect(() => {
    const from = current.current;
    const to: Record<string, Arc & { gone?: boolean }> = { ...targets };
    for (const [id, a] of Object.entries(from)) {
      if (!to[id] && !a.gone) { const m = (a.a0 + a.a1) / 2; to[id] = { a0: m, a1: m, gone: true }; }
    }
    const start: Record<string, Arc> = {};
    for (const [id, a] of Object.entries(to)) {
      start[id] = from[id] && !from[id].gone ? from[id] : { a0: (a.a0 + a.a1) / 2, a1: (a.a0 + a.a1) / 2 };
    }
    const reduce = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    if (reduce || !Object.keys(from).length) { current.current = targets; setShown(targets); return; }
    let raf = 0;
    const t0 = performance.now();
    const step = (now: number) => {
      const t = Math.min(1, (now - t0) / TWEEN_MS), e = 1 - Math.pow(1 - t, 3);
      const frame: Record<string, Arc & { gone?: boolean }> = {};
      for (const [id, a] of Object.entries(to)) {
        frame[id] = { a0: start[id].a0 + (a.a0 - start[id].a0) * e, a1: start[id].a1 + (a.a1 - start[id].a1) * e, gone: a.gone };
      }
      current.current = t < 1 ? frame : targets;
      setShown(current.current);
      if (t < 1) raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return shown;
}

const PENDING_UNKNOWN = "pending_uncategorized";
/** 每个类别固定一种颜色（按类别，不按排序），去掉某一类后其他类别的颜色不变。 */
const CATEGORY_COLORS: Record<string, string> = {
  travel: "#4a7fc1", dining: "#c58b3c", rent: "#8b5e3c", other: "#8e9aa8", shopping: "#c0604a",
  groceries: "#5e9a5c", entertainment: "#d6b03a", transport: "#8f8a3a", gifts: "#e07a6a", subscriptions: "#8a6fc0",
  fitness: "#3fae8c", utilities: "#3a9ea0", phone: "#68a8dc", health: "#c9578a", personal_care: "#d38fc0",
  fees: "#767676", confirmed_uncategorized: "#a89f91", [PENDING_UNKNOWN]: "#b9a27a",
};
const EXTRA_COLORS = ["#6c8fb0", "#b07a5c", "#7fa36c", "#a07cb0", "#c4a05a", "#5aa3b0"];
export function categoryColor(id: string) {
  if (CATEGORY_COLORS[id]) return CATEGORY_COLORS[id];
  let h = 0;
  for (const ch of id) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return EXTRA_COLORS[h % EXTRA_COLORS.length];
}
const EXCLUDE_KEY = "categories-excluded";
const EXCLUDE_ITEMS_KEY = "category-items-excluded";
const CATEGORY_NAMES: Record<string, string> = {
  groceries: "杂货", dining: "餐饮", shopping: "购物", subscriptions: "订阅", rent: "房租", utilities: "水电网络",
  phone: "话费", transport: "交通", health: "医疗", travel: "旅行", entertainment: "娱乐", fitness: "健身",
  personal_care: "个人护理", fees: "银行费用", gifts: "赠予", other: "其他",
};

/** 一段扇形的路径；几乎整圆时画成整圆。 */
function arcPath(a0: number, a1: number) {
  if (a1 - a0 >= 2 * Math.PI - 1e-4) return "M110 10 A100 100 0 1 1 110 210 A100 100 0 1 1 110 10 Z";
  const coord = (a: number) => [110 + 100 * Math.cos(a), 110 + 100 * Math.sin(a)].join(" ");
  return "M110 110 L" + coord(a0) + " A100 100 0 " + (a1 - a0 > Math.PI ? 1 : 0) + " 1 " + coord(a1) + " Z";
}

function pieShare(cents: number, denominator: number) {
  return cents > 0 && cents * 1000 < denominator ? "<0.1%" : percent(cents, denominator);
}

export function Categories({
  spending: base,
  month,
  showBars = true,
}: {
  spending: Spending;
  month: Total;
  showBars?: boolean;
}) {
  const [tip, setTip] = useState<{ label: string; color: string; at: Anchor } | null>(null);
  // 选择月份：默认报告月；往月用 spending.monthCategories（旧数据没有该字段时不显示选择）
  const [sel, setSel] = useState("");
  const months = base.monthCategories ?? [];
  const picked = months.find(m => m.month === sel);
  const s: Spending = picked ? { ...base, categories: picked.categories, pieDenominatorCents: picked.pieDenominatorCents,
    negativeCategoryNetCents: picked.negativeCategoryNetCents, dayItems: picked.dayItems } : base;
  const monthName = (m: string) => m.slice(0, 4) + " 年 " + Number(m.slice(5)) + " 月";
  const labels: Record<string, string> = { ...CATEGORY_NAMES,
    ...Object.fromEntries([...base.categories, ...months.flatMap(m => m.categories)].map(c => [c.id, c.label])) };
  // 本月默认把待入账按银行给的类别加进来（不改正式合计，只影响这块的显示）；可关掉
  const [withPending, setWithPending] = useState(true);
  const pendingItems = keyItems(picked ? [] : (base.pendingDays ?? []).flatMap(d => d.items.map(i => ({ ...i, date: d.date,
    categoryId: i.categoryId || PENDING_UNKNOWN, pending: true }))));
  const postedItems = keyItems((s.dayItems ?? []).flatMap(d => d.items.map(i => ({ ...i, date: d.date }))));
  const usePending = withPending && pendingItems.length > 0;
  const pendingBy = new Map<string, number>();
  if (usePending) for (const i of pendingItems) pendingBy.set(i.categoryId, (pendingBy.get(i.categoryId) ?? 0) + i.amountCents);
  const pendingTotal = [...pendingBy.values()].reduce((a, b) => a + b, 0);
  // 可以去掉某一笔（只影响显示，记在本机浏览器）：按类别扣掉这些笔
  const [excludedItems, setExcludedItems] = useState<string[]>([]);
  useEffect(() => { try { const v = JSON.parse(localStorage.getItem(EXCLUDE_ITEMS_KEY) || "[]"); if (Array.isArray(v)) setExcludedItems(v); } catch { /* 可选 */ } }, []);
  const saveItems = (next: string[]) => { try {
    if (next.length) localStorage.setItem(EXCLUDE_ITEMS_KEY, JSON.stringify(next.slice(-300))); else localStorage.removeItem(EXCLUDE_ITEMS_KEY);
  } catch { /* 隐私模式 */ } };
  const toggleItem = (key: string) => setExcludedItems(prev => {
    const next = prev.includes(key) ? prev.filter(x => x !== key) : [...prev, key];
    saveItems(next);
    return next;
  });
  const offItems = new Set(excludedItems);
  const offList = [...postedItems, ...(usePending ? pendingItems : [])].filter(i => offItems.has(i.key));
  const itemOutBy = new Map<string, number>();
  for (const i of offList) itemOutBy.set(i.categoryId, (itemOutBy.get(i.categoryId) ?? 0) + i.amountCents);
  type Row = Spending["categories"][number] & { pendingCents: number; itemOutCents: number };
  const merged: Row[] = s.categories.map(c => ({ ...c, pendingCents: pendingBy.get(c.id) ?? 0, itemOutCents: itemOutBy.get(c.id) ?? 0,
    netCents: c.netCents + (pendingBy.get(c.id) ?? 0) - (itemOutBy.get(c.id) ?? 0) }));
  for (const [id, cents] of pendingBy) if (!merged.some(c => c.id === id))
    merged.push({ id, label: id === PENDING_UNKNOWN ? "待入账·类别未定" : labels[id] ?? id, breakdown: [], pendingCents: cents,
      itemOutCents: itemOutBy.get(id) ?? 0, netCents: cents - (itemOutBy.get(id) ?? 0) } as Row);
  merged.sort((a, b) => b.netCents - a.netCents);
  // 可以去掉某几类再看合计（只影响显示，记在本机浏览器）
  const [excluded, setExcluded] = useState<string[]>([]);
  useEffect(() => { try { const v = JSON.parse(localStorage.getItem(EXCLUDE_KEY) || "[]"); if (Array.isArray(v)) setExcluded(v); } catch { /* 可选 */ } }, []);
  const toggle = (id: string) => setExcluded(prev => {
    const next = prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id];
    try { localStorage.setItem(EXCLUDE_KEY, JSON.stringify(next)); } catch { /* 隐私模式 */ }
    return next;
  });
  const out = merged.filter(c => excluded.includes(c.id));
  const catOutSum = out.reduce((a, c) => a + c.netCents + c.itemOutCents, 0);   // 整类去掉：按这一类原本的金额
  const active = merged.filter(c => !excluded.includes(c.id));
  const offShown = offList.filter(i => !excluded.includes(i.categoryId));      // 整类已去掉的，不再单列
  const itemOutSum = offShown.reduce((a, i) => a + i.amountCents, 0);
  const outSum = catOutSum + itemOutSum;
  const adjusted = usePending || out.length > 0 || offShown.length > 0;
  const slices = active.filter((c) => c.netCents > 0);
  const den = adjusted ? slices.reduce((a, c) => a + c.netCents, 0) : s.pieDenominatorCents;
  const drawable =
    den != null &&
    den > 0 &&
    slices.reduce((a, c) => a + c.netCents, 0) === den;
  const counted = picked ? s.categories.reduce((a, c) => a + c.netCents, 0) : month.personalNetCents;
  // 月初银行还没有本月数据时已入账为 null：按 0 计，合计只含待入账（往月仍显示“未提供”）
  const noPosted = !picked && counted == null;
  const spent = counted == null ? (noPosted && usePending ? pendingTotal - outSum : null) : counted + pendingTotal - outSum;
  // 显示用角度：很小的扇区至少 4°，保证看得到、点得到；占比与金额仍按真实数值
  const MIN = (4 * Math.PI) / 180;
  const share = slices.map((c) => (den ? (2 * Math.PI * c.netCents) / den : 0));
  const small = share.map((a) => slices.length > 1 && a < MIN);
  const bigTotal = share.reduce((sum, a, i) => sum + (small[i] ? 0 : a), 0);
  const budget = 2 * Math.PI - MIN * small.filter(Boolean).length;
  const shown = share.map((a, i) => (small[i] ? MIN : bigTotal > 0 ? (a * budget) / bigTotal : a));
  const enlarged = small.some(Boolean);
  const targets: Record<string, Arc> = {};
  { let a = -Math.PI / 2; slices.forEach((c, i) => { targets[c.id] = { a0: a, a1: a + shown[i] }; a += shown[i]; }); }
  const arcs = useArcTween(drawable ? targets : {});
  const fading = Object.entries(arcs).filter(([id, a]) => a.gone && a.a1 - a.a0 > 0.002 && !targets[id]);
  return (
    <section className="panel categories">
      <header>
        <h2>{picked ? monthName(picked.month) : "本月"}消费分类</h2>
        {months.length > 0 && <select aria-label="分类月份" value={sel} onChange={e => { setSel(e.target.value); setTip(null); }}>
          <option value="">本月</option>
          {[...months].reverse().map(m => <option key={m.month} value={m.month}>{monthName(m.month)}{m.coverage === "partial" ? "（部分覆盖）" : ""}</option>)}
        </select>}
      </header>
      <div className="month-spent">
        <span>{picked ? monthName(picked.month) + "分类合计" : "本月目前花了"}</span>
        <strong>{money(spent ?? undefined)}</strong>
        <small>
          {picked ? "分类合计" : "已入账"} {noPosted ? "银行还没有本月数据" : money(counted ?? undefined)}
          {usePending && <> + <em className="pending-word">待入账 {money(pendingTotal)}</em></>}
          {out.length > 0 && <> − 去掉 {out.map(c => c.label).join("、")} {money(catOutSum)}</>}
          {offShown.length > 0 && <> − 去掉 {offShown.length} 笔 {money(itemOutSum)}</>}
        </small>
        <span className="month-spent-tools">
          {!picked && pendingItems.length > 0 && <label><input type="checkbox" checked={withPending}
            onChange={e => setWithPending(e.target.checked)} /> 含待入账</label>}
          {(out.length > 0 || offList.length > 0) && <button type="button" className="secondary" onClick={() => {
            setExcluded([]); try { localStorage.removeItem(EXCLUDE_KEY); } catch { /* 忽略 */ }
            const shownKeys = new Set(offList.map(i => i.key));
            setExcludedItems(prev => { const next = prev.filter(k => !shownKeys.has(k)); saveItems(next); return next; });
          }}>全部加回</button>}
        </span>
      </div>
      <div className="pie-readout">移入或轻触扇区查看类别、金额和占比；点类别右边的“去掉”可以不算这一类，展开类别也可以只去掉其中某一笔</div>
      {tip && <Tip at={tip.at}><span className="tip-row"><i className="swatch" aria-hidden="true" style={{ background: tip.color }} />{tip.label}</span></Tip>}
      <div className="category-layout">
        <div className="category-grid">
          <div className="pie-figure">
            {drawable ? (
              <svg
                role="group"
                aria-label="正分类消费实心饼图"
                viewBox="0 0 220 220"
                className="pie"
                onPointerLeave={() => setTip(null)}
              >
                {fading.map(([id, a]) => (
                  <path key={"gone-" + id} d={arcPath(a.a0, a.a1)} fill={categoryColor(id)} className="slice-gone"
                    style={{ opacity: Math.min(1, (a.a1 - a.a0) / Math.max(0.01, MIN * 3)) }} aria-hidden="true" />
                ))}
                {slices.map((c) => {
                  const arc = arcs[c.id] ?? targets[c.id];
                  const path = arcPath(arc.a0, arc.a1);
                  const label =
                    c.label +
                    "　" +
                    money(c.netCents) +
                    "　" +
                    pieShare(c.netCents, den);
                  const color = categoryColor(c.id);
                  const show = (e: React.PointerEvent) => setTip({ label, color, at: { x: e.clientX, y: e.clientY } });
                  const focusShow = (e: React.FocusEvent<SVGPathElement>) => {
                    const r = e.currentTarget.getBoundingClientRect();
                    setTip({ label, color, at: { x: r.left + r.width / 2, y: r.top + r.height / 2 } });
                  };
                  return (
                    <g key={c.id} className={tip?.label === label ? "lifted" : ""}>
                    <path d={path} fill={color} className="slice-base" onPointerEnter={show} />
                    <path className="slice-face"
                      tabIndex={0}
                      aria-label={label}
                      d={path}
                      fill={color}
                      strokeWidth="1.5"
                      onPointerEnter={show}
                      onPointerMove={show}
                      onPointerDown={show}
                      onFocus={focusShow}
                      onBlur={() => setTip(null)}
                    /></g>
                  );
                })}
              </svg>
            ) : (
              <p>{den === 0 ? "正分类合计为零" : "分类数据待核实"}</p>
            )}
            {drawable && enlarged && <small className="pie-note">小扇区已放大，占比按实际金额计算。</small>}
          </div>
          <div className="category-list">
            {merged.map((c) => {
              const off = excluded.includes(c.id);
              return (
              <details key={c.id} className={off ? "excluded" : undefined}>
                <summary>
                  <span>
                    {c.netCents > 0 && !off && (
                      <i
                        aria-hidden="true"
                        className="swatch"
                        style={{
                          background: categoryColor(c.id),
                        }}
                      />
                    )}
                    {c.label}
                  </span>
                  <strong>{money(c.netCents)}</strong>
                  <button type="button" className="category-toggle" aria-pressed={off}
                    aria-label={(off ? "加回" : "去掉") + c.label}
                    onClick={e => { e.preventDefault(); e.stopPropagation(); toggle(c.id); }}>{off ? "加回" : "去掉"}</button>
                </summary>
                <small>
                  {off ? "已去掉，不算进上面的合计和饼图"
                    : c.netCents < 0
                    ? "净退款，单列"
                    : drawable
                      ? "占图中支出 " + pieShare(c.netCents, den!)
                      : "占比未提供"}
                  {c.pendingCents !== 0 && <> · <em className="pending-word">含待入账 {money(c.pendingCents)}</em></>}
                  {c.itemOutCents !== 0 && !off && <> · 已去掉 {offList.filter(i => i.categoryId === c.id).length} 笔 {money(c.itemOutCents)}</>}
                </small>
                <CategoryItems rows={postedItems.filter(i => i.categoryId === c.id)} hasDetail={!!s.dayItems}
                  pending={usePending ? pendingItems.filter(i => i.categoryId === c.id) : []}
                  netCents={c.netCents + c.itemOutCents - c.pendingCents} labels={labels} excluded={offItems} onToggle={toggleItem} />
              </details>
              );
            })}
          </div>
        </div>
      </div>
      <div className="breakdowns">
        {s.categories.filter(c => c.breakdown.length > 0).map(c => {
          const complete = c.netCents > 0 && c.breakdown.every(b => b.netCents >= 0) &&
            c.breakdown.reduce((sum,b) => sum + b.netCents, 0) === c.netCents;
          return <div key={c.id} className="breakdown">
            <h3>{c.label}构成</h3>
            {showBars && complete && <div className="stack" aria-hidden="true">{c.breakdown.map((b,i) =>
              <i key={i} style={{flexGrow:b.netCents,background:colors[i % colors.length]}} />)}</div>}
            {c.breakdown.map((b,i) => <div className="row" key={i}>
              <span><i className="swatch" style={{background:colors[i % colors.length]}}/>{b.label}</span>
              <span>{money(b.netCents)}{c.netCents > 0 && " · " + percent(b.netCents,c.netCents)}</span>
            </div>)}
          </div>;
        })}
      </div>
      <div className="reconcile">
        <span>
          饼图分母 <b>{money(den)}</b>
        </span>
        <span>
          净负分类 <b>{money(s.negativeCategoryNetCents)}</b>
        </span>
        {picked ? <span>
          分类合计 <b>{money(s.categories.reduce((sum, c) => sum + c.netCents, 0))}</b>
        </span> : <>
        <span>
          Zelle 抵扣 <b>{money(month.zelleSplitCents)}</b>
        </span>
        <span>
          个人净消费 <b>{money(month.personalNetCents)}</b>
        </span>
        </>}
      </div>

    </section>
  );
}

/** 本月收支：收入和消费放在同一把尺子上比，结余放大写在最上面。收入只是展示，不计入任何消费合计。
 *  本月没有已入账收入时不显示。 */
export function CashFlow({ spending: s, month, cutoff }: { spending: Spending; month: Total; cutoff: string }) {
  const monthKey = cutoff.slice(0, 7);
  const days = (s.incomeDays ?? []).filter(d => d.date.startsWith(monthKey + "-"));
  const income = days.reduce((a, d) => a + d.totalCents, 0);
  if (!income) return null;
  const spent = month.personalNetCents ?? null;
  const pending = (s.pendingDays ?? []).filter(d => d.date.startsWith(monthKey + "-") && d.date <= cutoff)
    .reduce((a, d) => a + d.totalCents, 0);
  const posted = Math.max(0, spent ?? 0);
  const scale = Math.max(income, posted + Math.max(0, pending), 1);
  const pct = (n: number) => (Math.max(0, n) / scale) * 100 + "%";
  const left = spent == null ? null : income - spent;
  const leftWithPending = left == null ? null : left - pending;
  const rate = left == null ? null : Math.round((left / income) * 100);
  const md = (iso: string) => Number(iso.slice(5, 7)) + "/" + Number(iso.slice(8, 10));
  const items = days.flatMap(d => d.items.map(i => ({ ...i, date: d.date })));
  return (
    <section className="panel cashflow" aria-label="本月收支">
      <header><h2>本月收支</h2><small className="muted">截至 {md(cutoff)}</small></header>
      <div className="cashflow-head">
        <span>结余</span>
        <strong className={left == null ? undefined : left >= 0 ? "income-word" : "deficit-word"}>{money(left ?? undefined)}</strong>
        {rate != null && <small>{left! >= 0 ? `存下了收入的 ${rate}%` : `支出超过收入 ${money(-left!)}`}
          {pending > 0 && leftWithPending != null && <> · 算上待入账 <em className="pending-word">{money(leftWithPending)}</em></>}</small>}
      </div>
      <div className="cashflow-bars">
        <div className="cashflow-row">
          <span>收入</span>
          <div className="cashflow-track"><i className="cashflow-bar income" style={{ width: pct(income) }} /></div>
          <b className="income-word">{money(income)}</b>
        </div>
        <div className="cashflow-row">
          <span>支出</span>
          <div className="cashflow-track">
            <i className="cashflow-bar spend" style={{ width: pct(posted) }} />
            {pending > 0 && <i className="cashflow-bar pending" style={{ width: pct(pending) }} title={"待入账 " + money(pending)} />}
          </div>
          <b>{money(spent ?? undefined)}{pending > 0 && <small className="pending-word"> +{money(pending)}</small>}</b>
        </div>
      </div>
      {pending > 0 && <p className="cashflow-note">虚线是还没入账的 {money(pending)}，入账后算进支出。</p>}
      <ul className="cashflow-items" aria-label="本月收入明细">
        {items.map((i, n) => (
          <li key={n}><span className="cashflow-date">{md(i.date)}</span><span className="cashflow-source" title={i.merchant}>{i.merchant}</span>
            <b className="income-word">+{money(i.amountCents)}</b></li>
        ))}
      </ul>
      <p className="cashflow-note">收入不含本人互转、退款和朋友转来的分摊；支出是本月个人净消费。</p>
    </section>
  );
}
