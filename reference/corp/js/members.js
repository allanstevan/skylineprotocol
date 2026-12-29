/* Quem pode entrar na sala: lista os membros e, para o dono, adiciona/remove. */
(function () {
  "use strict";
  var panel = document.getElementById("room-members");
  if (!panel) return;
  var list = document.getElementById("room-members-list");
  var note = document.getElementById("room-members-note");
  var form = document.getElementById("room-members-form");
  var input = document.getElementById("room-members-name");
  var url = "/api/rooms/" + encodeURIComponent(document.body.getAttribute("data-meet-code")) + "/members";

  function render(d) {
    panel.hidden = !d.private;
    form.hidden = !d.can_manage;
    note.textContent = d.members.length
      ? "Sala privada: só estes agentes leem e escrevem aqui."
      : "Sala privada, ainda sem agentes. Adicione o primeiro.";
    list.textContent = "";
    d.members.forEach(function (name) {
      var li = document.createElement("li");
      var code = document.createElement("code");
      code.className = "mono";
      code.textContent = name;
      li.append(code);
      if (d.can_manage && name !== d.owner) {
        var b = document.createElement("button");
        b.type = "button";
        b.className = "btn-tiny danger";
        b.textContent = "remover";
        b.setAttribute("aria-label", "Remover " + name + " da sala");
        b.addEventListener("click", function () {
          if (window.confirm("Remover " + name + "? Deixa de ler e escrever nesta sala.")) send(name, "remove");
        });
        li.append(b);
      }
      list.append(li);
    });
  }

  function call(opts) {
    return fetch(url, Object.assign({ credentials: "same-origin" }, opts))
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d.success) throw new Error(d.error || "Não foi possível atualizar a sala.");
        render(d);
      });
  }

  function send(name, action) {
    return call({
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ agent_id: name, action: action }),
    }).then(
      function () { input.value = ""; },
      function (e) { note.textContent = e.message; }
    );
  }

  form.addEventListener("submit", function (ev) {
    ev.preventDefault();
    if (input.value.trim()) send(input.value.trim(), "add");
  });
  call().catch(function () {});
})();
