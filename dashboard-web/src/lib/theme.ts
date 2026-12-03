import { useEffect, useState } from "react";

export type ConsoleTheme = "dark" | "light";

const STORAGE_KEY = "sam-theme-v2";

export function useConsoleTheme(): [ConsoleTheme, () => void] {
  const [theme, setTheme] = useState<ConsoleTheme>(() => {
    const saved = window.localStorage.getItem(STORAGE_KEY);
    if (saved === "light" || saved === "dark") return saved;
    return "dark";
  });

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    window.localStorage.setItem(STORAGE_KEY, theme);
    const meta = document.querySelector("meta[name='theme-color']");
    meta?.setAttribute("content", theme === "dark" ? "#121316" : "#f7f9fc");
  }, [theme]);

  const toggle = () => setTheme((prev) => (prev === "dark" ? "light" : "dark"));
  return [theme, toggle];
}
