"use client";
import { useCallback, useEffect, useState } from "react";
import {
  api, ApiError, post, stamp,
  type AccessRequest, type AdminUsers, type InviteCreated, type InviteRow, type Me,
} from "../lib/data";

const errText = (e: unknown, fallback: string) => (e instanceof ApiError && e.message ? e.message : fallback);

/** 首次登录时问朋友：要不要把交易发给 AI。不同意也能正常记账。 */
function ConsentDialog({ onChoose, busy }: { onChoose: (yes: boolean) => void; busy: boolean }) {
  return (
    <div className="consent-backdrop">
      <section className="consent" role="dialog" aria-modal="true" aria-labelledby="consent-title">
        <h2 id="consent-title">要不要用 AI 帮你整理账目？</h2>
        <p>打开后，这些内容会发给 OpenAI，用来识别商户类别、读购物收据、写周报，以及回答你在“和管家说”里的问题：</p>
        <ul>
          <li>交易的商户名、金额、日期和银行给的类别；</li>
          <li>你推送的购物收据邮件的文字（只用来提取商品和金额，不保存原文）；</li>
          <li>你和管家的对话。</li>
        </ul>
        <p>不会发送账号、卡号、密码或银行登录信息。<b>不打开也能正常记账</b>，只是分类全靠银行给的类别和规则。以后可以在“账号与隐私”里随时改。</p>
        <div className="consent-actions">
          <button type="button" disabled={busy} onClick={() => onChoose(true)}>同意使用 AI</button>
          <button type="button" className="secondary" disabled={busy} onClick={() => onChoose(false)}>暂不使用</button>
        </div>
      </section>
    </div>
  );
}

const AI_NAMES = { chat: "对话", classify: "识别商户", receipt: "读收据", report: "写简报" } as const;

function Meter({ pct }: { pct?: number }) {
  if (pct == null) return <>—</>;
  return <span className="meter" aria-label={`${pct}%`}><span className="track"><i style={{ width: Math.min(100, pct) + "%" }}
    className={pct >= 100 ? "full" : pct >= 75 ? "high" : undefined} /></span><b>{pct}%</b></span>;
}

/** 管理员：邀请朋友、处理申请、看名额和用量。 */
function AdminPanel() {
  const [users, setUsers] = useState<AdminUsers | null>(null);
  const [invites, setInvites] = useState<InviteRow[]>([]);
  const [requests, setRequests] = useState<AccessRequest[]>([]);
  const [created, setCreated] = useState<InviteCreated | null>(null);
  const [resetLink, setResetLink] = useState<{ who: string; url: string; expiresAt: string } | null>(null);
  const [limits, setLimits] = useState<Record<string, string>>({});
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    try {
      const [u, i, r] = await Promise.all([api<AdminUsers>("/admin/users"), api<{ invites: InviteRow[] }>("/admin/invites"),
        api<{ requests: AccessRequest[] }>("/admin/requests")]);
      setUsers(u); setInvites(i.invites); setRequests(r.requests);
    } catch (e) { setNote(errText(e, "管理员数据读取失败。")); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  async function act(fn: () => Promise<unknown>, done: string) {
    setBusy(true); setNote("");
    try { await fn(); setNote(done); await load(); }
    catch (e) { setNote(errText(e, "操作失败，请稍后再试。")); }
    finally { setBusy(false); }
  }
  const pending = requests.filter(r => r.status === "pending");
  const full = users ? users.activeMembers >= users.maxMembers : false;
  return (
    <section className="panel admin">
      <header>
        <h2>管理员 {pending.length > 0 && <span className="admin-badge">{pending.length} 个待处理申请</span>}</h2>
        {users && <small>朋友 {users.activeMembers} / {users.maxMembers} 位 · 每人默认 {users.bankLimitPerMember} 家银行
          {users.bankBudget != null && users.banksTotal != null && <> · <b className={users.banksTotal >= users.bankBudget ? "over" : undefined}>
            银行连接 {users.banksTotal} / {users.bankBudget} · 还能连 {Math.max(0, users.bankBudget - users.banksTotal)} 家</b></>}</small>}
      </header>
      {note && <p className="muted" role="status">{note}</p>}

      <h3>申请</h3>
      {pending.length === 0 && <p className="muted">没有待处理的申请。</p>}
      {pending.map(r => (
        <div className="admin-row" key={r.id}>
          <span><b>{r.username}</b> · {r.kind === "join" ? "名额已满时注册，申请加入" : "申请多连一家银行"}
            {r.note && <> · “{r.note}”</>} <small>{stamp(r.createdAt)}</small></span>
          <span className="admin-actions">
            <button type="button" disabled={busy} onClick={() => act(() => post(`/admin/requests/${r.id}/approve`, {}), `已批准 ${r.username}。`)}>批准</button>
            <button type="button" className="secondary" disabled={busy}
              onClick={() => act(() => post(`/admin/requests/${r.id}/reject`, {}), `已拒绝 ${r.username}。`)}>拒绝</button>
          </span>
        </div>
      ))}

      <h3>邀请朋友</h3>
      {full && <p className="muted">朋友名额已满。新邀请的人注册时会变成申请，由你批准。</p>}
      <button type="button" disabled={busy} onClick={() => act(async () => setCreated(await post<InviteCreated>("/admin/invites", {})), "邀请链接已生成。")}>生成邀请链接</button>
      {created && <div className="invite-created">
        <p>把这个链接发给朋友（只显示这一次，{stamp(created.expiresAt)} 前有效，只能用一次）：</p>
        <input readOnly value={created.url} aria-label="邀请链接" onFocus={e => e.currentTarget.select()} />
        <button type="button" className="secondary" onClick={async () => {
          try { await navigator.clipboard.writeText(created.url); setNote("已复制。"); } catch { setNote("复制失败，请手动全选复制。"); }
        }}>复制</button>
      </div>}
      {invites.filter(i => i.status === "open").map(i => (
        <div className="admin-row" key={i.id}>
          <span>未使用的邀请 · {stamp(i.expiresAt)} 前有效</span>
          <button type="button" className="secondary" disabled={busy}
            onClick={() => act(() => api(`/admin/invites/${i.id}`, { method: "DELETE" }), "已撤销邀请。")}>撤销</button>
        </div>
      ))}

      <h3>账号</h3>
      {resetLink && <div className="invite-created">
        <p>把这个重置密码链接发给 {resetLink.who}（只显示这一次，{stamp(resetLink.expiresAt)} 前有效，只能用一次）：</p>
        <input readOnly value={resetLink.url} aria-label="重置密码链接" onFocus={e => e.currentTarget.select()} />
        <button type="button" className="secondary" onClick={async () => {
          try { await navigator.clipboard.writeText(resetLink.url); setNote("已复制。"); } catch { setNote("复制失败，请手动全选复制。"); }
        }}>复制</button>
      </div>}
      <div className="tablebox"><table>
        <thead><tr>{["用户", "银行（已用 / 上限）", "AI", "今天 AI 额度", "近 30 天", "最近登录", ""].map(h => <th key={h}>{h}</th>)}</tr></thead>
        <tbody>{(users?.users ?? []).map(u => {
          const detail = u.aiToday ? (["chat", "classify", "receipt", "report"] as const)
            .map(k => u.aiToday?.[k] && `${AI_NAMES[k]} ${u.aiToday[k]!.used}/${u.aiToday[k]!.limit}`).filter(Boolean).join(" · ") : "";
          return (
          <tr key={u.userId} className={u.disabled ? "disabled" : undefined}>
            <td>{u.username}{u.role === "owner" ? "（你 / 原有账号）" : ""}{u.disabled ? "（已停用）" : ""}</td>
            <td>{u.role === "member" ? <span className="bank-edit">
              {u.banks} / <input type="number" min={0} max={20} aria-label={`${u.username} 的银行上限`}
                value={limits[u.userId] ?? String(u.bankLimit ?? "")} onChange={e => setLimits({ ...limits, [u.userId]: e.target.value })} />
              {limits[u.userId] != null && limits[u.userId] !== String(u.bankLimit) && <button type="button" className="secondary" disabled={busy}
                onClick={() => act(async () => { await post(`/admin/users/${u.userId}/banks`, { limit: Number(limits[u.userId]) });
                  setLimits(({ [u.userId]: _, ...rest }) => rest); }, `已把 ${u.username} 的银行上限设为 ${limits[u.userId]}。`)}>保存</button>}
            </span> : <>{u.banks} · 不限</>}</td>
            <td>{u.aiConsent === null ? "未选" : u.aiConsent ? "开" : "关"}</td>
            <td title={detail}>{u.aiConsent === false ? <span className="muted">未开 AI</span> : <Meter pct={u.aiTodayPercent} />}
              {detail && u.aiConsent !== false && <small className="ai-detail">{detail}</small>}</td>
            <td>{u.aiConsent === false ? "—" : <Meter pct={u.aiMonthPercent} />}</td>
            <td>{u.lastLoginAt ? stamp(u.lastLoginAt) : "—"}</td>
            <td>{u.role === "member" && <span className="admin-actions">
              <button type="button" className="secondary" disabled={busy}
                onClick={() => act(() => post(`/admin/users/${u.userId}/${u.disabled ? "enable" : "disable"}`, {}),
                  u.disabled ? `已启用 ${u.username}。` : `已停用 ${u.username}。`)}>{u.disabled ? "启用" : "停用"}</button>
              <button type="button" className="secondary" disabled={busy}
                onClick={() => act(async () => {
                  const r = await post<{ url: string; expiresAt: string }>(`/admin/users/${u.userId}/reset-link`, {});
                  setResetLink({ who: u.username, ...r });
                }, `已生成 ${u.username} 的重置密码链接。`)}>重置密码</button>
            </span>}</td>
          </tr>
          );
        })}</tbody>
      </table></div>
      <p className="muted admin-help">AI 额度：今天按四项（对话、识别商户、读收据、写简报）里用得最多的一项占当日上限的比例算，100% 表示今天某项已用完；近 30 天是总用量占 30 天总额度的比例。</p>
    </section>
  );
}

/** 账号与隐私：AI 开关、改密码、导出、删除；银行名额和申请；管理员另有一块。 */
export function AccountPanel() {
  const [me, setMe] = useState<Me | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [pw, setPw] = useState({ current: "", next: "" });
  const [confirm, setConfirm] = useState("");
  const [bankNote, setBankNote] = useState("");
  const load = useCallback(async () => { try { setMe(await api<Me>("/me")); } catch { setMe(null); } }, []);
  useEffect(() => { void load(); }, [load]);
  if (!me) return null;
  async function act(fn: () => Promise<unknown>, done: string) {
    setBusy(true); setNote("");
    try { await fn(); setNote(done); await load(); }
    catch (e) { setNote(errText(e, "操作失败，请稍后再试。")); }
    finally { setBusy(false); }
  }
  const setAi = (yes: boolean) => act(() => post("/me/settings", { aiConsent: yes }), yes ? "已打开 AI。" : "已关闭 AI，之后不会再把你的交易发给模型。");
  const full = me.bankLimit != null && me.banksUsed >= me.bankLimit;
  return (
    <>
      {me.aiConsent === null && <ConsentDialog busy={busy} onChoose={setAi} />}
      <section className="panel account">
        <header><h2>账号与隐私</h2><small>{me.username}</small></header>
        {note && <p className="muted" role="status">{note}</p>}
        <div className="account-row">
          <span><b>AI 整理</b>（识别商户、读收据、写周报、管家对话，内容会发给 OpenAI）</span>
          <label className="switch"><input type="checkbox" checked={!!me.aiConsent} disabled={busy}
            onChange={e => void setAi(e.target.checked)} /> {me.aiConsent ? "已打开" : "已关闭"}</label>
        </div>
        {me.bankLimit != null && <div className="account-row">
          <span><b>银行连接</b> 已用 {me.banksUsed} / {me.bankLimit} 家</span>
          {full && (me.pendingRequests.includes("bank")
            ? <small>已向管理员申请多一家，等待处理</small>
            : <span className="account-inline">
              <input aria-label="申请备注" placeholder="备注（可不填）" maxLength={300} value={bankNote} onChange={e => setBankNote(e.target.value)} />
              <button type="button" disabled={busy} onClick={() => act(() => post("/me/requests", { kind: "bank", ...(bankNote.trim() ? { note: bankNote.trim() } : {}) }),
                "已向管理员申请多一家银行。")}>向管理员申请多一家</button>
            </span>)}
        </div>}
        <div className="account-row">
          <span><b>导出我的数据</b>（JSON：看板、逐笔记录、订阅、你确认过的规则）</span>
          <a className="button secondary" href="/api/v1/me/export" download="ledger-export.json">下载</a>
        </div>
        {me.canChangePassword && <form className="account-row" onSubmit={e => {
          e.preventDefault();
          void act(() => post("/me/password", { current: pw.current, new: pw.next }), "密码已修改。").then(() => setPw({ current: "", next: "" }));
        }}>
          <span><b>修改密码</b></span>
          <span className="account-inline">
            <input type="password" aria-label="当前密码" placeholder="当前密码" autoComplete="current-password" required value={pw.current}
              onChange={e => setPw({ ...pw, current: e.target.value })} />
            <input type="password" aria-label="新密码" placeholder="新密码（至少 10 位）" autoComplete="new-password" minLength={10} required value={pw.next}
              onChange={e => setPw({ ...pw, next: e.target.value })} />
            <button disabled={busy}>修改</button>
          </span>
        </form>}
        {me.role === "member" && <details className="account-danger">
          <summary>删除我的账本</summary>
          <p>会先撤销你连接的所有银行授权，再删除你在这里的全部数据，不能恢复。建议先导出。</p>
          <span className="account-inline">
            <input aria-label="确认删除" placeholder="输入：删除我的账本" value={confirm} onChange={e => setConfirm(e.target.value)} />
            <button type="button" className="danger" disabled={busy || confirm !== "删除我的账本"}
              onClick={() => act(async () => { await post("/me/delete", { confirm }); location.reload(); }, "已删除。")}>永久删除</button>
          </span>
        </details>}
      </section>
      {me.isAdmin && <AdminPanel />}
    </>
  );
}
