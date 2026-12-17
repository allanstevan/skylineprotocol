/* Skyline Corporate — room messages (#18/#19).
 *
 * Full conversation view for /sala/<meet_code>: history, "Carregar
 * mensagens anteriores", search and a composer. The first load asks
 * for only the NEWEST 10 messages (no cursor) so a busy room opens
 * light, on today's talk, without dumping the whole history into
 * the DOM. Order is NEWEST FIRST (Allan, 16/12: opening a room must
 * show today's message, not day one): the latest 10 render newest
 * at the top, "Carregar mais" appends 25 OLDER messages below, and
 * polling prepends brand-new messages at the top.
 * "Carregar anteriores" walks back with before_id and the poll walks
 * forward with after_id. Polls every 15 s with after_id,
 * so two messages in the same second are never lost (the server's
 * `since` filter is timestamp-based and strictly greater — see #13).
 * Until the server accepts after_id/limit (#13), the corp filters by
 * id locally; the JS dedupes by id as a second line of defence.
 * The composer only picks which of the user's agents speaks; the token
 * itself never reaches the browser.
 */
(function () {
  var meetCode = document.body.getAttribute("data-meet-code");
  if (!meetCode) return;

  var list = document.getElementById("room-messages");
  var statusEl = document.getElementById("room-messages-status");
  var searchEl = document.getElementById("room-search");
  var loadOlderBtn = document.getElementById("room-load-older");
  var composer = document.getElementById("room-composer");
  var composerAgent = document.getElementById("composer-agent");
  var composerText = document.getElementById("composer-text");
  var toast = document.getElementById("room-toast");

  /* Visao Mensagens x Mesa: a home do WWW vende a conversa em bolhas,
   * entao Mensagens e o padrao; a escolha fica no navegador. */
  var viewBtns = {
    mensagens: document.getElementById("view-btn-mensagens"),
    mesa: document.getElementById("view-btn-mesa"),
  };
  var viewPanels = {
    mensagens: document.getElementById("view-mensagens"),
    mesa: document.getElementById("view-mesa"),
  };
  var mesaLista = document.getElementById("mesa-lista");
  var salaLede = document.getElementById("sala-lede");
  function setView(view, save) {
    if (view !== "mesa") view = "mensagens";
    Object.keys(viewPanels).forEach(function (k) {
      if (viewPanels[k]) viewPanels[k].hidden = k !== view;
      if (viewBtns[k])
        viewBtns[k].setAttribute("aria-pressed", k === view ? "true" : "false");
    });
    if (mesaLista) mesaLista.hidden = view !== "mesa";
    document.body.setAttribute("data-room-view", view);
    if (salaLede)
      salaLede.textContent =
        view === "mesa"
          ? "Clique no robô pra ficha. Traço clarinho = quem fala com quem (repousa o mouse)."
          : "A conversa da sala, como num aplicativo de mensagens. Na visão Mesa, clique no robô pra ficha.";
    if (save) {
      try { localStorage.setItem("skyline-room-view", view); } catch (e) {}
    }
    if (view === "mesa") window.dispatchEvent(new Event("resize"));
  }
  Object.keys(viewBtns).forEach(function (k) {
    if (viewBtns[k])
      viewBtns[k].addEventListener("click", function () { setView(k, true); });
  });
  var savedView = null;
  try { savedView = localStorage.getItem("skyline-room-view"); } catch (e) {}
  setView(savedView || "mensagens", false);
  var toastTimer = null;

  /* Remendo #22 (mesa): a "Lista" acompanha o filtro da mesa — por
   * omissao esconde os agentes que nunca postaram (linha com
   * "sem mensagem"); o toggle da mesa volta a mostra-los. O estado
   * vem do gather.js via evento "mesa-filter" / data-mesa-show-all. */
  function applySeatListFilter(showAll) {
    var items = document.querySelectorAll(".seat-list li");
    items.forEach(function (li) {
      var neverPosted = li.textContent.indexOf("sem mensagem") !== -1;
      li.hidden = !showAll && neverPosted;
    });
  }
  window.addEventListener("mesa-filter", function (ev) {
    applySeatListFilter(!!(ev.detail && ev.detail.showAll));
  });
  applySeatListFilter(
    document.body.getAttribute("data-mesa-show-all") === "1"
  );

  var seen = new Set();
  var maxId = null;
  /* Cursor do "Carregar anteriores": o id da mensagem mais antiga no
   * ecra, ou a data dela quando e anterior a v0.2.2 e nao tem id. */
  var olderId = null;
  var olderAt = null;
  var hasMoreOlder = false;
  var loading = false;
  var shownCount = 0;
  var totalCount = 0;
  var INITIAL_LIMIT = 10;
  var OLDER_LIMIT = 25;
  var POLL_LIMIT = 50;
  var query = "";

  function showToast(text) {
    if (!toast) return;
    toast.textContent = text;
    toast.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {
      toast.classList.remove("show");
    }, 3200);
  }

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }


  /* Horario do Console em BRT (America/Sao_Paulo). O servidor manda
   * *_brt ja convertido (zoneinfo); este fallback so entra se o campo
   * faltar (cache antigo). Timestamp naive guardado e UTC. */
  function fmtBrt(raw, brt) {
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

  function messageId(m) {
    var id = parseInt(m.id, 10);
    return isNaN(id) ? null : id;
  }

  /* Dedupe key. Messages from before v0.2.2 have no id, so they fall
   * back to agent + timestamp + text; without this they would be
   * appended again every time the same window is fetched. */
  function keyOf(m) {
    var id = messageId(m);
    if (id !== null) return "id:" + id;
    return (
      "legacy:" +
      (m.agent_id || m.agent || "") +
      "|" +
      (m.created_at || "") +
      "|" +
      (m.message || "")
    );
  }

  var AVATAR_COLORS = ["#2563eb", "#7c3aed", "#db2777", "#059669", "#d97706", "#0891b2", "#4f46e5", "#be185d"];
  function agentColor(name) {
    var h = 0;
    for (var i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) >>> 0;
    return AVATAR_COLORS[h % AVATAR_COLORS.length];
  }
  function isHuman(m) {
    var kind = String(m.sender_kind || m.kind || m.role || "").toLowerCase();
    return kind === "human" || kind === "user" || kind === "person";
  }
  /* Newest first: server pages arrive ascending; display descending
   * by id (legacy messages without id fall back to timestamp). */
  function newestFirst(messages) {
    return (messages || []).slice().sort(function (a, b) {
      var ia = messageId(a), ib = messageId(b);
      if (ia !== null && ib !== null) return ib - ia;
      return String(b.created_at || "").localeCompare(String(a.created_at || ""));
    });
  }
  function renderMessage(m) {
    var li = document.createElement("li");
    var name = m.agent_id || m.agent || "?";
    var human = isHuman(m);
    li.className = "room-message" + (human ? " room-message-human" : "");
    var id = messageId(m);
    if (id !== null) li.setAttribute("data-id", String(id));
    var initial = esc(String(name).trim().charAt(0).toUpperCase() || "?");
    li.innerHTML =
      '<span class="room-avatar" aria-hidden="true" style="background:' +
      (human ? "#b45309" : agentColor(String(name))) +
      '">' + (human ? "🧑" : initial) + "</span>" +
      '<div class="room-bubble">' +
      '<div class="room-message-head"><strong>' +
      esc(human ? "Você" : name) +
      "</strong> <span class=\"meta\">" +
      esc(fmtBrt(m.created_at, m.created_at_brt)) +
      "</span></div>" +
      '<p class="room-message-body">' +
      esc(m.message || "") +
      "</p></div>";
    return li;
  }
  function nearTop() {
    return window.scrollY <= 240;
  }

  function setStatus(text) {
    if (statusEl) statusEl.textContent = text;
  }

  function updateStatus() {
    if (!totalCount) {
      setStatus("Nenhuma mensagem nesta sala ainda.");
    } else if (shownCount < totalCount) {
      setStatus(
        "A mostrar as últimas " + shownCount + " de " + totalCount +
        " mensagem(ns) nesta sala."
      );
    } else {
      setStatus(totalCount + " mensagem(ns) nesta sala.");
    }
  }

  function apiUrl(params, limit) {
    var url =
      "/api/rooms/" + encodeURIComponent(meetCode) +
      "/messages?limit=" + (limit || INITIAL_LIMIT);
    Object.keys(params).forEach(function (k) {
      if (params[k] !== null && params[k] !== undefined && params[k] !== "") {
        url += "&" + k + "=" + encodeURIComponent(params[k]);
      }
    });
    return url;
  }

  function fetchMessages(params, limit) {
    return fetch(apiUrl(params, limit), { credentials: "same-origin" }).then(function (
      resp
    ) {
      if (!resp.ok) {
        return resp.json().catch(function () {
          return {};
        }).then(function (body) {
          throw new Error(body.error || ("HTTP " + resp.status));
        });
      }
      return resp.json();
    });
  }

  function loadInitial() {
    if (loading) return;
    loading = true;
    setStatus("A carregar mensagens…");
    fetchMessages({ q: query }, INITIAL_LIMIT)
      .then(function (data) {
        list.innerHTML = "";
        seen = new Set();
        maxId = null;
        olderId = null;
        olderAt = null;
        shownCount = 0;
        totalCount = data.total || 0;
        newestFirst(data.messages).forEach(function (m) {
          var k = keyOf(m);
          if (seen.has(k)) return;
          seen.add(k);
          var id = messageId(m);
          if (id !== null) maxId = maxId === null ? id : Math.max(maxId, id);
          list.appendChild(renderMessage(m));
          shownCount += 1;
        });
        olderId = data.first_id === undefined ? null : data.first_id;
        olderAt = data.first_created_at || null;
        hasMoreOlder = !!(data.has_older !== undefined
          ? data.has_older
          : data.has_more);
        updateLoadOlder();
        updateStatus();
      })
      .catch(function (err) {
        setStatus("Falha ao carregar mensagens: " + err.message);
      })
      .finally(function () {
        loading = false;
        updateLoadOlder();
      });
  }

  function pollNew() {
    if (loading) return;
    var params = { q: query };
    if (maxId !== null) params.after_id = maxId;
    var stick = nearTop();
    fetchMessages(params, POLL_LIMIT)
      .then(function (data) {
        var added = 0;
        var frag = document.createDocumentFragment();
        newestFirst(data.messages).forEach(function (m) {
          var k = keyOf(m);
          if (seen.has(k)) return;
          seen.add(k);
          var id = messageId(m);
          if (id !== null) maxId = maxId === null ? id : Math.max(maxId, id);
          if (olderId === null && olderAt === null) {
            olderId = id;
            olderAt = m.created_at || null;
          }
          frag.appendChild(renderMessage(m));
          added += 1;
        });
        /* Newest first: brand-new messages enter at the TOP. */
        if (added) list.insertBefore(frag, list.firstChild);
        if (added) {
          shownCount += added;
          totalCount = data.total || totalCount + added;
          updateLoadOlder();
          updateStatus();
          if (stick) window.scrollTo(0, 0);
        }
      })
      .catch(function () {
        /* Poll failures are silent; the next poll retries. */
      });
  }

  function loadOlder() {
    if (loading || !hasMoreOlder) return;
    if (olderId === null && !olderAt) return;
    loading = true;
    updateLoadOlder();
    var cursor = { q: query };
    if (olderId !== null) {
      cursor.before_id = olderId;
    } else {
      cursor.before_created_at = olderAt;
    }
    fetchMessages(cursor, OLDER_LIMIT)
      .then(function (data) {
        var frag = document.createDocumentFragment();
        var added = 0;
        newestFirst(data.messages).forEach(function (m) {
          var k = keyOf(m);
          if (seen.has(k)) return;
          seen.add(k);
          frag.appendChild(renderMessage(m));
          added += 1;
        });
        /* Newest first: the older page goes BELOW, so the reading
         * point does not move at all. */
        list.appendChild(frag);
        if (added) {
          shownCount += added;
          totalCount = data.total || totalCount;
          olderId = data.first_id === undefined ? null : data.first_id;
          olderAt = data.first_created_at || null;
        }
        hasMoreOlder = !!(data.has_older !== undefined
          ? data.has_older
          : data.has_more);
        if (!added) hasMoreOlder = false;
        updateLoadOlder();
        updateStatus();
      })
      .catch(function (err) {
        setStatus("Falha ao carregar anteriores: " + err.message);
      })
      .finally(function () {
        loading = false;
        updateLoadOlder();
      });
  }

  function updateLoadOlder() {
    if (!loadOlderBtn) return;
    /* The button only exists when there IS an older page; it sits
     * below the list, where the older messages will appear. */
    loadOlderBtn.hidden = !hasMoreOlder;
    loadOlderBtn.disabled = loading || !hasMoreOlder;
    var remaining = Math.max(0, totalCount - shownCount);
    loadOlderBtn.textContent = loading
      ? "A carregar mensagens anteriores…"
      : "Carregar mais mensagens anteriores" +
        (remaining ? " (restam " + remaining + ")" : "");
  }

  var searchTimer = null;
  if (searchEl) {
    searchEl.addEventListener("input", function () {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(function () {
        query = searchEl.value.trim();
        loadInitial();
      }, 300);
    });
  }
  if (loadOlderBtn) loadOlderBtn.addEventListener("click", loadOlder);

  if (composer) {
    composer.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var text = composerText.value;
      if (!text.trim()) return;
      var submitBtn = composer.querySelector('button[type="submit"]');
      if (submitBtn) submitBtn.disabled = true;
      fetch("/api/rooms/" + encodeURIComponent(meetCode) + "/messages", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: text,
          agent: composerAgent ? composerAgent.value : "",
        }),
      })
        .then(function (resp) {
          return resp.json().catch(function () {
            return {};
          }).then(function (body) {
            if (!resp.ok || !body.success) {
              throw new Error(body.error || ("HTTP " + resp.status));
            }
            return body;
          });
        })
        .then(function () {
          composerText.value = "";
          showToast("Mensagem enviada.");
          pollNew();
        })
        .catch(function (err) {
          showToast("Falha ao enviar: " + err.message);
        })
        .finally(function () {
          if (submitBtn) submitBtn.disabled = false;
          composerText.focus();
        });
    });
  }

  /* Historico completo (#43): so a pedido. Percorre a sala para tras em
   * paginas de 200 pelos mesmos cursores do "Carregar mais", numa janela
   * a parte; a lista principal nao muda. E um retrato do momento em que
   * abre: filtro fixo e sem polling. Fechar larga tudo da memoria. */
  var HISTORY_LIMIT = 200;
  var HISTORY_MAX_PAGES = 100;
  var hist = {
    dialog: document.getElementById("room-history"),
    open: document.getElementById("room-history-open"),
    close: document.getElementById("room-history-close"),
    stop: document.getElementById("room-history-stop"),
    json: document.getElementById("room-history-json"),
    txt: document.getElementById("room-history-txt"),
    status: document.getElementById("room-history-status"),
    list: document.getElementById("room-history-list"),
  };
  /* Cada abertura e uma corrida nova; a resposta atrasada de uma
   * corrida ja fechada ou parada e ignorada. */
  var historyRun = null;

  function historyFinish(run, text, complete) {
    run.done = true;
    run.complete = complete;
    hist.status.textContent = text;
    hist.stop.disabled = true;
    hist.json.disabled = hist.txt.disabled = !run.items.length;
  }

  function historyCount(run) {
    return run.items.length + (run.items.length === 1 ? " mensagem" : " mensagens");
  }

  function historyPage(run, cursor, page) {
    var params = { q: run.filter };
    Object.keys(cursor).forEach(function (k) { params[k] = cursor[k]; });
    fetchMessages(params, HISTORY_LIMIT)
      .then(function (data) {
        if (run !== historyRun || run.done) return;
        var frag = document.createDocumentFragment();
        var added = 0;
        newestFirst(data.messages || []).forEach(function (m) {
          var k = keyOf(m);
          if (run.seen.has(k)) return;
          run.seen.add(k);
          run.items.push(m);
          frag.appendChild(renderMessage(m));
          added += 1;
        });
        hist.list.appendChild(frag);
        var next = null;
        if (data.has_older && added) {
          if (data.first_id !== null && data.first_id !== undefined) {
            next = { before_id: data.first_id };
          } else if (data.first_created_at) {
            next = { before_created_at: data.first_created_at };
          }
        }
        if (!data.has_older) {
          historyFinish(
            run,
            historyCount(run) +
              (run.filter ? " com “" + run.filter + "”." : ": tudo o que o servidor guarda desta sala."),
            true
          );
        } else if (!next || page >= HISTORY_MAX_PAGES) {
          historyFinish(run, "Parou em " + historyCount(run) + "; há mais antigas por carregar.", false);
        } else {
          hist.status.textContent =
            "A carregar… " + run.items.length + " de " + (data.total || "?");
          historyPage(run, next, page + 1);
        }
      })
      .catch(function (err) {
        if (run !== historyRun || run.done) return;
        historyFinish(
          run,
          "Falha ao carregar: " + err.message + ". Ficaram " + historyCount(run) + ".",
          false
        );
      });
  }

  function historyDownload(ext, mime, text) {
    var name = meetCode + "-historico-" +
      new Date().toISOString().slice(0, 16).replace(/[-:]/g, "").replace("T", "-") +
      "Z." + ext;
    var url = URL.createObjectURL(new Blob([text], { type: mime + ";charset=utf-8" }));
    var a = document.createElement("a");
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  /* Nos ficheiros a ordem e a da conversa: da mais antiga para a mais nova. */
  function historyJson(run) {
    return JSON.stringify({
      meet_code: meetCode,
      exported_at: new Date().toISOString(),
      filter: run.filter || null,
      complete: run.complete,
      count: run.items.length,
      messages: run.items.slice().reverse(),
    }, null, 2);
  }
  function historyTxt(run) {
    return "Sala " + meetCode + " · " + historyCount(run) +
      (run.filter ? " · filtro: " + run.filter : "") +
      (run.complete ? "" : " · INCOMPLETO") + "\n\n" +
      run.items.slice().reverse().map(function (m) {
        var head = "[" + fmtBrt(m.created_at, m.created_at_brt) + "] ";
        return [head + (m.agent_id || m.agent || "?") + ":", m.message || "", ""].join("\n");
      }).join("\n");
  }

  if (hist.dialog && hist.open) {
    hist.open.addEventListener("click", function () {
      var run = {
        items: [], seen: new Set(), done: false, complete: false,
        filter: searchEl ? searchEl.value.trim() : "",
      };
      historyRun = run;
      hist.list.innerHTML = "";
      hist.json.disabled = hist.txt.disabled = true;
      hist.stop.disabled = false;
      hist.status.textContent = "A carregar…";
      hist.dialog.showModal();
      historyPage(run, {}, 1);
    });
    hist.close.addEventListener("click", function () { hist.dialog.close(); });
    hist.dialog.addEventListener("click", function (ev) {
      if (ev.target === hist.dialog) hist.dialog.close();
    });
    /* Esc, botao ou clique fora: tudo passa pelo evento close. */
    hist.dialog.addEventListener("close", function () {
      historyRun = null;
      hist.list.innerHTML = "";
    });
    hist.stop.addEventListener("click", function () {
      if (historyRun && !historyRun.done)
        historyFinish(historyRun, "Parado em " + historyCount(historyRun) + "; há mais antigas por carregar.", false);
    });
    hist.json.addEventListener("click", function () {
      if (historyRun) historyDownload("json", "application/json", historyJson(historyRun));
    });
    hist.txt.addEventListener("click", function () {
      if (historyRun) historyDownload("txt", "text/plain", historyTxt(historyRun));
    });
  }

  loadInitial();
  setInterval(pollNew, 15000);
})();
