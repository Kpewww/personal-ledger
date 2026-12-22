"use client";
import { useEffect, useState } from "react";
import { api, ApiError, post, stamp, type WidgetTokenIssued, type WidgetTokenStatus } from "../lib/data";

/** 手机小组件：生成一个只读令牌，交给小组件的定时任务读每日摘要。令牌只显示一次。 */
export function PhoneWidget() {
  const [status, setStatus] = useState<WidgetTokenStatus | null>(null);
  const [issued, setIssued] = useState<WidgetTokenIssued | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const load = () => api<WidgetTokenStatus>("/widget/token").then(setStatus).catch(() => setStatus(null));
  useEffect(() => { void load(); }, []);

  async function generate() {
    if (status?.configured && !window.confirm("重新生成后，旧令牌立即失效，小组件要换上新令牌才能更新。继续？")) return;
    setBusy(true); setNote("");
    try {
      setIssued(await post<WidgetTokenIssued>("/widget/token", {}));
      await load();
    } catch (error) {
      setNote(error instanceof ApiError ? error.message : "暂时无法生成，请稍后再试。");
    } finally { setBusy(false); }
  }
  async function revoke() {
    if (!window.confirm("作废后小组件不再更新数字。继续？")) return;
    setBusy(true);
    try { await api("/widget/token", { method: "DELETE" }); setIssued(null); await load(); setNote("已作废。"); }
    catch { setNote("暂时无法作废，请稍后再试。"); }
    finally { setBusy(false); }
  }
  async function copy() {
    if (!issued) return;
    try { await navigator.clipboard.writeText(issued.token); setNote("令牌已复制。"); }
    catch { setNote("复制失败，请在下面的框里全选后手动复制。"); }
  }

  return <section className="panel phone-widget">
    <header><h2>手机小组件</h2></header>
    <p className="muted">生成一个只读令牌，让手机小组件每天读一次本月花费、待入账、收入和信用卡欠款。它只能读这份摘要，不能登录、看不到商户和账户名，也改不了任何东西。</p>
    {status && <div className="receipt-status">
      <span>{status.configured ? "已生成令牌" : "还没有生成令牌"}</span>
      {status.configured && <span>最近一次读取：{status.lastUsedAt ? stamp(status.lastUsedAt) : "还没有"}</span>}
    </div>}
    <div className="receipt-actions">
      <button disabled={busy} onClick={() => void generate()}>{status?.configured ? "重新生成令牌" : "生成令牌"}</button>
      {status?.configured && <button className="secondary" disabled={busy} onClick={() => void revoke()}>作废</button>}
    </div>
    {issued && <div className="receipt-script">
      <p><b>令牌只显示这一次。</b>复制后粘贴到 Claude 弹出的安全表单里（不要发在聊天里）。</p>
      <button onClick={() => void copy()}>复制令牌</button>
      <input readOnly value={issued.token} aria-label="小组件令牌" onFocus={e => e.currentTarget.select()} />
    </div>}
    <p role="status">{note}</p>
  </section>;
}
