(() => {
  const valid = (value) => value === "light" || value === "dark" ? value : null;
  const host = location.hostname;
  // One cookie serves the whole domain, so a same-name cookie with no Domain is stale: expire it before reading.
  if (host === "iyi.dev" || host.endsWith(".iyi.dev")) document.cookie = "iyi-theme=; Path=/; Max-Age=0";
  const cookie = document.cookie.split(";").map((part) => part.trim()).find((part) => part.startsWith("iyi-theme="));
  let theme = valid(cookie && cookie.slice("iyi-theme=".length));
  if (!theme) {
    try {
      theme = valid(localStorage.getItem("iyi-theme")) || valid(localStorage.getItem("iyi-guides-theme"));
    } catch (_) {}
  }
  if (theme) document.documentElement.dataset.theme = theme;
})();
