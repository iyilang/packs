(() => {
  const root = document.documentElement;
  const valid = (value) => value === "light" || value === "dark" ? value : null;
  // On an iyi.dev host the choice is one cookie for the whole domain. A cookie of
  // the same name with no Domain is a stale copy for this host alone, so every
  // read and write expires it first and the domain cookie is all that is left.
  const shared = location.hostname === "iyi.dev" || location.hostname.endsWith(".iyi.dev");
  const dropHostCookie = () => {
    if (shared) document.cookie = "iyi-theme=; Path=/; Max-Age=0";
  };
  const cookieTheme = () => {
    dropHostCookie();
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
    dropHostCookie();
    let cookie = `iyi-theme=${theme}; Path=/; Max-Age=31536000; SameSite=Lax`;
    if (shared) cookie += "; Domain=iyi.dev";
    if (location.protocol === "https:") cookie += "; Secure";
    document.cookie = cookie;
  };
  // With no stored choice data-theme stays unset and tokens.css follows the
  // system, so what is on screen is the attribute if there is one, else the system.
  const system = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  const effective = () => valid(root.dataset.theme) || (system && system.matches ? "dark" : "light");
  // A page may ship one theme-color per scheme, gated on the system's scheme, so the
  // browser's chrome is right before this script runs. A stored choice can disagree
  // with the system, so every one is set to the colour that is on screen, and the
  // browser may take any of them. A page that ships none gets one.
  const paint = () => {
    let metas = document.querySelectorAll('meta[name="theme-color"]');
    if (!metas.length) {
      const meta = document.createElement("meta");
      meta.name = "theme-color";
      document.head.appendChild(meta);
      metas = [meta];
    }
    const paper = getComputedStyle(root).getPropertyValue("--paper").trim();
    for (const meta of metas) meta.content = paper;
  };
  const saved = storedTheme();
  if (saved) {
    root.dataset.theme = saved;
    writeTheme(saved);
  }
  paint();
  if (system && system.addEventListener) system.addEventListener("change", paint);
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
      const theme = effective() === "light" ? "dark" : "light";
      root.dataset.theme = theme;
      writeTheme(theme);
      paint();
    });
  }
  // "/" is the hint the sub-row's search field shows, so it has to work.
  document.addEventListener("keydown", (event) => {
    if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey || event.defaultPrevented) return;
    const target = event.target;
    if (target && (target.isContentEditable || /^(?:INPUT|TEXTAREA|SELECT)$/.test(target.tagName))) return;
    const input = document.querySelector(".iyi-search-input");
    if (!input) return;
    event.preventDefault();
    input.focus();
  });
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
