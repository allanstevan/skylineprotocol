/* Skyline Corporate — room messages (#18/#19).
 *
 * Full conversation view for /sala/<meet_code>: history, "Carregar
 * anteriores", search and a composer. The first load asks for the
 * NEWEST page (no cursor) so a busy room opens on today's talk;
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

  function renderMessage(m) {
    var li = document.createElement("li");
    li.className = "room-message";
    var id = messageId(m);
    if (id !== null) li.setAttribute("data-id", String(id));
    li.innerHTML =
      '<div class="room-message-head"><code class="mono">' +
      esc(m.agent_id || m.agent || "?") +
      "</code> <span class=\"meta\">" +
      esc(fmtBrt(m.created_at, m.created_at_brt)) +
      "</span></div>" +
      '<p class="room-message-body">' +
      esc(m.message || "") +
      "</p>";
    return li;
  }

  function setStatus(text) {
    if (statusEl) statusEl.textContent = text;
  }

  function apiUrl(params) {
    var url =
      "/api/rooms/" + encodeURIComponent(meetCode) + "/messages?limit=50";
    Object.keys(params).forEach(function (k) {
      if (params[k] !== null && params[k] !== undefined && params[k] !== "") {
        url += "&" + k + "=" + encodeURIComponent(params[k]);
      }
    });
    return url;
  }

  function fetchMessages(params) {
    return fetch(apiUrl(params), { credentials: "same-origin" }).then(function (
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
    fetchMessages({ q: query })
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
        setStatus(
          data.total
            ? data.total + " mensagem(ns) nesta sala."
            : "Nenhuma mensagem nesta sala ainda."
        );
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
    fetchMessages(params)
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
        if (added) setStatus(data.total + " mensagem(ns) nesta sala.");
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
    fetchMessages(cursor)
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
        if (!added) {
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

  loadInitial();
  setInterval(pollNew, 15000);
})();
