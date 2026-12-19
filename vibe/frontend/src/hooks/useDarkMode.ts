import { useCallback, useEffect, useRef, useState } from "react";
import { safeGet, safeSet } from "@/lib/storage";
import { publishThemeChange } from "@/lib/theme-store";

const STORAGE_KEY = "qa-theme";

function getSystemPreference(): boolean {
  if (typeof window.matchMedia !== "function") return false;
  try {
    return window.matchMedia("(prefers-color-scheme: dark)").matches;
  } catch {
    return false;
  }
}

function getPreferredTheme(): boolean {
  const saved = safeGet(STORAGE_KEY);
  if (saved === "dark") return true;
  if (saved === "light") return false;
  return getSystemPreference();
}

/** True when Vibe is embedded in the host Vue app. */
function isEmbedded(): boolean {
  if (typeof window === "undefined") return false;
  return new URLSearchParams(window.location.search).get("embed") === "1";
}

/** Theme explicitly supplied by the host (?theme=dark|light) in embed mode. */
function getHostTheme(): boolean | null {
  if (!isEmbedded()) return null;
  const theme = new URLSearchParams(window.location.search).get("theme");
  if (theme === "dark") return true;
  if (theme === "light") return false;
  return null;
}

export function useDarkMode() {
  const hostTheme = getHostTheme();
  const [dark, setDark] = useState(() => hostTheme ?? getPreferredTheme());
  const darkRef = useRef(dark);

  useEffect(() => {
    darkRef.current = dark;
    document.documentElement.classList.toggle("dark", dark);
    document.documentElement.style.colorScheme = dark ? "dark" : "light";
    publishThemeChange();
  }, [dark]);

  useEffect(() => {
    const syncTheme = (nextDark: boolean) => {
      const changed = darkRef.current !== nextDark;
      darkRef.current = nextDark;
      setDark(nextDark);
      if (!changed) publishThemeChange();
    };

    // In embed mode the host drives the theme: it passes the initial value
    // via ?theme= and pushes later changes with postMessage. Ignore Vibe's
    // own storage/system signals so the two UIs never diverge.
    const onMessage = (event: MessageEvent) => {
      if (!isEmbedded()) return;
      if (event.origin !== window.location.origin) return;
      const data = event.data as { type?: string; theme?: string } | null;
      if (data?.type !== "vibe-theme") return;
      if (data.theme !== "dark" && data.theme !== "light") return;
      syncTheme(data.theme === "dark");
    };
    window.addEventListener("message", onMessage);

    if (isEmbedded()) {
      return () => window.removeEventListener("message", onMessage);
    }

    const onStorage = (event: StorageEvent) => {
      if (event.key !== STORAGE_KEY && event.key !== null) return;
      syncTheme(getPreferredTheme());
    };
    window.addEventListener("storage", onStorage);

    if (typeof window.matchMedia !== "function") {
      return () => window.removeEventListener("storage", onStorage);
    }

    let mediaQuery: MediaQueryList;
    try {
      mediaQuery = window.matchMedia("(prefers-color-scheme: dark)");
    } catch {
      return () => window.removeEventListener("storage", onStorage);
    }

    const onSystemChange = (event: MediaQueryListEvent) => {
      if (safeGet(STORAGE_KEY) !== null) return;
      syncTheme(event.matches);
    };
    mediaQuery.addEventListener("change", onSystemChange);

    return () => {
      window.removeEventListener("storage", onStorage);
      mediaQuery.removeEventListener("change", onSystemChange);
    };
  }, []);

  const toggle = useCallback(() => {
    const nextDark = !darkRef.current;
    darkRef.current = nextDark;
    safeSet(STORAGE_KEY, nextDark ? "dark" : "light");
    setDark(nextDark);
  }, []);

  return { dark, toggle };
}
