// The theme: light, dark, or the system's setting when none is chosen. An ordinary script in the
// head, so the chosen theme is set before the page is painted. The switch's buttons
// (data-theme-choice="system|light|dark") are wired once the page has been read.
(() => {
  "use strict";
  const KEY = "cats-eye-theme";
  const root = document.documentElement;

  function saved() {
    try {
      const theme = window.localStorage.getItem(KEY);
      return theme === "light" || theme === "dark" ? theme : null;
    } catch {
      return null; // storage is off: the system's setting
    }
  }

  let chosen = saved();

  function apply() {
    if (chosen === null) {
      root.removeAttribute("data-theme");
    } else {
      root.setAttribute("data-theme", chosen);
    }
    for (const button of document.querySelectorAll("[data-theme-choice]")) {
      button.setAttribute("aria-pressed", String(button.dataset.themeChoice === (chosen ?? "system")));
    }
  }

  function choose(theme) {
    chosen = theme === "light" || theme === "dark" ? theme : null;
    try {
      if (chosen === null) {
        window.localStorage.removeItem(KEY);
      } else {
        window.localStorage.setItem(KEY, chosen);
      }
    } catch {
      // storage is off: the choice lasts while the page is open
    }
    apply();
  }

  apply();
  document.addEventListener("DOMContentLoaded", () => {
    for (const button of document.querySelectorAll("[data-theme-choice]")) {
      button.addEventListener("click", () => choose(button.dataset.themeChoice));
    }
    apply();
  });
})();
