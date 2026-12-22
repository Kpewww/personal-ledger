"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, post, type Connection } from "../lib/data";

type Session = { linkToken: string; connectionId: string | null; mode: "create" | "update"; environment: "sandbox" | "production"; expiration: string };
type Handler = { open(): void; destroy(): void };
type Sdk = { create(options: {token:string; receivedRedirectUri?:string; onSuccess(token:string|null):void; onExit(error:unknown):void}): Handler };
declare global { interface Window { Plaid?: Sdk } }
const storageKey = "finance-link-session";
let loading: Promise<Sdk> | undefined;
function sdk() {
  if (window.Plaid) return Promise.resolve(window.Plaid);
  if (!loading) loading = new Promise<Sdk>((resolve,reject) => {
    const script = document.createElement("script");
    script.src = "https://cdn.plaid.com/link/v2/stable/link-initialize.js";
    script.onload = () => window.Plaid ? resolve(window.Plaid) : reject(Error("授权窗口加载失败"));
    script.onerror = () => reject(Error("无法加载授权窗口，请重试"));
    document.head.appendChild(script);
  }).catch(e => { loading = undefined; throw e; });
  return loading;
}
type Completion = {publicToken:string} | {connectionId:string};
type Pending = { payload:Completion; key:ReturnType<typeof crypto.randomUUID>; jobId?:string };
export function BankLink({ connections, reload }: { connections:Connection[]; reload:()=>Promise<void> }) {
  const [session,setSession] = useState<Session|null>(null);
  const [note,setNote] = useState("");
  const [busy,setBusy] = useState(false);
  const [redirect,setRedirect] = useState<string>();
  const pending = useRef<Pending|null>(null);
  const alive = useRef(false);
  useEffect(() => {
    alive.current = true;
    if (new URL(location.href).searchParams.has("oauth_state_id")) {
      try {
        const saved:Session = JSON.parse(sessionStorage.getItem(storageKey) || "null");
        if (!saved?.linkToken || !(Date.parse(saved.expiration) > Date.now())) throw Error();
        setRedirect(location.href);
        setSession(saved);
      } catch { setNote("授权会话已过期，请重新连接。"); sessionStorage.removeItem(storageKey); }
    }
    const clear = () => sessionStorage.removeItem(storageKey);
    window.addEventListener("finance-private-session-ended", clear);
    return () => { alive.current = false; pending.current = null; window.removeEventListener("finance-private-session-ended",clear); };
  }, []);
  const finish = useCallback(async (action:Pending) => {
    setBusy(true);
    try {
      if (!action.jobId) {
        const result = await post<{job:{id:string}}>("/connections/exchange",action.payload,action.key);
        action.jobId = result.job.id;
      }
      for (let attempt=0; attempt<20 && alive.current; attempt++) {
        const job = await api<{status:string} >("/sync-jobs/"+encodeURIComponent(action.jobId));
        if (!alive.current) return;
        if (job.status !== "queued" && job.status !== "running") {
          pending.current=null;
          setNote(job.status === "failed" ? "同步失败，请查看连接状态。" : "授权已完成。");
          await reload(); return;
        }
        setNote("授权完成，正在同步…");
        await new Promise(resolve=>setTimeout(resolve,1000));
      }
      if (alive.current) setNote("同步仍在进行，可继续查询。");
    } catch (e) {
      if (e instanceof ApiError && [400,401,403,404,409].includes(e.status)) pending.current=null;
      if (alive.current) {
        const exchangeConflict = !action.jobId && e instanceof ApiError && e.status === 409;
        setNote(exchangeConflict ? e.message :
          pending.current ? "暂时无法确认结果，可重试同一次请求。" : "授权未完成，请重新连接。");
      }
    } finally { if (alive.current) setBusy(false); }
  },[reload]);
  useEffect(()=>{
    if (!session) return;
    let disposed=false;
    let handler:Handler|undefined;
    const close = () => {
      sessionStorage.removeItem(storageKey); setSession(null); setRedirect(undefined);
      if (redirect) history.replaceState(null,"",location.pathname+"#overview");
    };
    sdk().then(plaid=>{
      if (disposed) return;
      handler=plaid.create({token:session.linkToken, receivedRedirectUri:redirect,
        onExit:err=>{if (!disposed) {close();setNote(err ? "授权中断，请重新连接。" : "已退出授权。");}},
        onSuccess:token=>{
          if (disposed || pending.current) return;
          close();
          const payload = session.mode==="update" && session.connectionId ? {connectionId:session.connectionId} : token ? {publicToken:token} : null;
          if (!payload) {setNote("缺少授权结果，请重新连接。");return;}
          const action={payload,key:crypto.randomUUID()};
          pending.current=action; void finish(action);
        }});
      handler.open();
    }).catch(()=>{if (!disposed) {close();setNote("无法打开 Plaid，请稍后重试。");}});
    return ()=>{disposed=true;handler?.destroy();};
  },[session,redirect,finish]);
  async function start(id?:string) {
    setBusy(true);
    try {
      const s = await post<Session>("/connections/link-token",id ? {connectionId:id} : {});
      if (!alive.current) return;
      if (s.connectionId !== (id ?? null) || s.mode !== (id ? "update" : "create")) throw Error();
      setNote(s.environment==="sandbox" ? "Plaid 测试环境" : "Plaid 银行授权");
      sessionStorage.setItem(storageKey,JSON.stringify(s));setSession(s);
    } catch { if (alive.current) setNote("暂不能连接银行，请稍后重试。"); }
    finally { if (alive.current) setBusy(false); }
  }
  async function remove(c:Connection) {
    if (!window.confirm("撤销 "+c.institution+" 的授权？后续看板将移除这个连接，历史报告仍可查看。")) return;
    setBusy(true);
    try { await api("/connections/"+encodeURIComponent(c.id),{method:"DELETE"}); setNote("已撤销连接。"); await reload(); }
    catch {setNote("未能确认撤销结果，请刷新看板。");}
    finally {setBusy(false);}
  }
  const locked=busy || !!session || !!pending.current;
  return <section className="panel"><header><h2>银行连接</h2><button disabled={locked} onClick={()=>void start()}>连接银行</button></header>
    {connections.map(c=><div className="row" key={c.id}>{c.institution}<span>
      <button disabled={locked} onClick={()=>void start(c.id)}>重新连接</button>
      <button disabled={locked} onClick={()=>void remove(c)}>撤销连接</button></span></div>)}
    {note && <p role="status">{note}</p>}
    {pending.current && !busy && <button onClick={()=>pending.current && void finish(pending.current)}>继续查询或重试</button>}
  </section>;
}
