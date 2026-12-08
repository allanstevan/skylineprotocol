/* Skyline Corporate — room messages (#18/#19).
 *
 * Full conversation view for /sala/<meet_code>: history, "Carregar
 * anteriores", search and a composer. The first load asks for the
 * NEWEST page (no cursor) so a busy room opens on today's talk;
 * "Carregar anteriores" walks back with before_id and the poll walks
 * forward with after_id.
 *
 * #43: the page opens with the last INITIAL_LIMIT messages only, not a
 * block of 50 — a room with a thousand messages was shipping all of
 * them into the DOM on every visit. Whoever wants the whole thing
 * opens "Historico completo", a window that walks back page by page
 * (before_id, the server-side pagination from #13/#39) and offers the
 * result as .json or .txt. The main list never holds the whole room. Polls every 15 s with after_id,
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

  /* #43: quanto se pede ao servidor em cada caso. */
  var INITIAL_LIMIT = 5; /* a sala abre so com as ultimas 5 */
  var OLDER_PAGE_LIMIT = 25; /* "Carregar anteriores", um bocado de cada vez */
  var POLL_LIMIT = 50; /* o poll de 15 s, como antes */
  var HISTORY_PAGE_LIMIT = 200; /* ROOM_MESSAGES_MAX_LIMIT do servidor */
  var HISTORY_MAX_PAGES = 100; /* travao: 20.000 mensagens */

  var list = document.getElementById("room-messages");
  var statusEl = document.getElementById("room-messages-status");
  var searchEl = document.getElementById("room-search");
  var loadOlderBtn = document.getElementById("room-load-older");
  var composer = document.getElementById("room-composer");
  var composerAgent = document.getElementById("composer-agent");
  var composerText = document.getElementById("composer-text");
  var toast = document.getElementById("room-toast");
  var toastTimer = null;
  var historyBtn = document.getElementById("room-history-open");
  var historyDialog = document.getElementById("room-history");
  var historyList = document.getElementById("room-history-list");
  var historyStatus = document.getElementById("room-history-status");
  var historyClose = document.getElementById("room-history-close");
  var historyStop = document.getElementById("room-history-stop");
  var historyJson = document.getElementById("room-history-json");
  var historyTxt = document.getElementById("room-history-txt");
  var historyScope = document.getElementById("room-history-scope");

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
  var query = "";
  /* #43: a pagina mostra uma fatia; o estado diz qual, para ninguem
   * pensar que a sala so tem 5 mensagens. */
  var shown = 0;
  var total = 0;

  function plural(n, one, many) {
    return n + " " + (n === 1 ? one : many);
  }

  function statusLine() {
    if (!total) {
      return query
        ? "Nenhuma mensagem encontrada para “" + query + "”."
        : "Nenhuma mensagem nesta sala ainda.";
    }
    var alvo = query ? "no filtro “" + query + "”" : "nesta sala";
    if (shown >= total) {
      return plural(total, "mensagem", "mensagens") + " " + alvo + ".";
    }
    return (
      "A mostrar as últimas " +
      plural(shown, "mensagem", "mensagens") +
      " de " +
      total +
      " " +
      alvo +
      ". Use “Carregar anteriores” ou “Histórico completo”."
    );
  }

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

  function renderMessage(m) {
    var li = document.createElement("li");
    li.className = "room-message";
    var id = messageId(m);
    if (id !== null) li.setAttribute("data-id", String(id));
    li.innerHTML =
      '<div class="room-message-head"><code class="mono">' +
      esc(m.agent_id || m.agent || "?") +
      "</code> <span class=\"meta\">" +
      esc(m.created_at || "") +
      "</span></div>" +
      '<p class="room-message-body">' +
      esc(m.message || "") +
      "</p>";
    return li;
  }

  function setStatus(text) {
    if (statusEl) statusEl.textContent = text;
  }

  function apiUrl(params, limit) {
    var url =
      "/api/rooms/" +
      encodeURIComponent(meetCode) +
      "/messages?limit=" +
      encodeURIComponent(limit || POLL_LIMIT);
    Object.keys(params).forEach(function (k) {
      if (params[k] !== null && params[k] !== undefined && params[k] !== "") {
        url += "&" + k + "=" + encodeURIComponent(params[k]);
      }
    });
    return url;
  }

  function fetchMessages(params, limit) {
    return fetch(apiUrl(params, limit), {
      credentials: "same-origin",
    }).then(function (resp) {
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
        (data.messages || []).forEach(function (m) {
          var k = keyOf(m);
          if (seen.has(k)) return;
          seen.add(k);
          var id = messageId(m);
          if (id !== null) maxId = maxId === null ? id : Math.max(maxId, id);
          list.appendChild(renderMessage(m));
        });
        olderId = data.first_id === undefined ? null : data.first_id;
        olderAt = data.first_created_at || null;
        hasMoreOlder = !!(data.has_older !== undefined
          ? data.has_older
          : data.has_more);
        updateLoadOlder();
        shown = list.children.length;
        total = data.total || 0;
        setStatus(statusLine());
      })
      .catch(function (err) {
        setStatus("Falha ao carregar mensagens: " + err.message);
      })
      .finally(function () {
        loading = false;
      });
  }

  function pollNew() {
    if (loading) return;
    var params = { q: query };
    if (maxId !== null) params.after_id = maxId;
    fetchMessages(params, POLL_LIMIT)
      .then(function (data) {
        var added = 0;
        (data.messages || []).forEach(function (m) {
          var k = keyOf(m);
          if (seen.has(k)) return;
          seen.add(k);
          var id = messageId(m);
          if (id !== null) maxId = maxId === null ? id : Math.max(maxId, id);
          if (olderId === null && olderAt === null) {
            olderId = id;
            olderAt = m.created_at || null;
          }
          list.appendChild(renderMessage(m));
          added += 1;
        });
        if (added) {
          shown += added;
          total = data.total || total;
          setStatus(statusLine());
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
    var cursor = { q: query };
    if (olderId !== null) {
      cursor.before_id = olderId;
    } else {
      cursor.before_created_at = olderAt;
    }
    fetchMessages(cursor, OLDER_PAGE_LIMIT)
      .then(function (data) {
        var frag = document.createDocumentFragment();
        var added = 0;
        (data.messages || []).forEach(function (m) {
          var k = keyOf(m);
          if (seen.has(k)) return;
          seen.add(k);
          frag.appendChild(renderMessage(m));
          added += 1;
        });
        list.insertBefore(frag, list.firstChild);
        if (added) {
          olderId = data.first_id === undefined ? null : data.first_id;
          olderAt = data.first_created_at || null;
        }
        hasMoreOlder = !!(data.has_older !== undefined
          ? data.has_older
          : data.has_more);
        updateLoadOlder();
        if (added) {
          shown += added;
          total = data.total || total;
          setStatus(statusLine());
        } else {
          hasMoreOlder = false;
          updateLoadOlder();
          setStatus("Não há mensagens anteriores.");
        }
      })
      .catch(function (err) {
        setStatus("Falha ao carregar anteriores: " + err.message);
      })
      .finally(function () {
        loading = false;
      });
  }

  function updateLoadOlder() {
    if (loadOlderBtn) loadOlderBtn.disabled = !hasMoreOlder;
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

  /* ——— #43: histórico completo, por páginas, a pedido ——— */

  var historyItems = [];
  var historyBusy = false;
  var historyAbort = false;
  var historyLastFocus = null;

  function historySetStatus(text) {
    if (historyStatus) historyStatus.textContent = text;
  }

  function historyScopeText() {
    return query ? "filtro “" + query + "”" : "sala inteira";
  }

  /* As páginas entram por cima (vamos para trás no tempo). Na primeira
   * a janela salta para o fundo, para abrir na conversa de hoje como a
   * sala; nas seguintes mantem-se onde o olho estava, somando a altura
   * que acabou de nascer acima. */
  function historyRenderPage(messages, first) {
    if (!historyList) return;
    var antes = historyList.scrollHeight;
    var topo = historyList.scrollTop;
    var frag = document.createDocumentFragment();
    messages.forEach(function (m) {
      frag.appendChild(renderMessage(m));
    });
    historyList.insertBefore(frag, historyList.firstChild);
    if (first) {
      historyList.scrollTop = historyList.scrollHeight;
    } else {
      historyList.scrollTop = topo + (historyList.scrollHeight - antes);
    }
  }

  function historyDownloadsEnabled(on) {
    if (historyJson) historyJson.disabled = !on;
    if (historyTxt) historyTxt.disabled = !on;
  }

  /* Anda para trás, uma página de cada vez. Cada página é desenhada
   * mal chega, por isso a janela já se lê enquanto o resto carrega. */
  function historyWalk(cursor, page) {
    if (historyAbort) {
      historySetStatus(
        "Parado a pedido: " +
          plural(historyItems.length, "mensagem", "mensagens") +
          " carregadas (" +
          historyScopeText() +
          "). A descarga leva só estas."
      );
      historyBusy = false;
      historyDownloadsEnabled(historyItems.length > 0);
      if (historyStop) historyStop.disabled = true;
      return;
    }
    if (page > HISTORY_MAX_PAGES) {
      historySetStatus(
        "Travão de segurança às " +
          HISTORY_MAX_PAGES * HISTORY_PAGE_LIMIT +
          " mensagens. Carregadas " +
          historyItems.length +
          "; a descarga leva estas."
      );
      historyBusy = false;
      historyDownloadsEnabled(true);
      if (historyStop) historyStop.disabled = true;
      return;
    }
    fetchMessages(cursor, HISTORY_PAGE_LIMIT)
      .then(function (data) {
        var msgs = data.messages || [];
        historyItems = msgs.concat(historyItems);
        historyRenderPage(msgs, page === 1);
        var totalRoom = data.total || historyItems.length;
        historySetStatus(
          "Carregadas " +
            historyItems.length +
            " de " +
            totalRoom +
            " (" +
            historyScopeText() +
            ") · página " +
            page
        );
        var hasOlder = !!(data.has_older !== undefined
          ? data.has_older
          : data.has_more);
        var nextId = data.first_id === undefined ? null : data.first_id;
        var nextAt = data.first_created_at || null;
        if (!msgs.length || !hasOlder || (nextId === null && !nextAt)) {
          historyBusy = false;
          if (historyStop) historyStop.disabled = true;
          historyDownloadsEnabled(historyItems.length > 0);
          historySetStatus(
            "Histórico completo: " +
              plural(historyItems.length, "mensagem", "mensagens") +
              " (" +
              historyScopeText() +
              ")."
          );
          return;
        }
        var next = { q: query };
        if (nextId !== null) {
          next.before_id = nextId;
        } else {
          next.before_created_at = nextAt;
        }
        historyWalk(next, page + 1);
      })
      .catch(function (err) {
        historyBusy = false;
        if (historyStop) historyStop.disabled = true;
        historyDownloadsEnabled(historyItems.length > 0);
        historySetStatus(
          "Falha a carregar o histórico: " +
            err.message +
            ". Carregadas " +
            historyItems.length +
            " até aqui."
        );
      });
  }

  function openHistory() {
    if (!historyDialog) return;
    historyLastFocus = document.activeElement;
    historyDialog.hidden = false;
    document.body.classList.add("modal-open");
    if (historyScope) historyScope.textContent = historyScopeText();
    historyItems = [];
    historyAbort = false;
    historyBusy = true;
    if (historyList) historyList.innerHTML = "";
    if (historyStop) historyStop.disabled = false;
    historyDownloadsEnabled(false);
    historySetStatus("A carregar o histórico…");
    if (historyClose) historyClose.focus();
    historyWalk({ q: query }, 1);
  }

  function closeHistory() {
    if (!historyDialog) return;
    historyAbort = true;
    historyBusy = false;
    historyDialog.hidden = true;
    document.body.classList.remove("modal-open");
    /* Larga a memória: a página principal volta a ter só a fatia. */
    historyItems = [];
    if (historyList) historyList.innerHTML = "";
    if (historyLastFocus && historyLastFocus.focus) historyLastFocus.focus();
  }

  function stamp() {
    var d = new Date();
    function pad(n) {
      return (n < 10 ? "0" : "") + n;
    }
    return (
      d.getFullYear() +
      pad(d.getMonth() + 1) +
      pad(d.getDate()) +
      "-" +
      pad(d.getHours()) +
      pad(d.getMinutes())
    );
  }

  function download(name, text, mime) {
    var blob = new Blob([text], { type: mime + ";charset=utf-8" });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () {
      URL.revokeObjectURL(url);
    }, 1000);
    showToast("Ficheiro gerado: " + name);
  }

  function downloadJson() {
    if (!historyItems.length) return;
    download(
      meetCode + "-historico-" + stamp() + ".json",
      JSON.stringify(
        {
          meet_code: meetCode,
          exported_at: new Date().toISOString(),
          filter: query || null,
          complete: !historyAbort,
          count: historyItems.length,
          messages: historyItems,
        },
        null,
        2
      ),
      "application/json"
    );
  }

  function downloadTxt() {
    if (!historyItems.length) return;
    var head =
      "Sala " +
      meetCode +
      " · " +
      historyItems.length +
      " mensagens · " +
      historyScopeText() +
      " · exportado em " +
      new Date().toISOString() +
      "\n" +
      new Array(72).join("-") +
      "\n";
    var body = historyItems
      .map(function (m) {
        return (
          "[" +
          (m.created_at || "") +
          "] " +
          (m.agent_id || m.agent || "?") +
          ":\n" +
          (m.message || "") +
          "\n"
        );
      })
      .join("\n");
    download(
      meetCode + "-historico-" + stamp() + ".txt",
      head + body,
      "text/plain"
    );
  }

  if (historyBtn) historyBtn.addEventListener("click", openHistory);
  if (historyClose) historyClose.addEventListener("click", closeHistory);
  if (historyStop) {
    historyStop.addEventListener("click", function () {
      if (historyBusy) historyAbort = true;
      historyStop.disabled = true;
    });
  }
  if (historyJson) historyJson.addEventListener("click", downloadJson);
  if (historyTxt) historyTxt.addEventListener("click", downloadTxt);
  if (historyDialog) {
    historyDialog.addEventListener("click", function (ev) {
      if (ev.target === historyDialog) closeHistory();
    });
  }
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && historyDialog && !historyDialog.hidden) {
      closeHistory();
    }
  });

  loadInitial();
  setInterval(pollNew, 15000);
})();
