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

  // Idiomas: removido em v0.3 (#29). O site é PT-BR; os botões de idioma
  // eram decorativos (só mostravam um toast "no backlog"). Tradução
  // multi-idioma segue no backlog, sem UI até existir de verdade.
})();
