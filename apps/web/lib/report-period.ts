import type { Period } from "./data";

// The API supplies PT calendar dates. UTC arithmetic keeps both endpoints
// inclusive even in weeks when the clock changes.
const calendarDate = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric", month: "long", day: "numeric", timeZone: "UTC",
});

const monthDay = new Intl.DateTimeFormat("zh-CN", {
  month: "long", day: "numeric", timeZone: "UTC",
});

const WEEKDAYS = "日一二三四五六";
const weekday = (d: Date) => "（周" + WEEKDAYS[d.getUTCDay()] + "）";

export function reportPeriod({ from, through }: Period) {
  const start = new Date(from + "T00:00:00Z");
  const end = new Date(through + "T00:00:00Z");
  const days = (end.getTime() - start.getTime()) / 86_400_000 + 1;
  if (!Number.isInteger(days) || days < 1) return "报告日期待核实";
  const last = start.getUTCFullYear() === end.getUTCFullYear() ? monthDay : calendarDate;
  const first = calendarDate.format(start) + weekday(start);
  const dates = days === 1 ? first : first + " 至 " + last.format(end) + weekday(end);
  return dates + " · 共 " + days + " 天";
}
