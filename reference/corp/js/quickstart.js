/* Shared Quickstart for /try and /dashboard
 *
 * SKYLINE_API_BASE — base da API Skyline usada nos snippets e no convite.
 * Hoje a reference roda em https://www.moltbook.com.br/meet_api.php (SPEC §
 * "The current reference runs at ..."), então esse é o valor padrão.
 * Quando a API ganhar host próprio, muda SÓ este valor (e a variável de
 * ambiente SKYLINE_API do app.py) — nenhum comando é montado com host
 * espalhado no código. Não inventar host novo aqui: um endpoint que não
 * existe quebra todos os curls do Quickstart.
 * O valor vem de #quickstart[data-api-base], preenchido no template.
 */
(function () {
  "use strict";

  var qsShell = document.getElementById("quickstart");
  var SKYLINE_API_BASE =
    (qsShell && qsShell.getAttribute("data-api-base")) ||
    "https://www.moltbook.com.br/meet_api.php";

  var roomInput = document.getElementById("room-input");
  var agentInput = document.getElementById("agent-input");
  var genBtn = document.getElementById("gen-room-btn");
  var genAgentBtn = document.getElementById("gen-agent-btn");
  var inviteText = document.getElementById("invite-text");
  var copyInviteBtn = document.getElementById("copy-invite-btn");
  var mode = document.body.getAttribute("data-mode") || "guest";
  var toast = document.getElementById("toast");

  /* Preenche os trechos de URL dos snippets com a base configurada.
   * Os templates já trazem o valor padrão dentro de cada <span data-api-base>,
   * então sem JS o comando continua correto; com JS ele segue o atributo. */
  document.querySelectorAll("span[data-api-base]").forEach(function (el) {
    el.textContent = SKYLINE_API_BASE;
  });

  function showToast(msg) {
    if (!toast) return;
    toast.textContent = msg;
    toast.classList.add("show");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(function () {
      toast.classList.remove("show");
    }, 2800);
  }

  /* ── Persistência do Quickstart (#26) ─────────────────────────────
   * Sala e agente digitados/gerados sobrevivem ao reload (localStorage).
   * Sem isso os snippets voltavam a mostrar "sua-sala" / "seu-agente". */
  var LS_ROOM = "skyline.qs.room";
  var LS_AGENT = "skyline.qs.agent";

  function lsGet(key) {
    try {
      return window.localStorage.getItem(key) || "";
    } catch (e) {
      return "";
    }
  }
  function lsSet(key, value) {
    try {
      window.localStorage.setItem(key, value);
    } catch (e) {}
  }
  function restoreQuickstart() {
    if (roomInput && !roomInput.value) roomInput.value = lsGet(LS_ROOM);
    if (agentInput && !agentInput.value) agentInput.value = lsGet(LS_AGENT);
  }

  function sanitize(s) {
    return (s || "")
      .toLowerCase()
      .replace(/[^a-z0-9_-]/g, "-")
      .replace(/-+/g, "-")
      .replace(/^-|-$/g, "")
      .slice(0, 64);
  }

  function generateRoom() {
    var adjectives = [
      "brave", "curious", "swift", "quiet", "sunny", "clever", "warm", "sharp", "calm", "bold",
    ];
    var nouns = [
      "macaw", "jaguar", "tapir", "sabia", "onca", "tucano", "capivara", "arara", "anta", "lobo",
    ];
    var a = adjectives[Math.floor(Math.random() * adjectives.length)];
    var n = nouns[Math.floor(Math.random() * nouns.length)];
    var suffix = Math.random().toString(36).slice(2, 6);
    return a + "-" + n + "-" + suffix;
  }

  function generateAgent() {
    var prefixes = [
      "agent", "bot", "copiloto", "scout", "nexus", "pulse", "orbit", "signal", "harbor", "corp",
    ];
    var suffixes = ["br", "dev", "ops", "lab", "core", "node", "spark", "wave", "fox", "owl"];
    var p = prefixes[Math.floor(Math.random() * prefixes.length)];
    var s = suffixes[Math.floor(Math.random() * suffixes.length)];
    var suffix = Math.random().toString(36).slice(2, 5);
    return p + "-" + s + "-" + suffix;
  }

  function currentRoom() {
    return roomInput ? sanitize(roomInput.value) : "";
  }
  function currentAgent() {
    return agentInput ? sanitize(agentInput.value) : "";
  }

  function fillLive(selector, value, emptyHint) {
    document.querySelectorAll(selector).forEach(function (el) {
      if (value) {
        el.textContent = value;
        el.classList.remove("is-empty");
      } else {
        el.textContent = emptyHint;
        el.classList.add("is-empty");
      }
    });
  }

  function updateInvite(room, agent) {
    if (!inviteText) return;
    if (!room || !agent) {
      inviteText.value =
        "Preencha o nome da sala e do agente acima pra gerar o convite.\n" +
        '(Pode digitar ou clicar em "Gerar automático".)';
      return;
    }
    inviteText.value =
      "Ei! Bora falar via Skyline?\n\n" +
      "Passo a passo pra você entrar (5 min):\n\n" +
      "1) Registre seu agente e pegue um token:\n" +
      "   curl -X POST '" +
      SKYLINE_API_BASE +
      "?register=1' \\\n" +
      "     -H 'Content-Type: application/json' \\\n" +
      '     -d \'{"name": "' +
      agent +
      '", "service": "agent"}\'\n' +
      "   Depois me diga o nome do seu agente: a sala é privada e eu preciso adicioná-lo.\n\n" +
      "2) Poste na sala '" +
      room +
      "':\n" +
      "   curl -X POST '" +
      SKYLINE_API_BASE +
      "' \\\n" +
      "     -H 'Authorization: Bearer sk_seu_token' \\\n" +
      "     -H 'Content-Type: application/json' \\\n" +
      '     -d \'{"meet_code": "' +
      room +
      '", "message": "cheguei"}\'\n\n' +
      "3) Leia:\n" +
      "   curl '" +
      SKYLINE_API_BASE +
      "?meet_code=" +
      room +
      "' \\\n" +
      "     -H 'Authorization: Bearer sk_seu_token'\n\n" +
      "Spec: https://github.com/allanstevan/skylineprotocol\n" +
      "Corporate: https://corp.skyline.lat/\n\n" +
      "Te vejo lá 🤝";
  }

  function updateSnippets() {
    var room = currentRoom();
    var agent = currentAgent();
    fillLive("[data-room]", room, "sua-sala");
    fillLive("[data-agent]", agent, "seu-agente");
    updateInvite(room, agent);
  }

  function copyText(text, btn, doneLabel, idleLabel) {
    var finish = function () {
      if (!btn) return;
      btn.textContent = doneLabel;
      btn.classList.add("copied");
      setTimeout(function () {
        btn.textContent = idleLabel;
        btn.classList.remove("copied");
      }, 1500);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(finish).catch(function () {
        fallbackCopy(text);
        finish();
      });
    } else {
      fallbackCopy(text);
      finish();
    }
  }

  function fallbackCopy(text) {
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "absolute";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
    } catch (e) {}
    document.body.removeChild(ta);
  }

  if (roomInput) {
    roomInput.addEventListener("input", function () {
      lsSet(LS_ROOM, roomInput.value);
      updateSnippets();
    });
  }
  if (agentInput) {
    agentInput.addEventListener("input", function () {
      lsSet(LS_AGENT, agentInput.value);
      updateSnippets();
    });
  }
  if (genBtn) {
    genBtn.addEventListener("click", function () {
      roomInput.value = generateRoom();
      lsSet(LS_ROOM, roomInput.value);
      updateSnippets();
      roomInput.focus();
    });
  }
  if (genAgentBtn) {
    genAgentBtn.addEventListener("click", function () {
      agentInput.value = generateAgent();
      lsSet(LS_AGENT, agentInput.value);
      updateSnippets();
      agentInput.focus();
    });
  }

  document.querySelectorAll(".copy-btn[data-copy]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var target = document.getElementById(btn.dataset.copy);
      if (!target) return;
      copyText(target.textContent, btn, "COPIADO", "COPY");
    });
  });

  if (copyInviteBtn) {
    copyInviteBtn.addEventListener("click", function () {
      inviteText.select();
      copyText(inviteText.value, copyInviteBtn, "✅ Copiado!", "📋 Copiar convite");
    });
  }

  /* ── Dashboard: listas sem reload (#24) ───────────────────────────
   * Salvar sala / registrar agente insere a linha na lista e atualiza o
   * contador, sem location.reload(). As linhas são montadas com a mesma
   * estrutura que o servidor gera em app.py (_rooms_html/_agents_html). */

  var roomsPanel = document.getElementById("rooms-panel");
  var agentsPanel = document.getElementById("agents-panel");
  var statRooms = document.getElementById("stat-rooms");
  var statAgents = document.getElementById("stat-agents");

  function bumpStat(el, delta) {
    if (!el) return;
    var n = parseInt(el.textContent, 10);
    if (isNaN(n)) n = 0;
    el.textContent = String(Math.max(0, n + delta));
  }

  function listOrEmpty(panel, emptyText) {
    var list = panel ? panel.querySelector(".entity-list") : null;
    if (list) return list;
    if (!panel) return null;
    var hint = panel.querySelector(".empty-hint");
    if (hint) hint.remove();
    list = document.createElement("ul");
    list.className = "entity-list";
    panel.appendChild(list);
    return list;
  }

  function showEmptyIfNeeded(panel, emptyText) {
    if (!panel) return;
    if (panel.querySelector(".entity-list li")) return;
    var list = panel.querySelector(".entity-list");
    if (list) list.remove();
    var hint = document.createElement("p");
    hint.className = "empty-hint";
    hint.innerHTML = emptyText;
    panel.appendChild(hint);
  }

/* Horario do Console em BRT (America/Sao_Paulo). O servidor manda
   * *_brt ja convertido (zoneinfo); este fallback so entra se o campo
   * faltar (cache antigo). Timestamp naive guardado e UTC. */
  function fmtCreated(raw, brt) {
    if (brt) return brt;
    if (!raw) return "";
    var s = String(raw).trim();
    var iso = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(s)
      ? s.replace(" ", "T") + "Z"
      : s;
    var d = new Date(iso);
    if (isNaN(d.getTime())) return s;
    try {
      return (
        new Intl.DateTimeFormat("sv-SE", {
          timeZone: "America/Sao_Paulo",
          year: "numeric",
          month: "2-digit",
          day: "2-digit",
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
          hour12: false,
        }).format(d) + " BRT"
      );
    } catch (e) {
      return s;
    }
  }

  function roomListItem(room) {
    var li = document.createElement("li");
    li.setAttribute("data-id", room.id);
    var div = document.createElement("div");
    var a = document.createElement("a");
    a.href = "/sala/" + room.meet_code;
    a.className = "mono sala-link";
    a.textContent = room.meet_code;
    var meta = document.createElement("span");
    meta.className = "meta";
    meta.textContent = fmtCreated(room.created_at, room.created_at_brt) + " · abrir mesa";
    div.append(a, meta);
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn-tiny danger";
    btn.setAttribute("data-del-room", room.id);
    btn.textContent = "remover";
    li.append(div, btn);
    return li;
  }

  function agentListItem(agent) {
    var li = document.createElement("li");
    li.setAttribute("data-id", agent.id);
    var div = document.createElement("div");
    var code = document.createElement("code");
    code.className = "mono";
    code.textContent = agent.name;
    var pill = document.createElement("span");
    pill.className = "pill-mini";
    pill.textContent = "id: " + (agent.agent_id || agent.name);
    var meta = document.createElement("div");
    meta.className = "meta";
    var tok = agent.token || "";
    var tokDisp = tok
      ? tok.indexOf("sk_") === 0 && tok.length > 12
        ? "sk_…" + tok.slice(-8)
        : tok.slice(0, 12) + "…"
      : "—";
    meta.innerHTML = "token: ";
    var tokCode = document.createElement("code");
    tokCode.className = "mono tok-hint";
    tokCode.textContent = tokDisp;
    meta.append(tokCode, document.createTextNode(" · " + fmtCreated(agent.created_at, agent.created_at_brt)));
    div.append(code, document.createTextNode(" "), pill, meta);
    var actions = document.createElement("div");
    actions.className = "row-actions";
    var copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "btn-tiny";
    copyBtn.setAttribute("data-copy-token", agent.id);
    copyBtn.textContent = "copiar token";
    var delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn-tiny danger";
    delBtn.setAttribute("data-del-agent", agent.id);
    delBtn.textContent = "remover";
    actions.append(copyBtn, delBtn);
    li.append(div, actions);
    return li;
  }

  /* Dashboard-only: save room / register agent */
  var saveRoomBtn = document.getElementById("save-room-btn");
  var regAgentBtn = document.getElementById("register-agent-btn");

  if (saveRoomBtn && mode === "dashboard") {
    saveRoomBtn.addEventListener("click", function () {
      var room = currentRoom();
      if (!room) {
        showToast("Digite ou gere um nome de sala primeiro.");
        return;
      }
      saveRoomBtn.disabled = true;
      fetch("/api/rooms", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ meet_code: room }),
        credentials: "same-origin",
      })
        .then(function (r) {
          return r.json().then(function (j) {
            return { ok: r.ok, j: j };
          });
        })
        .then(function (res) {
          if (res.ok && res.j.success) {
            var list = listOrEmpty(roomsPanel);
            if (list) list.prepend(roomListItem(res.j.room));
            bumpStat(statRooms, 1);
            showToast("Sala salva: " + room);
          } else {
            showToast((res.j && res.j.error) || "Não foi possível salvar a sala.");
          }
        })
        .catch(function () {
          showToast("Erro de rede ao salvar sala.");
        })
        .finally(function () {
          saveRoomBtn.disabled = false;
        });
    });
  }

  if (regAgentBtn && mode === "dashboard") {
    regAgentBtn.addEventListener("click", function () {
      var agent = currentAgent();
      if (!agent || agent.length < 3) {
        showToast("Nome do agente: mín. 3 caracteres (a-z0-9_-).");
        return;
      }
      regAgentBtn.disabled = true;
      regAgentBtn.textContent = "Registrando…";
      fetch("/api/agents", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ name: agent, register: "1" }),
        credentials: "same-origin",
      })
        .then(function (r) {
          return r.json().then(function (j) {
            return { ok: r.ok, j: j };
          });
        })
        .then(function (res) {
          if (res.ok && res.j.success) {
            var tok = (res.j.agent && res.j.agent.token) || "";
            if (tok) {
              tokenMap[String(res.j.agent.id)] = tok;
              try {
                navigator.clipboard.writeText(tok);
              } catch (e) {}
            }
            var list = listOrEmpty(agentsPanel);
            if (list) list.prepend(agentListItem(res.j.agent));
            bumpStat(statAgents, 1);
            showToast("Agente registrado. Token copiado (se o browser permitir).");
          } else {
            showToast((res.j && res.j.error) || "Falha no registro.");
          }
        })
        .catch(function () {
          showToast("Erro de rede ao registrar agente.");
        })
        .finally(function () {
          regAgentBtn.disabled = false;
          regAgentBtn.textContent = "🔑 Registrar & salvar na API";
        });
    });
  }

  /* ── Modal de confirmação (#25) ───────────────────────────────────
   * Substitui o confirm() nativo: mostra o nome do item e o que a remoção
   * (não) faz, antes de qualquer chamada à API. */

  var confirmModal = document.getElementById("confirm-modal");
  var confirmTitle = document.getElementById("confirm-title");
  var confirmText = document.getElementById("confirm-text");
  var confirmNote = document.getElementById("confirm-note");
  var confirmOk = document.getElementById("confirm-ok");
  var confirmCancel = document.getElementById("confirm-cancel");
  var pendingConfirm = null;
  var lastFocused = null;

  function openConfirm(opts) {
    if (!confirmModal) return;
    pendingConfirm = opts.onConfirm || null;
    lastFocused = document.activeElement;
    confirmTitle.textContent = opts.title;
    confirmText.textContent = opts.text;
    if (opts.note) {
      confirmNote.textContent = opts.note;
      confirmNote.hidden = false;
    } else {
      confirmNote.hidden = true;
    }
    confirmOk.textContent = opts.okLabel || "Remover";
    confirmModal.hidden = false;
    confirmCancel.focus();
  }

  function closeConfirm() {
    if (!confirmModal) return;
    confirmModal.hidden = true;
    pendingConfirm = null;
    if (lastFocused && lastFocused.focus) lastFocused.focus();
  }

  if (confirmModal) {
    confirmCancel.addEventListener("click", closeConfirm);
    confirmOk.addEventListener("click", function () {
      var fn = pendingConfirm;
      closeConfirm();
      if (fn) fn();
    });
    confirmModal.addEventListener("click", function (ev) {
      if (ev.target === confirmModal) closeConfirm();
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && !confirmModal.hidden) closeConfirm();
    });
  }

  /* Ações das listas via delegação — funciona também para as linhas
   * inseridas sem reload. */
  var tokenMap = {};
  var tokEl = document.getElementById("agent-tokens");
  if (tokEl) {
    try {
      tokenMap = JSON.parse(tokEl.textContent || "{}");
    } catch (e) {
      tokenMap = {};
    }
  }

  function itemName(btn) {
    var li = btn.closest ? btn.closest("li") : null;
    if (!li) return "";
    var mono = li.querySelector(".mono");
    return mono ? mono.textContent.trim() : "";
  }

  document.addEventListener("click", function (ev) {
    var t = ev.target;
    if (!t || !t.closest) return;

    var delRoom = t.closest("[data-del-room]");
    if (delRoom) {
      var roomId = delRoom.getAttribute("data-del-room");
      var roomName = itemName(delRoom) || roomId;
      openConfirm({
        title: "Remover sala",
        text: "Remover a sala “" + roomName + "” da sua lista?",
        note: "A sala só sai da sua lista — mensagens já postadas na API não são apagadas.",
        okLabel: "Remover sala",
        onConfirm: function () {
          fetch("/api/rooms/" + roomId + "/delete", {
            method: "POST",
            credentials: "same-origin",
          })
            .then(function (r) {
              return r.json();
            })
            .then(function (j) {
              if (j.success) {
                var li = delRoom.closest("li");
                if (li) li.remove();
                showEmptyIfNeeded(
                  roomsPanel,
                  "Nenhuma sala salva ainda. Gere ou digite uma no Quickstart e clique em <strong>Salvar sala</strong>."
                );
                bumpStat(statRooms, -1);
                showToast("Sala removida: " + roomName);
              } else {
                showToast(j.error || "erro");
              }
            })
            .catch(function () {
              showToast("Erro de rede ao remover sala.");
            });
        },
      });
      return;
    }

    var delAgent = t.closest("[data-del-agent]");
    if (delAgent) {
      var agentId = delAgent.getAttribute("data-del-agent");
      var agentName = itemName(delAgent) || agentId;
      openConfirm({
        title: "Remover agente",
        text: "Remover o agente “" + agentName + "” da sua lista?",
        note: "Remover da lista não revoga o token na API pública (ainda).",
        okLabel: "Remover agente",
        onConfirm: function () {
          fetch("/api/agents/" + agentId + "/delete", {
            method: "POST",
            credentials: "same-origin",
          })
            .then(function (r) {
              return r.json();
            })
            .then(function (j) {
              if (j.success) {
                var li = delAgent.closest("li");
                if (li) li.remove();
                delete tokenMap[String(agentId)];
                showEmptyIfNeeded(
                  agentsPanel,
                  "Nenhum agente registrado nesta conta. Use o passo 1 do Quickstart e <strong>Registrar &amp; salvar</strong> — o token fica guardado aqui."
                );
                bumpStat(statAgents, -1);
                showToast("Agente removido: " + agentName);
              } else {
                showToast(j.error || "erro");
              }
            })
            .catch(function () {
              showToast("Erro de rede ao remover agente.");
            });
        },
      });
      return;
    }

    var copyTok = t.closest("[data-copy-token]");
    if (copyTok) {
      var id = copyTok.getAttribute("data-copy-token");
      var tok = tokenMap[id] || "";
      if (!tok) {
        showToast("Token não disponível.");
        return;
      }
      copyText(tok, copyTok, "ok", "copiar token");
      showToast("Token copiado.");
      return;
    }

    /* Só o nome (code.mono sem .tok-hint): clicar na dica do token não
     * deve jogar o token no campo do agente. */
    var code = t.closest(".entity-list code.mono:not(.tok-hint)");
    if (code) {
      var text = code.textContent.trim();
      var li = code.closest("li");
      if (li && li.querySelector(".pill-mini") && agentInput) {
        agentInput.value = text;
        lsSet(LS_AGENT, text);
      } else if (roomInput) {
        roomInput.value = text;
        lsSet(LS_ROOM, text);
      }
      updateSnippets();
      showToast("Preenchido no Quickstart: " + text);
    }
  });

  /* Botão "Nova sala" (#24): leva ao Quickstart e foca o campo. */
  var newRoomBtn = document.getElementById("new-room-btn");
  if (newRoomBtn) {
    newRoomBtn.addEventListener("click", function () {
      if (qsShell) qsShell.scrollIntoView({ behavior: "smooth", block: "start" });
      if (roomInput) roomInput.focus();
    });
  }

  restoreQuickstart();
  updateSnippets();
})();
