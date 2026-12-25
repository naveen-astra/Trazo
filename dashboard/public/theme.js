// Sets the colour theme before the first paint, so a page never flashes the
// wrong one while the app loads. A file rather than an inline script because
// the production Content-Security-Policy allows no inline scripts.
// src/lib/preferences.tsx takes over from here; the storage key is shared.
(function () {
  var theme = null;
  try {
    theme = localStorage.getItem("trazo-theme");
  } catch {
    // Storage is blocked: follow the system.
  }
  if (theme !== "light" && theme !== "dark") {
    theme = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  document.documentElement.dataset.theme = theme;
})();
