import type { MetadataRoute } from "next";
export default function manifest(): MetadataRoute.Manifest {
  return {
    id: "/",
    name: "个人账本 · 资产简报",
    short_name: "个人账本",
    lang: "zh-CN",
    start_url: "/",
    display: "standalone",
    background_color: "#f4faff",
    theme_color: "#f4faff",
    icons: [
      { src: "/ledger-192.png?v=owl", sizes: "192x192", type: "image/png" },
      {
        src: "/ledger-512.png?v=owl",
        sizes: "512x512",
        type: "image/png",
        purpose: "maskable",
      },
    ],
  };
}
