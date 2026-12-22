"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, post, type Alert, type Report, type ReportBrief, type ReportJob } from "../lib/data";
import { reportPeriod } from "../lib/report-period";

const alertLabels: Record<Alert["kind"], string> = {
  large_charge: "大额支付",
  duplicate_charge: "疑似重复扣款",
  new_merchant_large: "新商户大额",
  subscription_price_change: "扣款金额变化",
  refund_unmatched: "退款未配对",
  category_spike: "类别异常",
};

/** 把金额、百分比、笔数这些重点数字加粗高亮（文稿里的数字都由服务端从账本填入）。 */
const NUMBER = /([-−]?\$[\d,]+(?:\.\d{2})?|\d+(?:\.\d+)?\s?%|\d+\s?(?:笔|项|条|倍))/g;
// Emphasize category names only where the author discusses them in the narrative.
const TOPIC = /(旅行|旅游|餐饮|杂货|购物|交通|住宿|外卖|饮料|甜品|房租|水电网络|话费|订阅|分摊|退款)/g;
export function Highlight({ text, topics = false }: { text: string; topics?: boolean }) {
  const parts = text.split(NUMBER);
  return <>{parts.map((part, i) => {
    if (i % 2) return <strong key={i} className="num">{part}</strong>;
    if (!topics) return part;
    return part.split(TOPIC).map((word, j) => j % 2
      ? <em className="blog-topic" key={i + "-" + j}>{word}</em> : word);
  })}</>;
}

/** 可疑支付提示。compact：简报里最多显示 3 条，其余引导到详细报告。 */
export function AlertList({ alerts, compact = false, detailHref, kind }: {
  alerts: Alert[]; compact?: boolean; detailHref?: string; kind?: "weekly" | "monthly";
}) {
  if (!alerts.length)
    return <p className="alerts-none">{kind === "monthly" ? "这个月" : kind === "weekly" ? "这周" : ""}没有发现可疑支付。</p>;
  const shown = compact ? alerts.slice(0, 3) : alerts;
  return (
    <div className="alerts" role="list" aria-label="可疑支付提示">
      {shown.map(a => (
        <div role="listitem" key={a.id} className={"alert-item alert-" + a.severity}>
          <span className="alert-kind">{a.severity === "warn" ? "⚠ " : ""}{alertLabels[a.kind] ?? a.kind}</span>
          <span className="alert-text"><Highlight text={a.text} /></span>
        </div>
      ))}
      {compact && alerts.length > shown.length && (
        detailHref
          ? <a className="alert-more" href={detailHref}>还有 {alerts.length - shown.length} 条提示，见详细报告 →</a>
          : <p className="alert-more">还有 {alerts.length - shown.length} 条提示</p>
      )}
    </div>
  );
}

function Byline({ brief }: { brief: ReportBrief }) {
  return <p className="blog-byline">
    {brief.generator.kind === "model" ? `由 ${brief.generator.model ?? "模型"} 按模板撰写` : "由规则模板撰写"}
    {" · "}文中金额直接取自账本，并已通过核账
  </p>;
}

/** 博客式正文：标题、导语、提示框、按槽位排列的段落。 */
export function BlogBody({ brief, alerts, detailHref }: { brief: ReportBrief; alerts: Alert[]; detailHref?: string }) {
  // Keep authored titles intact; only the generated date suffix has a quieter type treatment.
  const generatedDate = brief.title.match(/( · \d+ 月 \d+ 日生成)$/);
  const title = generatedDate ? brief.title.slice(0, -generatedDate[1].length) : brief.title;
  return <>
    <div className="blog-opening">
      <h2 className="blog-title"><Highlight text={title} />{generatedDate && <small>{generatedDate[1]}</small>}</h2>
      <p className="blog-lede"><Highlight text={brief.lede} topics /></p>
    </div>
    <div className="blog-spread">
      {alerts.length > 0 && <aside className="blog-callout" aria-label="需要留意">
        <h3>需要留意</h3>
        <AlertList alerts={alerts} compact detailHref={detailHref} />
      </aside>}
      <div className="blog-sections">
        {brief.sections.filter(s => s.slot !== "watch" || !alerts.length).map(s => (
          <section key={s.slot} className={"blog-section blog-" + s.slot}>
            <h3>{s.heading}</h3>
            <p><Highlight text={s.body} topics /></p>
          </section>
        ))}
      </div>
    </div>
    <footer className="blog-footer">
      <Byline brief={brief} />
      <p className="blog-signoff"><span>您的</span><span className="blog-autograph">管家</span></p>
    </footer>
  </>;
}

export function BlogBrief({ r }: { r: Report }) {
  const brief = r.brief!;
  const href = "#reports/" + encodeURIComponent(r.header.id);
  return <article className="panel brief blog">
    <header className="blog-kicker">
      <span>{r.header.kind === "weekly" ? "个人资产周报" : "个人资产月报"}</span>
      <span>{reportPeriod(r.header.period)}</span>
      <span>已验收 · 修订 {r.header.revision}</span>
    </header>
    <BlogBody brief={brief} alerts={r.alerts ?? []} detailHref={href} />
    <a className="brief-detail" href={href}>查看详细报告 →</a>
  </article>;
}

const jobStatus: Record<ReportJob["status"], string> = {
  plan_pending: "Plan 待放行", generating: "正在生成", draft: "草稿待验收",
  check_failed: "试跑未通过", frozen: "已冻结", superseded: "已取代",
};
const coverageText: Record<string, string> = { complete: "预计覆盖完整", partial: "预计部分覆盖", unavailable: "覆盖未知" };

/** 待办的报告作业：放行 Plan、验收草稿。只显示需要本人处理或正在进行的作业。 */
export function ReportJobs({ onFrozen }: { onFrozen: () => void }) {
  const [jobs, setJobs] = useState<ReportJob[] | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const keys = useRef<Record<string, string>>({});
  const alive = useRef(true);

  const load = useCallback(async () => {
    try {
      const list = await api<{ jobs: ReportJob[] }>("/report-jobs");
      if (alive.current) setJobs(list.jobs);
      return list.jobs;
    } catch (e) {
      if (alive.current) setNote(e instanceof Error ? e.message : "报告作业读取失败");
      return null;
    }
  }, []);
  useEffect(() => {
    alive.current = true;
    void load();
    return () => { alive.current = false; };
  }, [load]);

  async function act(job: ReportJob, action: "authorize" | "approve") {
    if (busy) return;
    const slot = job.id + action;
    keys.current[slot] ??= crypto.randomUUID();   // 同一次点击的重试沿用同一幂等键
    setBusy(job.id);
    setNote(action === "authorize" ? "已放行，正在同步并生成草稿…" : "正在冻结报告…");
    try {
      let current = await post<ReportJob>(`/report-jobs/${encodeURIComponent(job.id)}/${action}`, {}, keys.current[slot]);
      delete keys.current[slot];
      for (let i = 0; current.status === "generating" && i < 45 && alive.current; i++) {
        await new Promise(r => setTimeout(r, 2000));
        current = await api<ReportJob>("/report-jobs/" + encodeURIComponent(job.id));
      }
      if (!alive.current) return;
      setNote(current.status === "generating" ? "仍在生成，稍后刷新查看。" : current.message ?? jobStatus[current.status]);
      await load();
      if (current.status === "frozen") onFrozen();
    } catch (e) {
      if (alive.current) setNote(e instanceof Error ? e.message : "操作失败，请重试");
      delete keys.current[slot];
      await load();
    } finally {
      if (alive.current) setBusy(null);
    }
  }

  async function quick(range: "last7" | "month_to_date") {
    if (busy) return;
    const slot = "quick-" + range;
    keys.current[slot] ??= crypto.randomUUID();
    setBusy(slot);
    setNote("正在同步并生成简报…");
    try {
      let current = await post<ReportJob>("/report-jobs", { range }, keys.current[slot]);
      delete keys.current[slot];
      for (let i = 0; current.status === "generating" && i < 45 && alive.current; i++) {
        await new Promise(r => setTimeout(r, 2000));
        current = await api<ReportJob>("/report-jobs/" + encodeURIComponent(current.id));
      }
      if (!alive.current) return;
      setNote(current.status === "draft" ? "草稿已生成，请检查后验收。" : current.message ?? jobStatus[current.status]);
      await load();
    } catch (e) {
      if (alive.current) setNote(e instanceof Error ? e.message : "生成失败，请重试");
      delete keys.current[slot];
    } finally {
      if (alive.current) setBusy(null);
    }
  }

  const open = (jobs ?? []).filter(j => ["plan_pending", "generating", "draft", "check_failed"].includes(j.status));
  return <section className="report-jobs" aria-label="待处理的报告">
    <div className="quick-report">
      <span>不想等到周六或月初？</span>
      <button className="primary" disabled={!!busy} onClick={() => void quick("last7")}>
        {busy === "quick-last7" ? "生成中…" : "立即生成：近 7 天"}</button>
      <button disabled={!!busy} onClick={() => void quick("month_to_date")}>
        {busy === "quick-month_to_date" ? "生成中…" : "立即生成：本月至今"}</button>
    </div>
    {open.map(j => (
      <article key={j.id} className={"panel job-card job-" + j.status}>
        <header className="job-heading">
          <h2>{j.kind === "weekly" ? "周报" : "月报"}</h2>
          <span className="job-period">{reportPeriod(j.period)}</span>
          <span className="job-status">{jobStatus[j.status]}</span>
        </header>
        {j.status === "plan_pending" && <>
          <p>{coverageText[j.plan.expectedCoverage] ?? j.plan.expectedCoverage}。{j.plan.method}</p>
          {j.plan.gaps.length > 0 && <ul>{j.plan.gaps.map((g, i) => <li key={i}>{g}</li>)}</ul>}
          <button className="primary" disabled={!!busy} onClick={() => void act(j, "authorize")}>{busy === j.id ? "生成中…" : "放行生成"}</button>
        </>}
        {j.status === "generating" && <p role="status">{j.message ?? "正在生成草稿…"}</p>}
        {j.status === "check_failed" && <>
          <p role="alert">{j.message ?? "试跑未通过"}</p>
          <button disabled={!!busy} onClick={() => void act(j, "authorize")}>重新放行</button>
        </>}
        {j.status === "draft" && j.draft && <>
          {j.message && <p className="job-message">{j.message}</p>}
          <div className="draft-preview brief blog"><BlogBody brief={j.draft.brief} alerts={j.draft.alerts} /></div>
          <div className="job-review">
            <p className="job-checks">核账通过 {j.draft.checks.length} 项 · 数据版本 {j.draft.version}</p>
            <div className="job-actions">
              <button className="primary" disabled={!!busy} onClick={() => void act(j, "approve")}>{busy === j.id ? "冻结中…" : "验收并冻结"}</button>
              <button disabled={!!busy} onClick={() => void act(j, "authorize")}>重新生成</button>
            </div>
          </div>
        </>}
      </article>
    ))}
    {note && <p role="status" className="job-note">{note}</p>}
  </section>;
}

