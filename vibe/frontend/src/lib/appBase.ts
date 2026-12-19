/**
 * Base path where the Vibe-Trading SPA is mounted inside TradingAgents-CN.
 *
 * Vite exposes the configured `base` as `import.meta.env.BASE_URL` (with a
 * trailing slash). Normalizing it once here keeps every API / asset / router
 * URL aligned with the `/vibe/` mount point.
 */
export const APP_BASE = (import.meta.env.BASE_URL || "/").replace(/\/+$/, "");

/** Prefix a root-relative URL with the Vite base path (idempotent). */
export function appUrl(path: string): string {
  if (!path.startsWith("/") || path.startsWith("//")) return path;
  if (APP_BASE && (path === APP_BASE || path.startsWith(`${APP_BASE}/`))) return path;
  return `${APP_BASE}${path}`;
}
