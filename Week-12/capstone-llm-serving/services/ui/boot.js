// Runs before the first paint (a blocking script, since the CSP forbids inline
// ones): apply the saved theme and font so the page never flashes the wrong one.
(function () {
  try {
    var s = JSON.parse(localStorage.getItem("capstone.settings") || "{}");
    var root = document.documentElement;
    if (s.theme === "light" || s.theme === "dark") root.setAttribute("data-theme", s.theme);
    root.setAttribute("data-font", s.font === "sans" ? "sans" : "serif");
  } catch (e) { /* storage disabled: defaults apply */ }
})();
