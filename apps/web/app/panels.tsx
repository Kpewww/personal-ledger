"use client";
import { useId, useState } from "react";
import {
  api,
  post,
  money,
  moneyRound,
  whenShort,
  period,
  percent,
  coverage,
  stamp,
  type Report,
  type Dashboard,
  type Subs,
  type Total,
  type Answer,

} from "../lib/data";
import { reportPeriod } from "../lib/report-period";
import { balanceRows, balanceStatus } from "../lib/balances";
import { Trend, Categories } from "./charts";
import { SpendCard } from "./spend-card";
import { AlertList, BlogBrief, BlogBody } from "./report-blog";
import { Subscriptions } from "./subscriptions";
function LargestCategory({ d }: { d: Dashboard }) {
  const [range, setRange] = useState<"month" | "week" | "year">("month");
  const data = range === "month" ? { ...d.spending, ...d.month } : d.categoryPeriods?.[range];
  const dates = data?.period ?? (range === "week" ? d.week.period : {
    from: d.cutoff.slice(0, 4) + "-01-01", through: d.cutoff,
  });
  const positive = data?.categories.filter(c => c.netCents > 0) ?? [];
  const largest = Math.max(0, ...positive.map(c => c.netCents));
  const names = positive.filter(c => c.netCents === largest).map(c => c.label);
  const den = data?.pieDenominatorCents;
  // 部分覆盖也给出最大类别（附提示）；只有完全没有数据或分母对不上时才显示“资料不足”
  const partial = data?.coverage === "partial";
  const verified = (data?.coverage === "complete" || partial) && den != null &&
    positive.reduce((sum,c) => sum + c.netCents, 0) === den;
  return <article className="leader">
    <label>最大消费类别<select aria-label="最大消费类别期间" value={range}
      onChange={e => setRange(e.target.value as typeof range)}>
      <option value="week">近七日</option><option value="month">本月</option><option value="year">本年</option>
    </select></label>
    <strong>{verified && largest ? names.join("、") : verified ? "暂无支出" : "资料不足"}</strong>
    {verified && largest > 0 && den != null && <span>{money(largest)} · 占正分类 {percent(largest, den)}</span>}
    <small>{period(dates)}</small>
    {verified && partial && <small className="partial-note">部分覆盖：有银行的数据还没更新到最后一天，排名可能变化</small>}
    {verified && den != null && positive.length > 1 && <details className="runners-up" open>
      <summary>第二、第三</summary>
      {[...positive].sort((a, b) => b.netCents - a.netCents).filter(c => !names.includes(c.label)).slice(0, 2).map((c, i) =>
        <div className="balance-row" key={c.id}><span>{i + 2}. {c.label}</span><b>{money(c.netCents)} · {percent(c.netCents, den)}</b></div>)}
    </details>}
  </article>;
}
type BalanceProps = { d: Dashboard; syncingId?: string; readFailed?: boolean };

function BalanceCard({ d, creditOnly = false, syncingId, readFailed }: BalanceProps & { creditOnly?: boolean }) {
  const rows = balanceRows(d.connections, creditOnly);
  const status = balanceStatus(d, creditOnly, syncingId, readFailed);
  const title = creditOnly ? "未还信用卡" : "已连接净资产";
  const row = (a: typeof rows[number], i: number) => {
    const n = a.positionCents;
    const owed = creditOnly && n != null ? money(Math.max(0, -n)) : money(n);
    const value = creditOnly && a.creditLimitCents ? <>{owed}<i className="limit"> / {moneyRound(a.creditLimitCents)}</i></> : owed;
    return <div className="balance-row" key={i}>
      <span title={a.institution + " · " + a.label}>{a.label}</span><b>{value}</b>
      {creditOnly && n != null && n > 0 && <small>溢缴 {money(n)}</small>}
    </div>;
  };
  return <article className="balance-card">
    <header><span>{title}</span><small className={"fresh " + status.tone}
      title={"余额数据截至报告日 " + d.cutoff + " 的状态"}>{status.label}</small></header>
    <strong>{money(creditOnly ? d.outstandingCreditCardCents : d.netWorthCents)}</strong>
    {creditOnly ? <div className="balance-list">{rows.slice(0, 2).map(row)}
      {rows.length > 2 && <details><summary>其余 {rows.length - 2} 个账户</summary>{rows.slice(2).map(row)}</details>}
      {!rows.length && <small>暂无账户明细</small>}
    </div> : <div className="balance-list networth-list">
      {rows.map(row)}
      {!!d.pendingCashChargesCents && <div className="balance-row pending-line"><span>支票/储蓄待入账</span><b>{money(-d.pendingCashChargesCents)}</b></div>}
      {!!d.pendingCardChargesCents && <div className="balance-row pending-line"><span>信用卡待入账</span><b>{money(-d.pendingCardChargesCents)}</b></div>}
      {!rows.length && <small>暂无账户明细</small>}
      {rows.length > 0 && <div className="balance-row networth-total"><span>合计</span><b>{money(d.netWorthCents)}</b></div>}
    </div>}
    {!creditOnly && d.comparableNetWorthChangeCents != null && <small>同期变化 {money(d.comparableNetWorthChangeCents)}</small>}
  </article>;
}
export function Metrics({ d, syncingId, readFailed }: BalanceProps) {
  return (
    <>
      <div className="metrics">
        <SpendCard d={d} />
        <LargestCategory d={d} />
        <BalanceCard d={d} creditOnly syncingId={syncingId} readFailed={readFailed} />
        <BalanceCard d={d} syncingId={syncingId} readFailed={readFailed} />
      </div>
      <details className="plain">
        <summary>查看总额构成</summary>
        {[d.week, d.month].map((t, i) => (
          <p key={i}>
            {i ? "本月" : "近 7 日"} · <Totals t={t} />
          </p>
        ))}
        <p>
          已连接资产 {money(d.assetsCents)} · 负债 {money(d.liabilitiesCents)}
        </p>
      </details>
    </>
  );
}
function Totals({ t }: { t: Total }) {
  return (
    <>
      分类净额 {money(t.categoryNetCents)} − Zelle 分摊{" "}
      {money(t.zelleSplitCents)} = 个人净消费 {money(t.personalNetCents)}
    </>
  );
}
export function Upcoming({ s }: { s: Subs }) {
  const month = s.asOf.slice(0, 7);
  const due = [...s.monthly.filter(x => x.settled === false),
    ...s.annual.filter(x => x.settled === false && x.nextDueOn?.startsWith(month))];
  return <section className="panel"><header><h2>本月未结算订阅</h2><a href="#subscriptions">查看全部</a></header>
    {due.length ? due.map((x,i) => <div className="row" key={x.key ?? i}><span>{x.name}{x.nextDueOn && x.nextDueOn > s.asOf ? ` · ${x.nextDueOn.slice(5).replace("-", "/")} 扣款` : ""}</span><b>{money(x.amountCents)}</b></div>)
      : <p>暂无已确认在本月待结算的订阅。</p>}
  </section>;
}

const issueLabels: Record<Dashboard["issues"][number]["kind"], string> = {
  pending: "待入账", refund_unmatched: "退款待匹配", excluded: "已排除",
  ownership: "归属待核实", classification: "分类待核实", coverage: "覆盖范围",
  balance: "余额待核实", revision: "数据修订",
};
/** 待入账：银行还没正式入账的交易。正常现象，入账后自动计入；和需要判断的待核实事项分开显示。 */
export function Pending({ d }: { d: Dashboard }) {
  const pending = d.issues.filter(i => i.kind === "pending");
  if (!pending.length) return null;
  const total = pending.reduce((a, i) => a + (i.amountCents ?? 0), 0);
  // 新的在前：有时间点按时间点，否则按日期
  const when = (i: typeof pending[number]) => {
    const t = i.occurredAt ? Date.parse(i.occurredAt) : NaN;
    return Number.isNaN(t) ? (i.occurredOn ?? "") : new Date(t).toISOString();
  };
  const sorted = [...pending].sort((a, b) => when(b).localeCompare(when(a)));
  return (
    <section className="panel pending-panel">
      <header><h2>待入账</h2><strong>{money(total)}</strong></header>
      <p className="muted">银行还没正式入账的 {pending.length} 笔，入账后自动计入，现在不计入消费。不用处理。</p>
      {sorted.map((item, i) => <div className="pending-row" key={i}>
        <time dateTime={item.occurredAt ?? item.occurredOn}>{whenShort(item.occurredOn, item.occurredAt)}</time>
        <span title={item.text}>{item.text.replace(/，尚无已入账记录。$/, "")}</span>
        <b>{money(item.amountCents)}</b>
      </div>)}
    </section>
  );
}
export function Issues({ d }: { d: Dashboard }) {
  const rest = d.issues.filter(i => i.kind !== "pending");
  return (
    <section className="panel">
      <h2>待核实事项</h2>
      {rest.length > 0 && <p>这里列出需要你判断的记录，例如找不到原消费的退款、类别不明的商户。每项注明是否计入消费。</p>}
      {rest.length ? (
        rest.map((item, i) => (
          <div className="issue" key={i}>
            <small className="issue-kind">{issueLabels[item.kind]}</small>
            <p>{item.text}</p>
            <small>
              {money(item.amountCents)} ·{" "}
              {item.includedInSpending ? "已计入" : "未计入"} · 当前影响{" "}
              {money(item.currentImpactCents)}
            </small>
          </div>
        ))
      ) : (
        <p>暂无待核实事项</p>
      )}
    </section>
  );
}
export function Brief({ r }: { r: Report }) {
  if (r.brief) return <BlogBrief r={r} />;
  const weekly = r.header.kind === "weekly";
  const total = weekly ? r.dashboard.week : r.dashboard.month;
  return <article className="panel brief">
    <header><h2>{weekly ? "个人资产周报" : "个人资产月报"}</h2><small>已验收 · 修订 {r.header.revision}</small></header>
    <div className="brief-amount"><span>{weekly ? "本周消费" : "本月消费"}</span>
      <span className="brief-dates">{reportPeriod(total.period)}</span><strong>{money(total.personalNetCents)}</strong>
      <small>已扣除 Zelle 分摊 {money(total.zelleSplitCents)} · {coverage(total.coverage)}</small></div>
    {r.highlights.length > 0 && <><h3>{weekly ? "本周重点" : "本月重点"}</h3><ul>{r.highlights.map((h,i) => <li key={i}>{h}</li>)}</ul></>}
    <div className="row"><span>未还信用卡</span><b>{money(r.dashboard.outstandingCreditCardCents)}</b></div>
    <div className="row"><span>已连接净资产</span><b>{money(r.dashboard.netWorthCents)}</b></div>
    {r.extraSections.map(x => <div key={x.kind} className="row"><span>{x.kind === "annual" ? "年度" : "半年"}个人消费</span><b>{money(x.totals.personalNetCents)}</b></div>)}
    <a className="brief-detail" href={"#reports/" + encodeURIComponent(r.header.id)}>查看详细报告 →</a>
  </article>;
}
export function Frozen({ r }: { r: Report }) {
  return (
    <>
      {r.alerts && <section className="panel">
        <h2>可疑支付提示</h2>
        <p>只作提醒，不改变任何金额；请逐条确认是不是本人消费。</p>
        <AlertList alerts={r.alerts} kind={r.header.kind} />
      </section>}
      {r.brief && <article className="panel brief blog">
        <BlogBody brief={r.brief} alerts={[]} />
      </article>}
      <h2>{r.header.kind === "weekly" ? "本周重点" : "本月重点"}</h2>
      {r.highlights.map((h, i) => (
        <p key={i}>{h}</p>
      ))}
      <Metrics d={r.dashboard} />
      <Trend spending={r.dashboard.spending} cutoff={r.dashboard.cutoff} monthCoverage={r.dashboard.month.coverage} />
      <Categories showBars={false} spending={r.dashboard.spending} month={r.dashboard.month} />
      <Subscriptions s={r.subscriptions} />
      <Pending d={r.dashboard} />
      <Issues d={r.dashboard} />
      {r.extraSections.map((s, i) => (
        <section key={i} className="panel">
          <h2>{s.kind === "annual" ? "年度总结" : "半年总结"}</h2>
          <p>
            {period(s.totals.period)} · {coverage(s.totals.coverage)}
          </p>
          <p>
            <Totals t={s.totals} />
          </p>
          {s.categories.map((c) => (
            <p className="row" key={c.id}>
              {c.label}
              <b>{money(c.netCents)}</b>
            </p>
          ))}
          <p>净资产变化 {money(s.comparableNetWorthChangeCents)}</p>
          {s.notes.map((n, i) => (
            <p key={i}>{n}</p>
          ))}
        </section>
      ))}
    </>
  );
}
const statuses: Record<string, string> = {
  ready: "可用",
  partial: "部分覆盖",
  syncing: "同步中",
  stale: "数据较旧",
  reauth_required: "需要重新授权",
  failed: "同步失败",
  unavailable: "暂不可用",
};
export function Accounts({ d, onSync, busy, readFailed, syncingId }: BalanceProps & {
  onSync: (id: string) => void;
  busy: boolean;
}) {
  const id = useId();
  const [pointing, hover] = useState(false);
  const [pinned, pin] = useState(false);
  const [focused, focus] = useState(false);
  const [dismissed, dismiss] = useState(false);
  const open = !dismissed && (pointing || pinned || focused);
  const { connections } = d;
  const status = balanceStatus(d, false, syncingId, readFailed);
  return (
    <footer className="account-foot"
      onPointerEnter={e => { if (e.pointerType === "mouse") { hover(true); dismiss(false); } }}
      onPointerLeave={() => hover(false)}
      onFocusCapture={e => { if (!e.currentTarget.contains(e.relatedTarget)) { focus(true); dismiss(false); } }}
      onBlurCapture={e => { if (!e.currentTarget.contains(e.relatedTarget)) { focus(false); pin(false); } }}
      onKeyDown={e => { if (e.key === "Escape") { e.currentTarget.querySelector("button")?.focus(); dismiss(true); pin(false); } }}>
      <button className="account-state" aria-controls={id} aria-expanded={open}
        onClick={() => { pin(!pinned); dismiss(pinned); }}>
        账户与更新时间 <span className={"fresh " + status.tone}>{status.label}</span></button>
      <div id={id} hidden={!open} className="account-body">
      {connections.length === 0 && <p>暂无已连接账户</p>}
      {connections.map((c) => (
        <section className="account-institution" key={c.id}>
          <header>
            {c.institution}
            <span>{statuses[c.status] ?? c.status}</span>
          </header>
          <p>流水覆盖　{c.coverage ? period(c.coverage) : "未提供"}</p>
          <p>银行交易更新　{stamp(c.transactionSourceUpdatedAt)}</p>
          <p>App 上次成功读取　{stamp(c.appLastSuccessfulReadAt)}</p>
          {c.accounts.map((a, i) => (
            <div className="row" key={i}>
              <span>
                {a.label}
                <small>余额时间 {stamp(a.balanceAsOf)}</small>
              </span>
              <b>{money(a.positionCents)}</b>
            </div>
          ))}
          {c.canRequestUpdate ? (
            <button disabled={busy} onClick={() => onSync(c.id)}>
              向银行请求更新
            </button>
          ) : (
            <small>此连接不支持按需更新</small>
          )}
        </section>
      ))}
      </div>
    </footer>
  );
}
function AnswerText({ a }: { a: Answer }) {
  return (
    <article>
      <h3>{a.question}</h3>
      <p>{a.answer}</p>
      <small>
        {period(a.period)} · {a.version} ·{" "}
        {a.origin === "chatgpt" ? "ChatGPT" : "App"}
      </small>
      <details>
        <summary>查看数字依据</summary>
        {a.evidence.map((e, i) => (
          <p key={i}>
            {e.label}　{money(e.valueCents)}
            <small>
              {period(e.period)} · {e.field}
            </small>
          </p>
        ))}
      </details>
    </article>
  );
}
export function Ask({ d, reportId }: { d: Dashboard; reportId?: string }) {
  const [q, question] = useState(
    d.sourceMode === "demo" ? "为什么分类图比本月净消费高？" : "",
  );
  const [answer, setAnswer] = useState<Answer | null>(null),
    [saved, setSaved] = useState<Answer[] | null>(null);
  const [busy, setBusy] = useState(false),
    [notice, say] = useState("");
  async function run(fn: () => Promise<void>) {
    setBusy(true);
    say("");
    try {
      await fn();
    } catch (e) {
      say(e instanceof Error ? e.message : "操作失败");
    } finally {
      setBusy(false);
    }
  }
  const history = async () =>
    setSaved((await api<{ analyses: Answer[] }>("/analyses")).analyses);
  return (
    <section className="panel">
      <h2>问这份账</h2>
      <small>
        发送问题和当前版本，由服务端读取相关汇总。
        {d.sourceMode === "demo" ? "当前提供合成示例回答。" : ""}
      </small>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void run(async () => {
            setAnswer(null);
            setAnswer(
              await post<Answer>("/analysis/ask", {
                question: q.trim(),
                version: d.version,
                ...(reportId ? { reportId } : {}),
              }),
            );
          });
        }}
      >
        <label>
          你的问题
          <textarea
            value={q}
            maxLength={2000}
            onChange={(e) => question(e.target.value)}
          />
        </label>
        <button disabled={busy || !q.trim()}>提问</button>
      </form>
      {answer && (
        <>
          <AnswerText a={answer} />
          <button
            disabled={busy || !!saved?.some((a) => a.id === answer.id)}
            onClick={() =>
              run(async () => {
                await post("/analyses", { answerId: answer.id });
                await history();
                say("已保存");
              })
            }
          >
            保存分析
          </button>
        </>
      )}
      <button disabled={busy} onClick={() => run(history)}>
        查看已存分析
      </button>
      <div role="status">{notice}</div>
      {saved?.map((a) => (
        <div key={a.id}>
          <AnswerText a={a} />
          <button
            disabled={busy}
            onClick={() => {
              if (window.confirm("删除这条已存分析？"))
                void run(async () => {
                  await api("/analyses/" + encodeURIComponent(a.id), {
                    method: "DELETE",
                  });
                  await history();
                });
            }}
          >
            删除这条分析
          </button>
        </div>
      ))}
      {saved?.length === 0 && <p>暂无已存分析</p>}
    </section>
  );
}
