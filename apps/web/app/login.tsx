"use client";
import { useState } from "react";
import { ApiError, post } from "../lib/data";

/** 凭邀请链接注册：管理员发来的链接带 ?invite=。名额满了时服务端返回 202，提示已向管理员申请。 */
function Register({ invite }: { invite: string }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const leave = () => { const u = new URL(location.href); u.searchParams.delete("invite"); history.replaceState(null, "", u); };
  return <section className="panel brief register">
    <h2>用邀请链接注册</h2>
    <p className="muted">设一个用户名和密码，以后用它们登录。你的账本只有你自己能看到。</p>
    <form onSubmit={async event => {
      event.preventDefault();
      if (busy) return;
      if (password !== again) { setMessage("两次输入的密码不一样。"); return; }
      setBusy(true); setMessage("");
      try {
        const r = await post<{ status?: string; message?: string }>("/session/register",
          { invite, username: username.trim().toLowerCase(), password });
        leave();
        if (r?.status === "pending") { setMessage(r.message ?? "已向管理员发出申请。"); setBusy(false); return; }
        setMessage("注册好了，正在打开账本…");
        location.reload();
      } catch (error) {
        const e = error instanceof ApiError ? error : null;
        setMessage(e?.status === 401 ? "邀请链接无效、已过期或已经用过，请向管理员要一个新的。"
          : e?.status === 429 ? "尝试太多次，请稍后再试。" : e?.message || "暂时无法注册，请稍后重试。");
        setBusy(false);
      }
    }}>
      <label>用户名（3–32 位小写字母、数字或 . _ -） <input autoComplete="username" required minLength={3} maxLength={32}
        pattern="[A-Za-z0-9._\-]{3,32}" value={username} onChange={event => setUsername(event.target.value)} /></label>
      <label>密码（至少 10 位） <input type="password" autoComplete="new-password" required minLength={10} value={password}
        onChange={event => setPassword(event.target.value)} /></label>
      <label>再输一次密码 <input type="password" autoComplete="new-password" required minLength={10} value={again}
        onChange={event => setAgain(event.target.value)} /></label>
      <button disabled={busy}>{busy ? "注册中…" : "注册"}</button>
    </form>
    <p role="status">{message}</p>
    <button type="button" className="secondary" onClick={() => { leave(); location.reload(); }}>我已经有账号，去登录</button>
  </section>;
}

/** 凭管理员给的重置链接设新密码（?reset=）。 */
function ResetPassword({ code }: { code: string }) {
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const leave = () => { const u = new URL(location.href); u.searchParams.delete("reset"); history.replaceState(null, "", u); };
  return <section className="panel brief register">
    <h2>设新密码</h2>
    <form onSubmit={async event => {
      event.preventDefault();
      if (busy) return;
      if (password !== again) { setMessage("两次输入的密码不一样。"); return; }
      setBusy(true); setMessage("");
      try {
        await post("/session/reset", { code, password });
        leave();
        setMessage("密码已重置，正在打开账本…");
        location.reload();
      } catch (error) {
        const e = error instanceof ApiError ? error : null;
        setMessage(e?.status === 401 ? "重置链接无效、已过期或已经用过，请向管理员要一个新的。"
          : e?.status === 429 ? "尝试太多次，请稍后再试。" : e?.message || "暂时无法重置，请稍后重试。");
        setBusy(false);
      }
    }}>
      <label>新密码（至少 10 位） <input type="password" autoComplete="new-password" required minLength={10} value={password}
        onChange={event => setPassword(event.target.value)} /></label>
      <label>再输一次新密码 <input type="password" autoComplete="new-password" required minLength={10} value={again}
        onChange={event => setAgain(event.target.value)} /></label>
      <button disabled={busy}>{busy ? "提交中…" : "设新密码"}</button>
    </form>
    <p role="status">{message}</p>
  </section>;
}

/** 登录：用户名密码为主（账号在服务端配置，或凭邀请注册），邮件登录链接作为备用。 */
export function Login() {
  const params = typeof window !== "undefined" ? new URLSearchParams(location.search) : null;
  const invite = params?.get("invite"), reset = params?.get("reset");
  if (reset) return <ResetPassword code={reset} />;
  if (invite) return <Register invite={invite} />;
  return <PasswordLogin />;
}

function PasswordLogin() {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  return <section className="panel brief">
    <h2>登录私人账本</h2>
    <form onSubmit={async event => {
      event.preventDefault();
      if (busy) return;
      setBusy(true);
      setMessage("");
      try {
        await post("/session/password", { username: username.trim(), password });
        setMessage("已登录，正在打开账本…");
        location.reload();
      } catch (error) {
        const status = error instanceof ApiError ? error.status : 0;
        setMessage(status === 401 ? "用户名或密码不对。"
          : status === 429 ? "尝试太多次，请稍后再试。" : "暂时无法登录，请稍后重试。");
        setBusy(false);
      }
    }}>
      <label>用户名 <input autoComplete="username" required value={username}
        onChange={event => setUsername(event.target.value)} /></label>
      <label>密码 <input type="password" autoComplete="current-password" required value={password}
        onChange={event => setPassword(event.target.value)} /></label>
      <button disabled={busy}>{busy ? "登录中…" : "登录"}</button>
      <small className="muted">忘了密码？请联系管理员要一个重置密码的链接。</small>
    </form>
    <details className="email-login">
      <summary>用邮件登录</summary>
      <form onSubmit={async event => {
        event.preventDefault();
        if (busy) return;
        setBusy(true);
        setMessage("");
        try {
          await post("/session/link", { email: email.trim() });
          setMessage("如果这是账本授权的邮箱，请查收登录链接。链接在 15 分钟内有效。");
        } catch (error) {
          setMessage(error instanceof ApiError && error.status === 429
            ? "请求较频繁，请稍后再试。" : "暂时无法发送登录请求，请稍后重试。");
        } finally { setBusy(false); }
      }}>
        <label>邮箱地址 <input type="email" autoComplete="email" required value={email}
          onChange={event => setEmail(event.target.value)} /></label>
        <button disabled={busy}>{busy ? "发送中…" : "发送登录链接"}</button>
      </form>
    </details>
    <p role="status">{message}</p>
  </section>;
}
