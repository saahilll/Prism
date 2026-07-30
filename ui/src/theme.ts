const KEY = "prism-theme";

// localStorage throws when browser storage is blocked; theme is not worth crashing boot over.
function saved(): string | null {
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

export function initTheme() {
  const pref = saved();
  const dark = pref ? pref === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
  document.documentElement.classList.toggle("dark", dark);
}

export function toggleTheme() {
  const dark = !document.documentElement.classList.contains("dark");
  document.documentElement.classList.toggle("dark", dark);
  try {
    localStorage.setItem(KEY, dark ? "dark" : "light");
  } catch { /* storage blocked; theme just won't persist */ }
}
