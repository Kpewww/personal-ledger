import type { Metadata, Viewport } from "next";
import "./style.css";
export const metadata: Metadata = {
  title: "个人账本 · 资产简报",
  description: "个人消费、订阅与资产简报",
  manifest: "/manifest.webmanifest",
  appleWebApp: { capable: true, title: "个人账本", statusBarStyle: "default" },
  icons: { icon: { url: "/icon.svg?v=owl", type: "image/svg+xml" }, apple: "/apple-icon.png?v=owl" },
};
export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#f7f4ee" },
    { media: "(prefers-color-scheme: dark)", color: "#14171c" },
  ],
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
};
export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-CN">
      <body>{children}</body>
    </html>
  );
}
