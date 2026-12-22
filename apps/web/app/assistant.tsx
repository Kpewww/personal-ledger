"use client";
import { useEffect, useId, useRef, useState } from "react";
import { ApiError, post } from "../lib/data";
import { useStewardPosition } from "./use-steward-position";
import { EDGES, useStewardSize } from "./use-steward-size";

type Msg = { role: "user" | "assistant"; content: string };
type Reply = { reply: string; actions: { kind: string; summary: string }[]; version: string | null };

const KEY = "finance-assistant-chat";
const GREETING = "哪笔账需要调整？告诉我转账的用途、商户的类别，或哪个订阅已经停了。";

/** 管家对话：悬浮在右下角，平时是一个小按钮，点开是对话窗。用一句话改待核实事项。
 *  对话只存在本机浏览器里，每次把最近 20 条发给服务端。 */
export function Assistant({ reload }: { reload: () => Promise<void> | void }) {
  const [open, setOpen] = useState(false);
  const dialogId = useId();
  const dock = useStewardPosition();
  const box = useRef<HTMLElement>(null);
  const sizing = useStewardSize(dock.frame, box, dock.place);
  const [confirmClear, setConfirmClear] = useState(false);
  const [restored, setRestored] = useState(false);
  const closeButton = useRef<HTMLButtonElement>(null);
  const cancelClear = useRef<HTMLButtonElement>(null);
  const clearButton = useRef<HTMLButtonElement>(null);
  const wasOpen = useRef(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const launcher = useRef<HTMLButtonElement>(null);
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const list = useRef<HTMLDivElement>(null);

  useEffect(() => {
    try { const saved = JSON.parse(sessionStorage.getItem(KEY) || "[]"); if (Array.isArray(saved)) setMsgs(saved); }
    catch { /* 读不到就从头开始 */ }
    setRestored(true);
  }, []);
  useEffect(() => {
    if (!restored) return;
    try {
      if (msgs.length) sessionStorage.setItem(KEY, JSON.stringify(msgs.slice(-40)));
      else sessionStorage.removeItem(KEY);
    } catch { /* 忽略 */ }
    list.current?.scrollTo({ top: list.current.scrollHeight });
  }, [msgs, open, restored]);
  useEffect(() => {
    if (open) {
      const target = window.matchMedia("(pointer: coarse)").matches ? closeButton.current : input.current;
      target?.focus({ preventScroll: true });
    } else if (wasOpen.current) {
      launcher.current?.focus({ preventScroll: true });
    }
    wasOpen.current = open;
  }, [open]);
  useEffect(() => {
    if (!open) return;
    if (confirmClear) cancelClear.current?.focus({ preventScroll: true });
    function escape(e: KeyboardEvent) {
      if (e.key !== "Escape" || e.isComposing) return;
      if (confirmClear) {
        setConfirmClear(false);
        clearButton.current?.focus();
      } else setOpen(false);
    }
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [open, confirmClear]);

  async function send() {
    const content = text.trim();
    if (!content || busy || confirmClear) return;
    const next = [...msgs, { role: "user" as const, content: content.slice(0, 2000) }];
    setMsgs(next); setText(""); setBusy(true); setNote("");
    try {
      const r = await post<Reply>("/assistant/messages", { messages: next.slice(-20) });
      const done = r.actions.length ? "\n\n已修改：" + r.actions.map(a => a.summary).join("；") : "\n\n（这次没有修改任何规则）";
      setMsgs([...next, { role: "assistant", content: r.reply + done }]);
      await reload();   // 不论有没有改动都重新读取，看板总是最新的
    } catch (error) {
      setNote(error instanceof ApiError ? error.message : "暂时连不上管家，请稍后再试。");
      setMsgs(msgs); setText(content);
    } finally { setBusy(false); }
  }

  return (
    <div className="assistant-dock" ref={dock.frame} style={dock.style} data-open={open}>
      <section data-movable ref={box} style={sizing.style} id={dialogId} className="assistant" role="dialog" aria-label="和管家说" aria-hidden={!open}
        inert={!open ? true : undefined}>
        {/* 像浏览器窗口一样：拖四条边或四个角改大小，双击边框恢复默认大小 */}
        {EDGES.map(edge => edge === "nw"
          ? <div key={edge} className="assistant-resize nw" data-edge={edge} role="separator" tabIndex={open ? 0 : -1}
              aria-label="调整窗口大小：方向键改宽高，Home 恢复默认" title="拖动改大小 · 双击恢复默认"
              onKeyDown={sizing.onKeyDown} {...sizing.handle(edge)} />
          : <div key={edge} className={"assistant-resize " + edge} data-edge={edge} aria-hidden="true" {...sizing.handle(edge)} />)}
        <header>
          <div className="assistant-identity" role="group" tabIndex={open ? 0 : -1} aria-label="移动管家窗口，可用方向键移动，Home 键复位"
            title="拖动以移动窗口 · 方向键微调 · Home 复位" {...dock.handle}>
            <span className="assistant-grip" aria-hidden="true" />
            <img draggable={false} src="/steward.svg" width="40" height="40" alt="" />
            <h2>和管家说</h2>
          </div>
          <span className="assistant-tools">
            <button ref={clearButton} type="button" className="secondary" disabled={busy || !(msgs.length || text || note)}
              onClick={() => setConfirmClear(true)}>清空对话</button>
            <button ref={closeButton} type="button" className="assistant-close" aria-label="收起对话"
              onClick={() => { setConfirmClear(false); setOpen(false); }}>×</button>
          </span>
        </header>
        {confirmClear && <div className="assistant-confirm" role="group" aria-label="确认清空对话">
          <p>清空消息和草稿？已保存的记账规则会保留。</p>
          <button ref={cancelClear} type="button" onClick={() => { setConfirmClear(false); clearButton.current?.focus(); }}>取消</button>
          <button type="button" onClick={() => {
            setMsgs([]); setText(""); setNote(""); setConfirmClear(false); closeButton.current?.focus();
          }}>确认清空</button>
        </div>}
        <div className="assistant-log" ref={list} aria-live="polite">
          <p className="assistant-msg from-assistant">{GREETING}</p>
          {msgs.map((m, i) => <p key={i} className={"assistant-msg from-" + m.role}>{m.content}</p>)}
          {busy && <p className="assistant-msg from-assistant muted typing">正在处理<i /><i /><i /></p>}
        </div>
        {note && <p className="muted" role="alert">{note}</p>}
        <form className="assistant-form" onSubmit={e => { e.preventDefault(); void send(); }}>
          <textarea ref={input} aria-label="对管家说" rows={2} maxLength={2000} value={text} placeholder="例如：转给某人的 Zelle 是赠予"
            onChange={e => setText(e.target.value)}
            onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send(); } }} />
          <button type="submit" disabled={busy || confirmClear || !text.trim()}>发送</button>
        </form>
      </section>
      <button data-movable ref={launcher} type="button" className="assistant-launcher" aria-expanded={open} aria-controls={dialogId}
        aria-hidden={open} inert={open || undefined} {...dock.handle}
        title="打开账本管家 · 拖动可移位" aria-label="打开管家对话" onClick={e => {
          if (e.detail === 0 || !dock.suppressClick.current) setOpen(true);
          dock.suppressClick.current = false;
        }}>
        <img draggable={false} className="assistant-portrait" src="/steward.svg" width="34" height="34" alt="" />
        {busy && !open && <span className="assistant-dot" aria-hidden="true" />}
      </button>
    </div>
  );
}
