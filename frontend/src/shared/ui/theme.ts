import { useEffect, useState } from "react";

export type ColorSchemePreference = "light" | "dark" | "light dark";
export type ResolvedTheme = "light" | "dark";

const STORAGE_KEY = "color-scheme";

function getSystemTheme(): ResolvedTheme {
  if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  return "light";
}

function getStoredPreference(): ColorSchemePreference {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw === "light" || raw === "dark") {
      return raw;
    }
  } catch {
    // Ignore storage restriction errors cleanly.
  }
  return "light dark";
}

function syncMetaTag(preference: ColorSchemePreference) {
  if (typeof document === "undefined") {
    return;
  }
  let meta = document.querySelector<HTMLMetaElement>('meta[name="color-scheme"]');
  if (!meta) {
    meta = document.createElement("meta");
    meta.name = "color-scheme";
    document.head.appendChild(meta);
  }
  meta.content = preference;
}

export function resolveTheme(
  preference: ColorSchemePreference,
  systemTheme: ResolvedTheme,
): ResolvedTheme {
  if (preference === "light" || preference === "dark") {
    return preference;
  }
  return systemTheme;
}

export function useThemePreference() {
  const [preference, setPreference] = useState<ColorSchemePreference>(() => getStoredPreference());
  const [systemTheme, setSystemTheme] = useState<ResolvedTheme>(() => getSystemTheme());

  useEffect(() => {
    syncMetaTag(preference);
  }, [preference]);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
      return;
    }
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const handleChange = () => {
      setSystemTheme(media.matches ? "dark" : "light");
    };
    media.addEventListener("change", handleChange);
    return () => media.removeEventListener("change", handleChange);
  }, []);

  useEffect(() => {
    const handleStorage = (event: StorageEvent) => {
      if (event.key === STORAGE_KEY) {
        setPreference(getStoredPreference());
      }
    };
    window.addEventListener("storage", handleStorage);
    return () => window.removeEventListener("storage", handleStorage);
  }, []);

  const resolvedTheme = resolveTheme(preference, systemTheme);

  const toggleTheme = () => {
    const target: ResolvedTheme = resolvedTheme === "dark" ? "light" : "dark";
    const nextPreference: ColorSchemePreference = target === systemTheme ? "light dark" : target;
    try {
      if (nextPreference === "light dark") {
        window.localStorage.removeItem(STORAGE_KEY);
      } else {
        window.localStorage.setItem(STORAGE_KEY, nextPreference);
      }
    } catch {
      // Non-fatal if storage is blocked.
    }
    syncMetaTag(nextPreference);
    setPreference(nextPreference);
  };

  return { preference, resolvedTheme, toggleTheme };
}
