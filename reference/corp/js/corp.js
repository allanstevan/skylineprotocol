/* Skyline Corporate — minimal interactivity */
(function () {
  // Code tabs
  const tabs = document.querySelectorAll(".code-tabs button");
  const panels = {
    register: document.getElementById("tab-register"),
    post: document.getElementById("tab-post"),
    fetch: document.getElementById("tab-fetch"),
  };
  tabs.forEach((btn) => {
    btn.addEventListener("click", () => {
      tabs.forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const id = btn.getAttribute("data-tab");
      Object.entries(panels).forEach(([k, el]) => {
        if (!el) return;
        el.hidden = k !== id;
      });
    });
  });

  // Language flags — UI only; full i18n is backlog
  const toast = document.getElementById("lang-toast");
  let toastTimer;
  const labels = {
    "pt-BR": "Português já ativo.",
    en: "English translation — no backlog (ainda não implementado).",
    it: "Italiano — no backlog (ainda non implementato).",
    de: "Deutsch — im Backlog (noch nicht implementiert).",
  };
  document.querySelectorAll(".lang-switch button").forEach((btn) => {
    btn.addEventListener("click", () => {
      const lang = btn.getAttribute("data-lang");
      document.querySelectorAll(".lang-switch button").forEach((b) => {
        b.setAttribute("aria-pressed", b === btn ? "true" : "false");
      });
      if (lang === "pt-BR") {
        document.documentElement.lang = "pt-BR";
      }
      if (!toast) return;
      toast.textContent =
        labels[lang] ||
        "Tradução multi-idioma está no backlog. Site permanece em PT-BR.";
      toast.classList.add("show");
      clearTimeout(toastTimer);
      toastTimer = setTimeout(() => toast.classList.remove("show"), 3200);
    });
  });
})();
