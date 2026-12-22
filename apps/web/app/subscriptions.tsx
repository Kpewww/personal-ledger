"use client";
import { useState } from "react";
import { api, ApiError, money, post, type Subs, type Subscription, type SubscriptionMarkRequest } from "../lib/data";

const readonly = process.env.NEXT_PUBLIC_READONLY_DEMO === "1";

function statusOf(sub: Subscription, asOf: string, group: "monthly" | "annual") {
  if (sub.settled === true) return { cls: "yes", text: "已扣款" };
  if (sub.settled === false && sub.nextDueOn && sub.nextDueOn > asOf)
    return { cls: "", text: `${sub.nextDueOn.slice(5).replace("-", "/")} 扣款` };
  if (sub.settled === false) return { cls: "no", text: group === "monthly" ? "本月未见扣款" : "本年未见扣款" };
  return { cls: "", text: "待核实" };
}

/** 订阅：月付、年付、已停和待确认。每一行都可以手动标记（已停 / 不是订阅 / 是订阅），也可以手动添加。 */
export function Subscriptions({ s, reload }: { s: Subs; reload?: () => Promise<void> | void }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [adding, setAdding] = useState(false);
  const canMark = !readonly && !!reload;

  async function mark(body: SubscriptionMarkRequest, done: string) {
    setBusy(true); setNote("");
    try {
      await post("/subscriptions/marks", body);
      setNote(done);
      await reload?.();
    } catch (error) {
      setNote(error instanceof ApiError ? error.message : "暂时无法保存，请稍后再试。");
    } finally { setBusy(false); }
  }
  async function unmark(key: string, name: string) {
    setBusy(true); setNote("");
    try {
      await api(`/subscriptions/marks/${encodeURIComponent(key)}`, { method: "DELETE" });
      setNote(`已撤销对 ${name} 的标记，恢复自动判断。`);
      await reload?.();
    } catch { setNote("暂时无法撤销，请稍后再试。"); }
    finally { setBusy(false); }
  }
  async function add(form: HTMLFormElement) {
    const data = new FormData(form);
    const name = String(data.get("name") || "").trim();
    const dollars = Number(data.get("amount") || 0);
    if (!name) { setNote("请填写订阅名称（和银行账单上的商户名一致，才能对上扣款）。"); return; }
    await mark({ action: "active", name, cadence: data.get("cadence") === "annual" ? "annual" : "monthly",
      ...(dollars > 0 ? { amountCents: Math.round(dollars * 100) } : {}) }, `已添加 ${name}。`);
    form.reset(); setAdding(false);
  }

  return (
    <>
      <div className="section-title">
        <h2>订阅</h2>
        <small>截至 {s.asOf}</small>
      </div>
      {note && <p className="muted" role="status">{note}</p>}
      {(["monthly", "annual"] as const).map((group) => (
        <section className="panel" key={group}>
          <h3>{group === "monthly" ? "月付" : "年付"} <small>{s[group].length} 项</small></h3>
          <div className="tablebox">
            <table>
              <thead>
                <tr>
                  {["订阅名称", "金额", "上次扣款", group === "monthly" ? "本月" : "本年", ...(canMark ? ["标记"] : [])]
                    .map((h) => <th key={h}>{h}</th>)}
                </tr>
              </thead>
              <tbody>
                {s[group].map((sub, i) => {
                  const st = statusOf(sub, s.asOf, group);
                  return (
                    <tr key={sub.key ?? i}>
                      <td>{sub.name}</td>
                      <td>{money(sub.amountCents)}</td>
                      <td>{sub.lastPostedOn ?? "未知"}</td>
                      <td><span className={"status " + st.cls}>{st.text}</span></td>
                      {canMark && <td className="sub-actions">
                        {sub.key && <>
                          <button type="button" className="secondary" disabled={busy}
                            onClick={() => mark({ action: "stopped", key: sub.key }, `已把 ${sub.name} 标为已停。`)}>已停</button>
                          <button type="button" className="secondary" disabled={busy}
                            onClick={() => mark({ action: "ignore", key: sub.key }, `已把 ${sub.name} 标为不是订阅。`)}>不是订阅</button>
                        </>}
                      </td>}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {s[group].length === 0 && <p>暂无记录</p>}
        </section>
      ))}
      <section className="panel">
        <h3><span className="status cancelled">已停 / 已取消</span></h3>
        {s.cancelled.map((c, i) => (
          <p className="row" key={c.key ?? i}>
            {c.name}
            <span>
              {c.endsOn ? "结束于 " + c.endsOn : c.lastPostedOn ? "最后扣款 " + c.lastPostedOn : "结束日未知"}
              {canMark && c.key && <>
                {" "}<button type="button" className="secondary" disabled={busy}
                  onClick={() => mark({ action: "active", key: c.key, name: c.name }, `已把 ${c.name} 标为仍在订阅。`)}>还在订</button>
                {" "}<button type="button" className="secondary" disabled={busy}
                  onClick={() => unmark(c.key!, c.name)}>撤销标记</button>
              </>}
            </span>
          </p>
        ))}
        {!s.cancelled.length && <p>暂无记录</p>}
        {s.needsReview.length > 0 && (
          <>
            <h3>待确认</h3>
            {(s.reviewItems ?? s.needsReview.map((text) => ({ key: "", name: "", text }))).map((item, i) => (
              <div className="row sub-review" key={item.key || i}>
                <span>{item.text}</span>
                {canMark && item.key && <span className="sub-actions">
                  <button type="button" disabled={busy}
                    onClick={() => mark({ action: "active", key: item.key, name: item.name, cadence: "monthly" }, `已确认 ${item.name} 是月付订阅。`)}>是月付</button>
                  <button type="button" className="secondary" disabled={busy}
                    onClick={() => mark({ action: "active", key: item.key, name: item.name, cadence: "annual" }, `已确认 ${item.name} 是年付订阅。`)}>是年付</button>
                  <button type="button" className="secondary" disabled={busy}
                    onClick={() => mark({ action: "stopped", key: item.key, name: item.name }, `已把 ${item.name} 标为已停。`)}>已停</button>
                  <button type="button" className="secondary" disabled={busy}
                    onClick={() => mark({ action: "ignore", key: item.key }, `已把 ${item.name} 标为不是订阅。`)}>不是订阅</button>
                </span>}
              </div>
            ))}
          </>
        )}
      </section>
      {canMark && (
        <section className="panel">
          <h3>手动添加订阅</h3>
          {!adding ? (
            <button type="button" className="secondary" onClick={() => setAdding(true)}>添加一个没被识别出来的订阅</button>
          ) : (
            <form className="sub-add" onSubmit={(e) => { e.preventDefault(); void add(e.currentTarget); }}>
              <label>名称（和账单上的商户名一致）<input name="name" maxLength={80} required /></label>
              <label>周期
                <select name="cadence" defaultValue="monthly">
                  <option value="monthly">月付</option>
                  <option value="annual">年付</option>
                </select>
              </label>
              <label>金额（美元，可不填）<input name="amount" type="number" min="0" step="0.01" /></label>
              <button type="submit" disabled={busy}>添加</button>
              <button type="button" className="secondary" onClick={() => setAdding(false)}>取消</button>
            </form>
          )}
        </section>
      )}
    </>
  );
}
