import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";
import path from "path";

const PROXY_PATHS = [
  "/api",
  "/data",
  "/auth",
  "/sessions",
  "/settings/llm",
  "/settings/data-sources",
  "/settings/custom-providers",
  "/channels",
  "/mandate",
  "/live",
  "/upload",
  "/shadow-reports",
  "/scheduled-runs",
  "/options",
];

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const apiTarget = env.VITE_API_URL || "http://localhost:8000";
  const apiProxy = { target: apiTarget, changeOrigin: true };
  const apiProxyWithHtmlFallback = {
    ...apiProxy,
    bypass(req: { headers: { accept?: string } }) {
      if (req.headers.accept?.includes("text/html")) {
        return "/index.html";
      }
    },
  };

  return {
    base: "/vibe/",
    plugins: [react()],
    resolve: {
      alias: { "@": path.resolve(import.meta.dirname, "./src") },
    },
    server: {
      port: 5899,
      proxy: {
        // 应用以 /vibe/ 为 base 运行，所有 API/SSE 请求均带 /vibe 前缀，
        // 代理到 TradingAgents-CN 主后端（其将 Vibe 子应用挂载在 /vibe）。
        ...Object.fromEntries(PROXY_PATHS.map((p) => [`/vibe${p}`, apiProxy])),
        // SPA RunDetail page — only the two-segment ``/vibe/runs/{id}``
        // form should fall back to ``index.html`` on browser navigation.
        // ``/vibe/runs/{id}/code`` and ``/vibe/runs/{id}/pine`` are API-only
        // and must keep proxying to the backend even when Accept is text/html.
        "^/vibe/runs/[^/]+/?$": {
          ...apiProxyWithHtmlFallback,
          bypass(req: { headers: { accept?: string } }) {
            if (req.headers.accept?.includes("text/html")) return "/vibe/index.html";
          },
        },
        "/vibe/runs": apiProxy,
        "/vibe/correlation": {
          ...apiProxyWithHtmlFallback,
          bypass(req: { headers: { accept?: string } }) {
            if (req.headers.accept?.includes("text/html")) return "/vibe/index.html";
          },
        },
        // /vibe/options is both the SPA Options Lab route and an API prefix
        "/vibe/options": {
          ...apiProxyWithHtmlFallback,
          bypass(req: { headers: { accept?: string } }) {
            if (req.headers.accept?.includes("text/html")) return "/vibe/index.html";
          },
        },
        "^/vibe/alpha(?:/|$)": apiProxy,
      },
    },
    build: {
      rollupOptions: {
        output: {
          manualChunks: (id: string) => {
            if (/node_modules\/(react|react-dom|react-router)\//.test(id)) return "vendor-react";
            if (/node_modules\/echarts\//.test(id)) return "vendor-charts";
            return undefined;
          },
        },
      },
    },
  };
});
