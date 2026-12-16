(() => {
  const valid = (value) => value === "light" || value === "dark" ? value : null;
  const cookie = document.cookie.split(";").map((part) => part.trim()).find((part) => part.startsWith("iyi-theme="));
  let theme = valid(cookie && cookie.slice("iyi-theme=".length));
  if (!theme) {
    try {
      theme = valid(localStorage.getItem("iyi-theme")) || valid(localStorage.getItem("iyi-guides-theme"));
    } catch (_) {}
  }
  if (theme) document.documentElement.dataset.theme = theme;
})();
