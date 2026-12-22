export type Period = { from: string; through: string };
export type Cents = number | null;
export type Total = {
  period: Period;
  categoryNetCents: Cents;
  zelleSplitCents: Cents;
  personalNetCents: Cents;
  coverage: string;
};
export type Point = {
  day: number;
  date: string | null;
  cumulativeCents: Cents;
  sampleCount: number;
};
export type Series = {
  id: string;
  label: string;
  sourceMonths: string[];
  points: Point[];
};
export type Category = {
  id: string;
  label: string;
  netCents: number;
  breakdown: { label: string; netCents: number }[];
};
export type DayItems = { date: string; items: { merchant: string; categoryId: string; amountCents: number; reason?: string }[] };
export type MonthCategories = {
  month: string;
  period: Period;
  coverage: string;
  categories: Category[];
  pieDenominatorCents: Cents;
  negativeCategoryNetCents: Cents;
  dayItems: DayItems[];
};
export type Spending = {
  categories: Category[];
  pieDenominatorCents: Cents;
  negativeCategoryNetCents: Cents;
  currentSeriesId: string;
  defaultOptionId: string;
  series: Series[];
  options: {
    id: string;
    label: string;
    seriesId: string | null;
    commonDays: number;
    unavailableReason: string | null;
  }[];
  dayItems?: DayItems[];
  incomeDays?: { date: string; totalCents: number; items: { merchant: string; amountCents: number }[] }[];
  pendingDays?: { date: string; totalCents: number; items: { merchant: string; amountCents: number; categoryId?: string | null }[] }[];
  monthCategories?: MonthCategories[];
};
export type Connection = {
  id: string;
  institution: string;
  status: string;
  coverage: Period | null;
  transactionSourceUpdatedAt: string | null;
  appLastSuccessfulReadAt: string | null;
  canRequestUpdate: boolean;
  accounts: {
    label: string;
    kind: string;
    positionCents: Cents;
    balanceAsOf: string | null;
    creditLimitCents?: number;
  }[];
};
export type Dashboard = {
  version: string;
  rulesVersion: string;
  sourceMode: "demo" | "verified_snapshot" | "connected";
  cutoff: string;
  includesPartialToday: boolean;
  week: Total;
  month: Total;
  year?: Total;
  recentDays?: { date: string; personalNetCents: Cents; coverage: string }[];
  balanceCoverage: string;
  outstandingCreditCardCents: Cents;
  creditOverpaymentCents: Cents;
  assetsCents: Cents;
  liabilitiesCents: Cents;
  netWorthCents: Cents;
  pendingCardChargesCents?: number;
  pendingCashChargesCents?: number;
  comparableNetWorthChangeCents: Cents;
  connections: Connection[];
  categoryPeriods?: Partial<Record<"week" | "year", {
    period: Period;
    coverage: string;
    categories: Category[];
    pieDenominatorCents: Cents;
  }>>;
  spending: Spending;
  issues: {
    kind: "pending" | "refund_unmatched" | "excluded" | "ownership" | "classification" | "coverage" | "balance" | "revision";
    text: string;
    amountCents: Cents;
    includedInSpending: boolean;
    currentImpactCents: Cents;
    occurredOn?: string;
    occurredAt?: string;
  }[];
  canAskGpt: boolean;
};
export type Subscription = {
  key?: string;
  name: string;
  amountCents: Cents;
  lastPostedOn: string | null;
  nextDueOn?: string | null;
  settled: boolean | null;
};
export type CancelledSubscription = { key?: string; name: string; endsOn: string | null; lastPostedOn?: string | null };
export type SubscriptionReviewItem = { key: string; name: string; text: string };
export type SubscriptionMarkRequest = {
  action: "stopped" | "active" | "ignore";
  key?: string;
  name?: string;
  cadence?: "monthly" | "annual";
  amountCents?: number;
};
export type Subs = {
  version: string;
  asOf: string;
  monthly: Subscription[];
  annual: Subscription[];
  cancelled: CancelledSubscription[];
  needsReview: string[];
  reviewItems?: SubscriptionReviewItem[];
};
export type Header = {
  id: string;
  kind: "weekly" | "monthly";
  period: Period;
  version: string;
  revision: number;
  approvedAt: string;
  title?: string;
  alertCount?: number;
};
export type Alert = {
  id: string;
  kind: "large_charge" | "duplicate_charge" | "new_merchant_large" | "subscription_price_change" | "refund_unmatched" | "category_spike";
  severity: "info" | "warn";
  text: string;
  amountCents: Cents;
  postedOn: string | null;
  merchant: string | null;
};
export type ReportBrief = {
  title: string;
  lede: string;
  sections: { slot: "spending" | "categories" | "subscriptions" | "watch" | "closing"; heading: string; body: string }[];
  generator: { kind: "rules" | "model"; model: string | null };
};
export type ReportJob = {
  id: string;
  kind: "weekly" | "monthly";
  period: Period;
  status: "plan_pending" | "generating" | "draft" | "check_failed" | "frozen" | "superseded";
  plan: { expectedCoverage: string; gaps: string[]; method: string };
  draft: { version: string; brief: ReportBrief; alerts: Alert[]; checks: string[] } | null;
  reportId: string | null;
  message: string | null;
  createdAt: string;
  updatedAt: string;
};
export type Report = {
  header: Header;
  dashboard: Dashboard;
  subscriptions: Subs;
  highlights: string[];
  extraSections: {
    kind: string;
    totals: Total;
    categories: Category[];
    comparableNetWorthChangeCents: Cents;
    notes: string[];
  }[];
  brief?: ReportBrief;
  alerts?: Alert[];
};
export type Answer = {
  id: string;
  origin: string;
  version: string;
  period: Period;
  question: string;
  answer: string;
  evidence: {
    label: string;
    valueCents: Cents;
    field: string;
    period: Period;
  }[];
};
const usd = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
});
export const money = (v: Cents | undefined) =>
  v == null ? "未提供" : usd.format(v / 100);
/** 额度这类整数金额不显示分：$12,000；有零头时保留两位。 */
export const moneyRound = (v: number) =>
  v % 100 === 0 ? "$" + (v / 100).toLocaleString("en-US") : usd.format(v / 100);
export const period = (p: Period) => p.from + " 至 " + p.through;
export const percent = (n: number, d: number) =>
  ((100 * n) / d).toFixed(1) + "%";
export const stamp = (s: string | null) =>
  !s
    ? "未提供"
    : s.length === 10
      ? s
      : new Intl.DateTimeFormat("zh-CN", {
          timeZone: "America/Los_Angeles",
          dateStyle: "short",
          timeStyle: "medium",
          hour12: false,
        }).format(new Date(s)) + " PT";
/** 待入账发生时间：有时间点时显示 “11/24 14:03”（美西时间），只有日期时显示 “11/24”。 */
export const whenShort = (on?: string, at?: string) => {
  if (at && !Number.isNaN(Date.parse(at))) return new Intl.DateTimeFormat("zh-CN", { timeZone: "America/Los_Angeles", month: "numeric", day: "numeric",
    hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(at));
  if (on) return `${Number(on.slice(5, 7))}/${Number(on.slice(8, 10))}`;
  return "";
};
/** 本地时间，精确到秒（例如 14:03:27），用于“上次刷新”。 */
export const clock = (d: Date) =>
  d.toLocaleTimeString("zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });
export const coverage = (s: string) =>
  ({ complete: "覆盖完整", partial: "部分覆盖", unavailable: "覆盖未知" })[s] ??
  s;
export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}
export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch("/api/v1" + path, {
    ...init,
    cache: "no-store",
    credentials: "same-origin",
  });
  if (!res.ok) {
    const error = await res.json().catch(() => null);
    if (res.status === 401 || res.status === 403)
      window.dispatchEvent(new Event("finance-private-session-ended"));
    throw new ApiError(res.status, error?.message || "暂时无法读取，请重试。");
  }
  return res.status === 204 ? (undefined as T) : res.json();
}
export const post = <T>(
  path: string,
  body: unknown,
  key = crypto.randomUUID(),
) =>
  api<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "Idempotency-Key": key },
    body: JSON.stringify(body),
  });
export async function snapshot(signal: AbortSignal) {
  for (let attempt = 0; ; attempt++) {
    const dashboard = await api<Dashboard>("/dashboard", { signal });
    try {
      const subscriptions = await api<Subs>(
        "/subscriptions?version=" + encodeURIComponent(dashboard.version),
        { signal },
      );
      if (subscriptions.version !== dashboard.version)
        throw new ApiError(409, "快照已更新，请重新读取。");
      return { dashboard, subscriptions };
    } catch (error) {
      if (attempt || !(error instanceof ApiError) || error.status !== 409)
        throw error;
    }
  }
}
export type EvidenceTokenStatus = {
  configured: boolean;
  createdAt: string | null;
  lastUsedAt: string | null;
  emails: { parsed: number; notOrder: number; failed: number };
};
export type EvidenceTokenIssued = { token: string; endpoint: string; script: string; createdAt: string };
export type WidgetTokenStatus = { configured: boolean; createdAt: string | null; lastUsedAt: string | null };
export type WidgetTokenIssued = { token: string; endpoint: string; createdAt: string };

// ---------- 账号、朋友与管理员 ----------
export type Me = {
  userId: string; username: string; role: "owner" | "member"; isAdmin: boolean; aiConsent: boolean | null;
  canChangePassword: boolean; bankLimit: number | null; banksUsed: number; pendingRequests: ("join" | "bank")[];
};
export type AccessRequest = {
  id: string; kind: "join" | "bank"; username: string; userId: string | null; note: string | null;
  status: "pending" | "approved" | "rejected"; createdAt: string; decidedAt: string | null;
};
export type InviteCreated = { id: string; url: string; expiresAt: string };
export type InviteRow = { id: string; createdAt: string; expiresAt: string; status: "open" | "used" | "expired" | "revoked"; usedBy: string | null };
export type AdminUser = {
  userId: string; username: string; role: "owner" | "member"; createdAt: string | null; disabled: boolean; banks: number;
  bankLimit: number | null; aiConsent: boolean | null; aiUsageToday: number; aiUsage30d: number; lastLoginAt: string | null;
  aiTodayPercent?: number; aiMonthPercent?: number;
  aiToday?: Partial<Record<"classify" | "receipt" | "report" | "chat", { used: number; limit: number }>>;
};
export type AdminUsers = {
  users: AdminUser[]; activeMembers: number; maxMembers: number; bankLimitPerMember: number;
  banksTotal?: number; bankBudget?: number;
};
