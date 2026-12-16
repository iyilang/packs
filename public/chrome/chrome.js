(() => {
  const root = document.documentElement;
  const valid = (value) => value === "light" || value === "dark" ? value : null;
  const cookieTheme = () => {
    const part = document.cookie.split(";").map((item) => item.trim()).find((item) => item.startsWith("iyi-theme="));
    return valid(part && part.slice("iyi-theme=".length));
  };
  const storedTheme = () => {
    const cookie = cookieTheme();
    if (cookie) return cookie;
    try {
      return valid(localStorage.getItem("iyi-theme")) || valid(localStorage.getItem("iyi-guides-theme"));
    } catch (_) {
      return null;
    }
  };
  const writeTheme = (theme) => {
    let cookie = `iyi-theme=${theme}; Path=/; Max-Age=31536000; SameSite=Lax`;
    if (location.hostname === "iyi.dev" || location.hostname.endsWith(".iyi.dev")) cookie += "; Domain=iyi.dev";
    if (location.protocol === "https:") cookie += "; Secure";
    document.cookie = cookie;
  };
  const paint = () => {
    let meta = document.querySelector('meta[name="theme-color"]');
    if (!meta) {
      meta = document.createElement("meta");
      meta.name = "theme-color";
      document.head.appendChild(meta);
    }
    meta.content = getComputedStyle(root).getPropertyValue("--paper").trim();
  };
  const saved = storedTheme();
  if (saved) {
    root.dataset.theme = saved;
    writeTheme(saved);
  }
  paint();
  const header = document.querySelector(".iyi-masthead");
  if (header) {
    header.dataset.js = "true";
    const menu = header.querySelector(".iyi-menu-toggle");
    const nav = header.querySelector(".iyi-nav");
    const close = () => {
      header.dataset.open = "false";
      if (menu) menu.setAttribute("aria-expanded", "false");
    };
    if (menu) menu.addEventListener("click", () => {
      const open = header.dataset.open !== "true";
      header.dataset.open = String(open);
      menu.setAttribute("aria-expanded", String(open));
    });
    if (nav) nav.addEventListener("click", (event) => {
      if (event.target.closest("a")) close();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && header.dataset.open === "true") {
        close();
        if (menu) menu.focus();
      }
    });
    const scheme = header.querySelector(".iyi-scheme-toggle");
    if (scheme) scheme.addEventListener("click", () => {
      const theme = root.dataset.theme === "light" ? "dark" : "light";
      root.dataset.theme = theme;
      writeTheme(theme);
      paint();
    });
  }
  const refresh = () => {
    const theme = cookieTheme();
    if (theme && theme !== root.dataset.theme) {
      root.dataset.theme = theme;
      paint();
    }
  };
  window.addEventListener("pageshow", refresh);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") refresh();
  });
})();
