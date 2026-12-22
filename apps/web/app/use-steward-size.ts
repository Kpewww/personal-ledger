"use client";

import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent, type RefObject } from "react";

type Size = { w: number; h: number };
type Point = { x: number; y: number };
export type Edge = "n" | "s" | "e" | "w" | "ne" | "nw" | "se" | "sw";
export const EDGES: Edge[] = ["n", "s", "e", "w", "ne", "nw", "se", "sw"];
const MIN: Size = { w: 300, h: 300 };
const key = "steward-window-box";

/** 像浏览器窗口那样拖边或拖角改大小：拖哪条边，就只动那条边，对面的边不动。
 *  大小记在本机；位置仍由 useStewardPosition 按“可移动范围的比例”保存，这里改完大小后同步换算位置。 */
export function useStewardSize(frame: RefObject<HTMLDivElement | null>, box: RefObject<HTMLElement | null>,
  place: (p: Point) => void) {
  const [size, setSize] = useState<Size | null>(null);   // null：用样式表里的默认大小
  const drag = useRef<{ id: number; edge: Edge; start: Point; l: number; t: number; w: number; h: number; fw: number; fh: number } | null>(null);
  const latest = useRef<Size | null>(null);

  useEffect(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(key) || "null");
      if (Number.isFinite(saved?.w) && Number.isFinite(saved?.h)) {
        latest.current = { w: Math.max(MIN.w, saved.w), h: Math.max(MIN.h, saved.h) };
        setSize(latest.current);
      }
    } catch { /* Size is optional. */ }
  }, []);

  function measure() {
    if (!frame.current || !box.current) return null;
    const f = frame.current.getBoundingClientRect(), b = box.current.getBoundingClientRect();
    return { l: b.left - f.left, t: b.top - f.top, w: b.width, h: b.height, fw: f.width, fh: f.height };
  }
  function apply(edge: Edge, r: NonNullable<ReturnType<typeof measure>>, dx: number, dy: number) {
    const fit = (v: number, lo: number, hi: number) => Math.max(Math.min(lo, hi), Math.min(hi, v));
    let { l, t, w, h } = r;
    if (edge.includes("e")) w = fit(w + dx, MIN.w, r.fw - l);
    if (edge.includes("w")) { const nw = fit(w - dx, MIN.w, l + w); l += w - nw; w = nw; }
    if (edge.includes("s")) h = fit(h + dy, MIN.h, r.fh - t);
    if (edge.includes("n")) { const nh = fit(h - dy, MIN.h, t + h); t += h - nh; h = nh; }
    latest.current = { w: Math.round(w), h: Math.round(h) };
    setSize(latest.current);
    place({ x: r.fw - w > 0.5 ? l / (r.fw - w) : 0, y: r.fh - h > 0.5 ? t / (r.fh - h) : 0 });
  }
  function save() {
    try {
      if (latest.current) localStorage.setItem(key, JSON.stringify(latest.current)); else localStorage.removeItem(key);
    } catch { /* Private browsing. */ }
  }
  function reset() {
    latest.current = null;
    setSize(null);
    save();
  }

  const handle = (edge: Edge) => ({
    onPointerDown(e: PointerEvent<HTMLElement>) {
      if (!e.isPrimary || e.button !== 0) return;
      const r = measure();
      if (!r) return;
      e.preventDefault();
      e.stopPropagation();
      drag.current = { id: e.pointerId, edge, start: { x: e.clientX, y: e.clientY }, ...r };
      e.currentTarget.setPointerCapture(e.pointerId);
      document.documentElement.dataset.stewardResizing = edge;
    },
    onPointerMove(e: PointerEvent<HTMLElement>) {
      const d = drag.current;
      if (!d || d.id !== e.pointerId) return;
      apply(d.edge, d, e.clientX - d.start.x, e.clientY - d.start.y);
    },
    onPointerUp: end, onPointerCancel: end, onLostPointerCapture: end,
    onDoubleClick: reset,
  });
  function end(e: PointerEvent<HTMLElement>) {
    if (drag.current?.id !== e.pointerId) return;
    drag.current = null;
    delete document.documentElement.dataset.stewardResizing;
    save();
  }
  /** 键盘：把手获得焦点后，→ 变宽、← 变窄、↓ 变高、↑ 变矮，Home 恢复默认大小。
   *  往有空间的一侧伸缩（窗口贴着右下角时就往左上长）。 */
  function onKeyDown(e: KeyboardEvent<HTMLElement>) {
    const grow: Record<string, Point> = { ArrowLeft: { x: -24, y: 0 }, ArrowRight: { x: 24, y: 0 },
      ArrowUp: { x: 0, y: -24 }, ArrowDown: { x: 0, y: 24 } };
    if (e.key === "Home") { e.preventDefault(); reset(); return; }
    const g = grow[e.key];
    const r = measure();
    if (!g || !r) return;
    e.preventDefault();
    const east = r.fw - r.l - r.w > 1, south = r.fh - r.t - r.h > 1;
    apply(((south ? "s" : "n") + (east ? "e" : "w")) as Edge, r, east ? g.x : -g.x, south ? g.y : -g.y);
    save();
  }

  const style = (size ? { "--chat-width": size.w + "px", "--chat-height": size.h + "px" } : {}) as CSSProperties;
  return { style, handle, onKeyDown, reset };
}
