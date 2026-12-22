"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  ApiError,
  post,
  period,
  stamp,
  clock,
  snapshot,
  type Dashboard,
  type Subs,
  type Header,
  type Report,
} from "../lib/data";
import {
  Metrics,
  Issues,
  Pending,
  Frozen,
  Brief,
  Upcoming,
  Accounts,
  Ask,
} from "./panels";
import { reportPeriod } from "../lib/report-period";
import { Subscriptions } from "./subscriptions";
import { Assistant } from "./assistant";
import { SyncBar } from "./sync-bar";
import { AccountPanel } from "./account";
import { Login } from "./login";
import { BankLink } from "./bank-link";
import { ReceiptPush } from "./receipts";
import { PhoneWidget } from "./phone-widget";
import { Trend, Categories, CashFlow } from "./charts";
import { ReportJobs } from "./report-blog";
const tabs = [
  ["overview", "总览"],
  ["subscriptions", "订阅"],
  ["reports", "报告"],
] as const;
const source = {
  demo: "合成数据",
  verified_snapshot: "已核对快照",
  connected: "已连接数据",
};
type Job = { id: string; status: string; message: string | null };
export default function Page() {
  const [route, go] = useState("overview"),
    [bundle, setBundle] = useState<{
      dashboard: Dashboard;
      subscriptions: Subs;
    } | null>(null);
  const [headers, setHeaders] = useState<Header[] | null>(null),
    [report, setReport] = useState<Report | null>(null);
  const [error, fail] = useState(""),
    [archiveError, setArchiveError] = useState(""),
    [busy, loading] = useState(false),
    [locked, lock] = useState(false);
  const [syncing, syncBusy] = useState(false),
    [jobNote, setJobNote] = useState("");
  const verification = useRef<Promise<unknown> | null>(null);
  const active = useRef<AbortController | null>(null),
    archive = useRef<AbortController | null>(null),
    generation = useRef(0);
  const jobRef = useRef<{
    connectionId: string;
    key: ReturnType<typeof crypto.randomUUID>;
    id?: string;
  } | null>(null);
  const [retryArchive, retry] = useState(0);
  const [refreshedAt, setRefreshedAt] = useState<Date | null>(null);
  const reload = useCallback(async () => {
    active.current?.abort();
    const ctrl = new AbortController();
    active.current = ctrl;
    loading(true);
    try {
      const data = await snapshot(ctrl.signal);
      if (!ctrl.signal.aborted) {
        setBundle(data);
        lock(false);
        fail("");
        setRefreshedAt(new Date());
      }
    } catch (e) {
      if (!ctrl.signal.aborted)
        fail(e instanceof Error ? e.message : "读取失败");
    } finally {
      if (!ctrl.signal.aborted) loading(false);
    }
  }, []);
  // 数据有变化就自动刷新：页面在前台时每 2 分钟、以及切回页面时，看一眼最新版本号，变了就重新读取。
  // 带上当前版本号（If-None-Match）：没变时服务端回 304、不传看板，避免反复从数据库读整份数据
  const versionRef = useRef<string | undefined>(undefined);
  versionRef.current = bundle?.dashboard.version;
  useEffect(() => {
    const check = async () => {
      const mine = versionRef.current;
      if (document.hidden || !mine) return;
      try {
        const r = await fetch("/api/v1/dashboard", { cache: "no-store", credentials: "same-origin",
          headers: { "If-None-Match": `"${mine}"` } });
        if (r.status === 304 || !r.ok) return;
        const latest: Dashboard = await r.json();
        if (latest.version !== mine) void reload();
      } catch { /* 读取失败时下次再看 */ }
    };
    const timer = setInterval(check, 120_000);
    document.addEventListener("visibilitychange", check);
    return () => { clearInterval(timer); document.removeEventListener("visibilitychange", check); };
  }, [reload]);
  // 部署了新版本时：回到页面（切回标签页）或每 5 分钟检查一次，发现版本变了就自动重载，新功能马上可见
  useEffect(() => {
    const mine = process.env.NEXT_PUBLIC_BUILD_ID;
    if (!mine || mine === "dev") return;
    const check = async () => {
      if (document.hidden) return;
      try {
        const r = await fetch("/version", { cache: "no-store" });
        const { build } = await r.json();
        if (build && build !== "dev" && build !== mine) location.reload();
      } catch { /* 网络不好时下次再查 */ }
    };
    const timer = setInterval(check, 5 * 60 * 1000);
    document.addEventListener("visibilitychange", check);
    return () => { clearInterval(timer); document.removeEventListener("visibilitychange", check); };
  }, []);
  useEffect(() => {
    if (process.env.NODE_ENV === "production" && "serviceWorker" in navigator)
      void navigator.serviceWorker.register("/sw.js").catch(() => {});
    const routeChange = () => {
      const path = location.hash.slice(1);
      try {
        go(
          path.startsWith("reports/")
            ? "reports/" + decodeURIComponent(path.slice(8))
            : path === "reports" || path === "subscriptions"
              ? path
              : "overview",
        );
      } catch {
        go("reports");
      }
    };
    const privacy = () => {
      generation.current++;
      active.current?.abort();
      archive.current?.abort();
      setBundle(null);
      setReport(null);
      setHeaders(null);
      lock(true);
      loading(false);
      syncBusy(false);
      setJobNote("");
      jobRef.current = null;
      fail("请通过本人登录入口恢复访问。");
    };
    const foreground = () => {
      if (!document.hidden && !verification.current) void reload();
    };
    const hide = () => {
      generation.current++;
      active.current?.abort();
      archive.current?.abort();
      setBundle(null);
      setReport(null);
      setHeaders(null);
      setJobNote("");
      syncBusy(false);
    };
    routeChange();
    const url = new URL(location.href);
    if (url.searchParams.has("login_token")) {
      const token = url.searchParams.get("login_token");
      url.searchParams.delete("login_token");
      history.replaceState(history.state, "", url.pathname + url.search + url.hash);
      verification.current = post("/session/verify", { token });
    }
    let mounted = true;
    const attempt = verification.current;
    if (attempt) {
      loading(true);
      void attempt.then(() => { if (mounted) void reload(); }).catch(() => {
        if (mounted) {
          lock(true);
          loading(false);
          fail("登录链接未能验证，请重新申请。");
        }
      }).finally(() => { if (mounted) verification.current = null; });
    } else void reload();
    window.addEventListener("hashchange", routeChange);
    window.addEventListener("finance-private-session-ended", privacy);
    window.addEventListener("online", foreground);
    document.addEventListener("visibilitychange", foreground);
    window.addEventListener("pagehide", hide);
    window.addEventListener("pageshow", foreground);
    return () => {
      mounted = false;
      active.current?.abort();
      archive.current?.abort();
      window.removeEventListener("hashchange", routeChange);
      window.removeEventListener("finance-private-session-ended", privacy);
      window.removeEventListener("online", foreground);
      document.removeEventListener("visibilitychange", foreground);
      window.removeEventListener("pagehide", hide);
      window.removeEventListener("pageshow", foreground);
    };
  }, [reload]);
  // 打开看板时：已连接银行若超过 10 分钟没取过数据，自动拉取一次 Plaid 已有的最新数据（免费，不请银行刷新）
  const pulled = useRef<Map<string, number>>(new Map());
  useEffect(() => {
    const d = bundle?.dashboard;
    if (!d || locked || d.sourceMode !== "connected") return;
    const stale = d.connections.filter(c => {
      const last = c.appLastSuccessfulReadAt ? Date.parse(c.appLastSuccessfulReadAt) : 0;
      const tried = pulled.current.get(c.id) ?? 0;
      return Date.now() - last > 10 * 60_000 && Date.now() - tried > 10 * 60_000;
    });
    if (!stale.length) return;
    let cancelled = false;
    (async () => {
      let changed = false;
      for (const c of stale) {
        pulled.current.set(c.id, Date.now());
        try {
          let job = await post<Job>("/sync-jobs", { connectionId: c.id, mode: "pull" });
          for (let i = 0; ["queued", "running"].includes(job.status) && i < 15 && !cancelled; i++) {
            await new Promise(r => setTimeout(r, 1500));
            job = await api<Job>("/sync-jobs/" + encodeURIComponent(job.id));
          }
          changed ||= job.status === "updated";
        } catch { /* 自动拉取失败不打扰，数据仍会靠 webhook 同步 */ }
      }
      if (changed && !cancelled) void reload();
    })();
    return () => { cancelled = true; };
  }, [bundle, locked, reload]);
  const selected = route.split("/")[0],
    rid = route.startsWith("reports/") ? route.slice(8) : undefined;
  const ready = !!bundle && !locked;
  useEffect(() => {
    setReport(null);
    setHeaders(null);
    setArchiveError("");
    if (selected !== "reports" || !ready) return;
    const ctrl = new AbortController();
    archive.current = ctrl;
    async function read() {
      try {
        let id = rid;
        let expected: Header | undefined;
        if (!id) {
          const list = await api<{ reports: Header[] }>("/reports", { signal: ctrl.signal });
          if (ctrl.signal.aborted) return;
          setHeaders(list.reports);
          expected = list.reports[0];
          if (!expected) return;
          id = expected.id;
        }
        const r = await api<Report>("/reports/" + encodeURIComponent(id), { signal: ctrl.signal });
        if (r.header.id !== id || r.dashboard.version !== r.header.version ||
          r.subscriptions.version !== r.header.version || (expected && expected.version !== r.header.version))
          throw Error("报告版本不一致");
        if (!ctrl.signal.aborted) setReport(r);
      } catch (e) {
        if (!ctrl.signal.aborted)
          setArchiveError(e instanceof Error ? e.message : "报告读取失败");
      }
    }
    void read();
    return () => ctrl.abort();
  }, [selected, rid, ready, retryArchive]);
  async function sync(connectionId: string) {
    if (syncing) return;
    const pending = jobRef.current ?? {
      connectionId,
      key: crypto.randomUUID(),
    };
    if (pending.connectionId !== connectionId) {
      setJobNote("请先继续查询上一次请求的连接。");
      return;
    }
    jobRef.current = pending;
    const token = generation.current;
    syncBusy(true);
    setJobNote("正在向银行请求更新…");
    try {
      let job = pending.id
        ? await api<Job>("/sync-jobs/" + encodeURIComponent(pending.id))
        : await post<Job>("/sync-jobs", { connectionId }, pending.key);
      pending.id = job.id;
      for (
        let i = 0;
        ["queued", "running"].includes(job.status) && i < 20;
        i++
      ) {
        await new Promise((resolve) => setTimeout(resolve, 1000));
        if (generation.current !== token) return;
        job = await api<Job>("/sync-jobs/" + encodeURIComponent(job.id));
      }
      if (generation.current !== token) return;
      if (["queued", "running"].includes(job.status)) {
        setJobNote("同步仍在进行，可再次点击查询同一请求。");
        return;
      }
      jobRef.current = null;
      // 不论有没有新数据都重新读取看板，让“上次读取 / 上次刷新”时间跟着更新，按钮的效果看得见
      await reload();
      setJobNote(
        `${clock(new Date())} 完成：` +
          (job.message ??
            { updated: "已更新", no_changes: "银行那边没有新数据", failed: "更新失败" }[
              job.status
            ] ??
            job.status),
      );
    } catch (e) {
      if (generation.current === token) {
        if (e instanceof ApiError && [400, 404, 409].includes(e.status))
          jobRef.current = null;
        setJobNote(e instanceof Error ? e.message : "暂时无法查询同步状态");
      }
    } finally {
      if (generation.current === token) syncBusy(false);
    }
  }
  const d = bundle?.dashboard,
    title =
      selected === "reports"
        ? rid
          ? "报告详情"
          : "报告简报"
        : selected === "subscriptions"
          ? "个人订阅"
          : "资产总览";
  return (
    <>
      <div className="topbar">
        <div className="shell bar">
          <a className="brand" href="#overview">
            <span className="mark" aria-hidden="true">
              <img src="/icon.svg?v=owl" alt="" width="32" height="32" />
            </span>
            个人账本
          </a>
          <nav aria-label="主导航" data-view={selected}>
            {tabs.map(([id, name]) => (
              <a
                aria-current={selected === id ? "page" : undefined}
                key={id}
                href={"#" + id}
              >
                {name}
              </a>
            ))}
          </nav>
        </div>
      </div>
      <main className="shell">
        <div className="mast">
          <div>
            <small>
              {selected === "reports"
                ? report && (!rid || report.header.id === rid)
                  ? source[report.dashboard.sourceMode]
                  : "冻结报告"
                : d
                  ? source[d.sourceMode]
                  : "个人账本"}
              　/　太平洋时间
            </small>
            <h1>{title}</h1>
            {(selected !== "reports" || rid) && <p>
              {selected === "reports"
                ? report && (!rid || report.header.id === rid)
                  ? reportPeriod(report.header.period)
                  : "读取冻结报告"
                : d
                  ? "数据截至 " +
                    d.cutoff +
                    (d.includesPartialToday ? " · 今日未结束" : "")
                  : ""}
            </p>}
          </div>
          <button
            disabled={busy}
            onClick={() => {
              void reload();
              retry((x) => x + 1);
            }}
          >
            <span aria-hidden="true" className="refresh-symbol">↻</span>{busy ? "读取中…" : "刷新看板"}
          </button>
        </div>
        {error && (
          <div role="alert" className="banner">
            {error}
            {bundle ? " · 当前显示上次成功读取的快照" : ""}
          </div>
        )}
        {locked && <Login />}
        {!locked && !bundle && !error && <>
          <p role="status" className="muted">正在读取账本…</p>
          <div className="skeleton" aria-hidden="true">
            <div className="sk-row"><i /><i /><i /><i /></div>
            <i className="wide" />
          </div>
        </>}
        {bundle && d && (
          <>
            {process.env.NEXT_PUBLIC_READONLY_DEMO !== "1" && <Assistant reload={reload} />}
            {selected === "overview" && (
              <>
                <SyncBar d={d} refreshedAt={refreshedAt} busy={busy} onRefresh={() => void reload()} />
                <Metrics d={d} syncingId={syncing ? jobRef.current?.connectionId : undefined} readFailed={!!error} />
                <div className="graphs" key={"graphs-" + d.version}>
                  <div className="graph-col">
                    <Trend spending={d.spending} cutoff={d.cutoff} monthCoverage={d.month.coverage} />
                    <CashFlow spending={d.spending} month={d.month} cutoff={d.cutoff} />
                  </div>
                  <Categories spending={d.spending} month={d.month} />
                </div>
                <Upcoming s={bundle.subscriptions} />
                <Pending d={d} />
                <Issues d={d} />
                {d.canAskGpt && <Ask d={d} key={"ask-" + d.version} />}
                {process.env.NEXT_PUBLIC_READONLY_DEMO !== "1" && <BankLink connections={d.sourceMode === "connected" ? d.connections : []} reload={reload} />}
                {process.env.NEXT_PUBLIC_READONLY_DEMO !== "1" && <ReceiptPush />}
                {process.env.NEXT_PUBLIC_READONLY_DEMO !== "1" && <PhoneWidget />}
                {process.env.NEXT_PUBLIC_READONLY_DEMO !== "1" && <AccountPanel />}
                {jobNote && <p role="status">{jobNote}</p>}
                <Accounts d={d} onSync={sync} busy={syncing} readFailed={!!error}
                  syncingId={syncing ? jobRef.current?.connectionId : undefined} />
              </>
            )}
            {selected === "subscriptions" && (
              <Subscriptions s={bundle.subscriptions} reload={reload} />
            )}
            {selected === "reports" && (
              <>
                {rid && <a href="#reports">← 返回报告简报</a>}
                {archiveError ? (
                  <p role="alert">
                    {archiveError}{" "}
                    <button onClick={() => retry((x) => x + 1)}>重试</button>
                  </p>
                ) : rid ? (
                  report?.header.id === rid ? (
                    <>
                      <p>
                        修订 {report.header.revision} · 审核于{" "}
                        {stamp(report.header.approvedAt)} · 数据版本{" "}
                        {report.header.version} · 规则{" "}
                        {report.dashboard.rulesVersion}
                      </p>
                      <Frozen key={report.header.id} r={report} />
                      {report.dashboard.canAskGpt && (
                        <Ask
                          key={report.header.id + "ask"}
                          d={report.dashboard}
                          reportId={rid}
                        />
                      )}
                    </>
                  ) : (
                    <p>正在读取报告…</p>
                  )
                ) : (
                  <>
                    <ReportJobs onFrozen={() => retry((x) => x + 1)} />
                    {headers?.length === 0 ? <p>暂无已验收报告</p> : report && headers?.[0]?.id === report.header.id
                      ? <Brief r={report} /> : <p role="status">正在读取简报…</p>}
                    {headers && headers.length > 1 && <details className="plain archive">
                      <summary>往期报告</summary>
                      {headers.slice(1).map(h => <a className="report-link" key={h.id} href={"#reports/" + encodeURIComponent(h.id)}>
                        {h.title ?? (h.kind === "weekly" ? "周报" : "月报")} · {period(h.period)} · 修订 {h.revision}
                        {h.alertCount ? <span className="alert-badge">{h.alertCount} 条提示</span> : null} →</a>)}
                    </details>}
                  </>
                )}
              </>
            )}
          </>
        )}
      </main>
    </>
  );
}
