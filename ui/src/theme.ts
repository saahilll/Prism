export function initTheme() {
  const saved = localStorage.getItem("prism-theme");
  document.documentElement.classList.toggle("dark", saved ? saved === "dark" : true);
}

export function toggleTheme() {
  const dark = !document.documentElement.classList.contains("dark");
  document.documentElement.classList.toggle("dark", dark);
  localStorage.setItem("prism-theme", dark ? "dark" : "light");
}
