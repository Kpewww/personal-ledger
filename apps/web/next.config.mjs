const origin = new URL(
  process.env.FINANCE_API_ORIGIN || "http://127.0.0.1:4100",
);
// Next emits inline hydration scripts for the static app shell. Development
// also uses eval for hot reload. Link loads its SDK and frame from Plaid.
const policy = [
  "frame-ancestors 'none'",
  "default-src 'self'",
  "object-src 'none'",
  "base-uri 'self'",
  "script-src 'self' 'unsafe-inline' https://cdn.plaid.com/link/v2/stable/link-initialize.js" +
    (process.env.NODE_ENV === "development" ? " 'unsafe-eval'" : ""),
  "script-src-attr 'none'",
  "style-src 'self' 'unsafe-inline'",
  "frame-src https://cdn.plaid.com",
  "connect-src 'self' https://sandbox.plaid.com https://production.plaid.com",
].join("; ");

export default {
  devIndicators: false,
  // 每次部署的版本号：页面定期和 /version 对比，发现新版本就自动刷新，不用手动重载页面
  env: { NEXT_PUBLIC_BUILD_ID: process.env.VERCEL_GIT_COMMIT_SHA || "dev" },
  poweredByHeader: false,
  async rewrites() {
    return [
      {
        source: "/api/v1/:path*",
        destination: origin.origin + "/api/v1/:path*",
      },
    ];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "Content-Security-Policy", value: policy },
          { key: "X-Frame-Options", value: "DENY" },
        ],
      },
      {
        source: "/api/v1/:path*",
        headers: [{ key: "Cache-Control", value: "private, no-store" }],
      },
    ];
  },
};
