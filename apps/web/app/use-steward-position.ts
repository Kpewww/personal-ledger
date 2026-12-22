"use client";

import { useEffect, useRef, useState, type CSSProperties, type PointerEvent, type KeyboardEvent } from "react";

type Point = { x: number; y: number };
const home = { x: 1, y: 1 };
const key = "steward-window-position";
const clamp = (n: number) => Math.max(0, Math.min(1, n));

// Store a fraction of the available travel, so rotation and resizing keep the whole window in view.
export function useStewardPosition() {
  const frame = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState<Point>(home);
  const drag = useRef<{ id: number; start: Point; origin: Point; travel: Point; moved: boolean } | null>(null);
  const suppressClick = useRef(false);
  const latest = useRef(home);

  useEffect(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(key) || "null");
      if (Number.isFinite(saved?.x) && Number.isFinite(saved?.y)) {
        latest.current = { x: clamp(saved.x), y: clamp(saved.y) };
        setPosition(latest.current);
      }
    } catch { /* Position is optional. */ }
    const viewport = window.visualViewport;
    const fit = () => {
      if (!frame.current || !viewport) return;
      const inset = Math.max(0, window.innerHeight - viewport.height - viewport.offsetTop);
      const style = frame.current.style;
      style.setProperty("--viewport-top", viewport.offsetTop + "px");
      style.setProperty("--keyboard-inset", inset + "px");
    };
    fit();
    viewport?.addEventListener("resize", fit);
    viewport?.addEventListener("scroll", fit);
    return () => {
      viewport?.removeEventListener("resize", fit);
      viewport?.removeEventListener("scroll", fit);
    };
  }, []);

  function move(p: Point) {
    latest.current = p;
    setPosition(p);
  }
  function save() {
    try { localStorage.setItem(key, JSON.stringify(latest.current)); } catch { /* Private browsing. */ }
  }
  function travel(handle: HTMLElement) {
    const tile = handle.closest<HTMLElement>("[data-movable]");
    if (!tile || !frame.current) return null;
    return { x: frame.current.clientWidth - tile.offsetWidth, y: frame.current.clientHeight - tile.offsetHeight };
  }
  function onPointerDown(e: PointerEvent<HTMLElement>) {
    if (!e.isPrimary || e.button !== 0) return;
    suppressClick.current = false;
    const room = travel(e.currentTarget);
    if (!room) return;
    drag.current = { id: e.pointerId, start: { x: e.clientX, y: e.clientY }, origin: latest.current, travel: room, moved: false };
    e.currentTarget.setPointerCapture(e.pointerId);
  }
  function onPointerMove(e: PointerEvent<HTMLElement>) {
    const d = drag.current;
    if (!d || d.id !== e.pointerId) return;
    const dx = e.clientX - d.start.x, dy = e.clientY - d.start.y;
    if (!d.moved && Math.hypot(dx, dy) < 6) return;
    d.moved = true;
    move({ x: d.travel.x > 0 ? clamp(d.origin.x + dx / d.travel.x) : d.origin.x,
      y: d.travel.y > 0 ? clamp(d.origin.y + dy / d.travel.y) : d.origin.y });
  }
  function endDrag(e: PointerEvent<HTMLElement>) {
    if (drag.current?.id !== e.pointerId) return;
    suppressClick.current = drag.current.moved;
    if (drag.current.moved) save();
    drag.current = null;
  }
  function onKeyDown(e: KeyboardEvent<HTMLElement>) {
    const room = travel(e.currentTarget);
    if (!room) return;
    const delta: Record<string, Point> = { ArrowLeft: { x: -24, y: 0 }, ArrowRight: { x: 24, y: 0 },
      ArrowUp: { x: 0, y: -24 }, ArrowDown: { x: 0, y: 24 } };
    if (e.key !== "Home" && !delta[e.key]) return;
    e.preventDefault();
    const step = delta[e.key];
    move(e.key === "Home" ? home : { x: clamp(latest.current.x + step.x / Math.max(1, room.x)),
      y: clamp(latest.current.y + step.y / Math.max(1, room.y)) });
    save();
  }
  return {
    frame, style: { "--dock-x": position.x * 100 + "%", "--dock-y": position.y * 100 + "%" } as CSSProperties,
    place(p: Point) { move({ x: clamp(p.x), y: clamp(p.y) }); save(); },
    handle: { onPointerDown, onPointerMove, onPointerUp: endDrag, onPointerCancel: endDrag, onLostPointerCapture: endDrag, onKeyDown },
    suppressClick,
  };
}
