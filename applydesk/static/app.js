// Small progressive enhancements. Everything works without JavaScript.
document.addEventListener("click", function (e) {
  const btn = e.target.closest("button.copy");
  if (!btn) return;
  e.preventDefault();
  const target = document.getElementById(btn.dataset.target);
  if (!target) return;
  const text = target.value !== undefined && target.tagName !== "PRE" ? target.value : target.innerText;
  navigator.clipboard.writeText(text).then(function () {
    const old = btn.textContent;
    btn.textContent = "Copied";
    setTimeout(function () { btn.textContent = old; }, 1200);
  });
});

// Warn before leaving a form with unsaved edits.
(function () {
  let dirty = false;
  document.querySelectorAll("form.track-dirty").forEach(function (f) {
    f.addEventListener("input", function () { dirty = true; });
    f.addEventListener("submit", function () { dirty = false; });
  });
  window.addEventListener("beforeunload", function (e) {
    if (dirty) { e.preventDefault(); e.returnValue = ""; }
  });
})();

// Show/hide email fields for destination kind.
(function () {
  const sel = document.getElementById("dest-kind");
  if (!sel) return;
  const toggle = function () {
    document.querySelectorAll("[data-kind]").forEach(function (el) {
      el.style.display = el.dataset.kind === sel.value ? "" : "none";
    });
  };
  sel.addEventListener("change", toggle);
  toggle();
})();

// Bulk selection on the profile page.
(function () {
  const boxes = function () { return Array.from(document.querySelectorAll("input.sel")); };
  const count = document.getElementById("sel-count");
  if (!count) return;
  const update = function () { count.textContent = boxes().filter(function (b) { return b.checked; }).length; };
  document.addEventListener("change", function (e) {
    const b = e.target;
    if (!b.classList || !b.classList.contains("sel")) return;
    if (b.dataset.entry) {  // selecting an entry selects its facts (they're removed with it)
      document.querySelectorAll('input.sel[data-parent="' + b.dataset.entry + '"]').forEach(function (c) { c.checked = b.checked; });
    }
    update();
  });
  document.addEventListener("click", function (e) {
    const t = e.target;
    if (t.matches("[data-select-all]")) boxes().forEach(function (b) { b.checked = true; });
    else if (t.matches("[data-select-none]")) boxes().forEach(function (b) { b.checked = false; });
    else if (t.matches("[data-select-group]")) {
      const g = document.querySelectorAll('input.sel[data-group="' + t.dataset.selectGroup + '"]');
      const allOn = Array.from(g).every(function (b) { return b.checked; });
      g.forEach(function (b) { b.checked = !allOn; });
    } else return;
    update();
  });
})();

// Light / dark mode. Starts from the system setting; your choice is remembered in this browser.
(function () {
  var btn = document.getElementById("theme-toggle");
  if (!btn) return;
  var root = document.documentElement;
  function isDark() {
    if (root.dataset.theme) return root.dataset.theme === "dark";
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  }
  function label() { btn.textContent = isDark() ? "Light mode" : "Dark mode"; }
  btn.addEventListener("click", function () {
    var next = isDark() ? "light" : "dark";
    root.dataset.theme = next;
    try { localStorage.setItem("applydesk-theme", next); } catch (e) {}
    label();
  });
  if (window.matchMedia) {
    var mq = window.matchMedia("(prefers-color-scheme: dark)");
    if (mq.addEventListener) mq.addEventListener("change", label);
  }
  label();
})();
