"use client";
import { useEffect, useState } from "react";
import { api, ApiError, post, stamp, type EvidenceTokenIssued, type EvidenceTokenStatus } from "../lib/data";

/** 收据推送：每个账号自己生成令牌和已填好的 Google Apps Script，不用碰部署平台。 */
export function ReceiptPush() {
  const [status, setStatus] = useState<EvidenceTokenStatus | null>(null);
  const [issued, setIssued] = useState<EvidenceTokenIssued | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const load = () => api<EvidenceTokenStatus>("/evidence/token").then(setStatus).catch(() => setStatus(null));
  useEffect(() => { void load(); }, []);

  async function generate() {
    if (status?.configured && !window.confirm("重新生成后，之前装好的脚本会失效，需要把新脚本重新粘贴进去。继续？")) return;
    setBusy(true); setNote("");
    try {
      setIssued(await post<EvidenceTokenIssued>("/evidence/token", {}));
      await load();
    } catch (error) {
      setNote(error instanceof ApiError ? error.message : "暂时无法生成，请稍后再试。");
    } finally { setBusy(false); }
  }
  async function revoke() {
    if (!window.confirm("停用后脚本会停止推送，已经导入的收据保留。继续？")) return;
    setBusy(true);
    try { await api("/evidence/token", { method: "DELETE" }); setIssued(null); await load(); setNote("已停用。"); }
    catch { setNote("暂时无法停用，请稍后再试。"); }
    finally { setBusy(false); }
  }
  async function copy() {
    if (!issued) return;
    try { await navigator.clipboard.writeText(issued.script); setNote("脚本已复制。"); }
    catch { setNote("复制失败，请在下面的框里全选后手动复制。"); }
  }

  return <section className="panel receipts">
    <header><h2>收据推送（Gmail）</h2></header>
    <p className="muted">在你的 Google 账号里装一个只读脚本，它每小时把购物收据推给账本，用来核对每笔买了什么、按商品拆分类。每个 Google 账号各装一份。</p>
    {status && <div className="receipt-status">
      <span>{status.configured ? "已生成脚本" : "还没有生成脚本"}</span>
      {status.configured && <span>最近一次推送：{status.lastUsedAt ? stamp(status.lastUsedAt) : "还没有"}</span>}
      <span>已识别订单 {status.emails.parsed} 封 · 非订单 {status.emails.notOrder} 封{status.emails.failed ? ` · 解析失败 ${status.emails.failed} 封` : ""}</span>
    </div>}
    <div className="receipt-actions">
      <button disabled={busy} onClick={() => void generate()}>{status?.configured ? "重新生成脚本" : "生成脚本"}</button>
      {status?.configured && <button className="secondary" disabled={busy} onClick={() => void revoke()}>停用</button>}
    </div>
    {issued && <div className="receipt-script">
      <p><b>脚本只显示这一次。</b>复制后按下面步骤装进 Google：</p>
      <ol>
        <li>打开 <a href="https://script.google.com" target="_blank" rel="noreferrer">script.google.com</a>（确认右上角是收订单邮件的账号），点「新项目」。</li>
        <li>删掉编辑器里的默认代码，粘贴这份脚本，保存。</li>
        <li>上方函数下拉框选 <code>install</code>，点「运行」，允许权限（提示未验证时点「高级 → 转至…」）。</li>
        <li>执行日志出现「本次推送 N 封」就好了，之后每小时自动运行。</li>
      </ol>
      <button onClick={() => void copy()}>复制脚本</button>
      <textarea readOnly value={issued.script} rows={8} aria-label="收据推送脚本" onFocus={e => e.currentTarget.select()} />
    </div>}
    <p role="status">{note}</p>
  </section>;
}
