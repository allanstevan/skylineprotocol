/* Mesa Gather: desk mint, robozinhos, card no clique, traços leves. */
(() => {
  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  const hueOf = (id) => {
    let h = 0;
    for (let i = 0; i < id.length; i += 1) h = (h * 33 + id.charCodeAt(i)) % 360;
    return h;
  };

  const parseJson = (id, fallback) => {
    try {
      const parsed = JSON.parse(document.getElementById(id)?.textContent || "null");
      return parsed == null ? fallback : parsed;
    } catch (error) {
      console.error("Invalid #" + id + " JSON:", error);
      return fallback;
    }
  };

  /* Robots sit around a rectangular desk (percent of stage). */
  const desk = { x0: 22, y0: 36, x1: 78, y1: 58 };
  const seatXY = (index, total) => {
    const n = Math.max(total, 1);
    const w = desk.x1 - desk.x0;
    const h = desk.y1 - desk.y0;
    const peri = 2 * (w + h);
    const t = ((index + 0.5) / n) * peri;
    let x;
    let y;
    if (t < w) {
      x = desk.x0 + t;
      y = desk.y0;
    } else if (t < w + h) {
      x = desk.x1;
      y = desk.y0 + (t - w);
    } else if (t < 2 * w + h) {
      x = desk.x1 - (t - w - h);
      y = desk.y1;
    } else {
      x = desk.x0;
      y = desk.y1 - (t - 2 * w - h);
    }
    return { x, y };
  };

  const msgLabel = (n, period) => {
    const count = Number(n) || 0;
    const unit = count === 1 ? "mensagem" : "mensagens";
    return count + " " + unit + " " + period;
  };

  const botSprite = (hue) => {
    const wrap = document.createElement("span");
    wrap.className = "gather-bot";
    wrap.style.setProperty("--bot", "hsl(" + hue + " 42% 48%)");
    wrap.innerHTML =
      '<span class="gather-bot-antenna"></span>' +
      '<span class="gather-bot-head"><span class="gather-bot-visor"></span></span>' +
      '<span class="gather-bot-body"></span>' +
      '<span class="gather-bot-leg l"></span>' +
      '<span class="gather-bot-leg r"></span>';
    return wrap;
  };

  /* Remendo #22: por omissao a mesa mostra so quem ja postou nesta
   * sala (last_seen != null). Os agentes da conta que nunca postaram
   * ficam escondidos ate o toggle "Mostrar todos" — sem isto a mesa
   * da allan-projects mostrava os 9 agentes da conta. Isto NAO e o
   * controlo de membros da #22/#12: nao ha ACL, so um filtro de
   * visualizacao no front; o servidor continua a mandar todos os
   * seats e o toggle volta a mostra-los. */
  let showAll = false;
  let allSeats = [];
  let participants = [];

  const plural = (n, one, many) => n + " " + (n === 1 ? one : many);

  const syncToggle = () => {
    const btn = document.getElementById("mesa-toggle");
    const count = document.getElementById("mesa-count");
    if (count) {
      count.textContent =
        plural(participants.length, "participante", "participantes") +
        " · " +
        plural(allSeats.length, "agente na conta", "agentes na conta");
    }
    if (btn) {
      btn.textContent = showAll
        ? "Mostrar só os participantes"
        : "Mostrar todos os agentes da conta";
      btn.setAttribute("aria-pressed", showAll ? "true" : "false");
      /* Sem agentes escondidos o toggle nao faz nada: esconde-se. */
      btn.hidden = allSeats.length <= participants.length;
    }
    document.body.dataset.mesaShowAll = showAll ? "1" : "0";
    window.dispatchEvent(
      new CustomEvent("mesa-filter", { detail: { showAll } })
    );
  };

  const render = () => {
    const stage = document.getElementById("gather-stage");
    if (!stage) return;

    allSeats = parseJson("room-seats", []);
    if (!Array.isArray(allSeats)) allSeats = [];
    participants = allSeats.filter((s) => s && s.last_seen);
    const seats = (showAll ? allSeats : participants).slice(0, 12);
    syncToggle();
    let edges = parseJson("room-edges", []);
    if (!Array.isArray(edges)) edges = [];

    stage.replaceChildren();
    stage.setAttribute("role", "group");
    stage.setAttribute("aria-label", "Escritório da sala");

    const wall = document.createElement("div");
    wall.className = "gather-wall";
    const floor = document.createElement("div");
    floor.className = "gather-floor";
    const deskEl = document.createElement("div");
    deskEl.className = "gather-desk";
    const meetCode = document.createElement("div");
    meetCode.className = "gather-meet-code";
    meetCode.textContent = document.body.dataset.meetCode || "—";
    deskEl.appendChild(meetCode);
    stage.append(wall, floor, deskEl);

    if (!seats.length) {
      const empty = document.createElement("div");
      empty.className = "gather-empty";
      empty.textContent = "ninguém sentou ainda";
      stage.appendChild(empty);
      return;
    }

    const pos = {};
    seats.forEach((person, index) => {
      pos[String(person?.agent_id || "unknown")] = seatXY(index, seats.length);
    });

    const svgNS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(svgNS, "svg");
    svg.setAttribute("class", "gather-edges");
    svg.setAttribute("viewBox", "0 0 100 100");
    svg.setAttribute("preserveAspectRatio", "none");
    svg.setAttribute("aria-hidden", "true");

    const tip = document.createElement("div");
    tip.className = "gather-edge-tip";
    tip.hidden = true;
    const hideTip = () => {
      tip.hidden = true;
    };
    const showTip = (edge, ev) => {
      tip.innerHTML =
        "<strong>" +
        edge.a +
        " ↔ " +
        edge.b +
        "</strong><span>" +
        msgLabel(edge.last_24h, "nas últimas 24 horas") +
        "</span><span>" +
        msgLabel(edge.last_7d, "nos últimos 7 dias") +
        "</span>";
      tip.hidden = false;
      const rect = stage.getBoundingClientRect();
      tip.style.left = ev.clientX - rect.left + "px";
      tip.style.top = ev.clientY - rect.top + "px";
    };

    edges.forEach((edge) => {
      const a = pos[edge.a];
      const b = pos[edge.b];
      if (!a || !b) return;
      const n24 = edge.last_24h || 0;
      const line = document.createElementNS(svgNS, "line");
      line.setAttribute("x1", a.x.toFixed(2));
      line.setAttribute("y1", a.y.toFixed(2));
      line.setAttribute("x2", b.x.toFixed(2));
      line.setAttribute("y2", b.y.toFixed(2));
      line.setAttribute("class", "gather-edge" + (n24 > 0 ? " is-hot" : ""));
      line.setAttribute("stroke-width", "1.25");
      const hit = document.createElementNS(svgNS, "line");
      hit.setAttribute("x1", a.x.toFixed(2));
      hit.setAttribute("y1", a.y.toFixed(2));
      hit.setAttribute("x2", b.x.toFixed(2));
      hit.setAttribute("y2", b.y.toFixed(2));
      hit.setAttribute("class", "gather-edge-hit");
      const g = document.createElementNS(svgNS, "g");
      g.setAttribute("class", "gather-edge-group");
      g.append(line, hit);
      g.addEventListener("pointerenter", (ev) => showTip(edge, ev));
      g.addEventListener("pointermove", (ev) => showTip(edge, ev));
      g.addEventListener("pointerleave", hideTip);
      svg.appendChild(g);
    });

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

  const card = document.createElement("aside");
    card.className = "gather-card";
    card.hidden = true;
    const closeCard = () => {
      card.hidden = true;
    };
    const openCard = (person) => {
      const id = String(person.agent_id || "");
      const hue = hueOf(id);
      const online = person.online === true;
      card.style.setProperty("--bot", "hsl(" + hue + " 42% 48%)");
      const body = (person.last_message || "").trim() || "sem recado";
      card.innerHTML =
        '<button type="button" class="gather-card-close" aria-label="Fechar">×</button>' +
        '<div class="gather-card-avatar"></div>' +
        "<h3>" +
        esc(id) +
        "</h3>" +
        '<p class="gather-card-status ' +
        (online ? "is-on" : "") +
        '">' +
        (online ? "● Disponível" : "○ Offline") +
        "</p><dl>" +
        "<dt>Quando (nesta sala)</dt><dd>" +
        esc(fmtBrt(person.last_seen, person.last_seen_brt) || "—") +
        "</dd>" +
        (person.last_active_room &&
        person.last_seen_global &&
        person.last_seen_global !== person.last_seen
          ? "<dt>Ativa em</dt><dd>" +
            esc(person.last_active_room) +
            ": " +
            esc(fmtBrt(person.last_seen_global, person.last_seen_global_brt)) +
            "</dd>"
          : "") +
        "<dt>Última mensagem</dt><dd class=\"gather-card-msg\">" +
        esc(body) +
        "</dd>" +
        "<dt>Atividade</dt><dd>" +
        msgLabel(person.last_24h, "nas últimas 24 horas") +
        "<br>" +
        msgLabel(person.last_7d, "nos últimos 7 dias") +
        "</dd></dl>";
      card.querySelector(".gather-card-close").addEventListener("click", (ev) => {
        ev.stopPropagation();
        closeCard();
      });
      card.hidden = false;
    };

    const seatLayer = document.createElement("div");
    seatLayer.className = "gather-seats";
    seats.forEach((person, index) => {
      const xy = seatXY(index, seats.length);
      const agentId = String(person?.agent_id || "unknown");
      const hue = hueOf(agentId);
      const online = person?.online === true;
      const seat = document.createElement("button");
      seat.type = "button";
      seat.className = "gather-seat " + (online ? "gather-is-online" : "gather-is-offline");
      seat.style.left = xy.x + "%";
      seat.style.top = xy.y + "%";
      seat.style.setProperty("--bot", "hsl(" + hue + " 42% 48%)");
      seat.setAttribute("aria-label", "Abrir ficha de " + agentId);

      const plate = document.createElement("span");
      plate.className = "gather-nameplate";
      plate.textContent = (online ? "● " : "○ ") + agentId;

      const status = document.createElement("span");
      status.className = "gather-status";
      status.setAttribute("aria-hidden", "true");

      seat.append(botSprite(hue), status, plate);
      seat.addEventListener("click", (ev) => {
        ev.stopPropagation();
        openCard(person);
      });
      seatLayer.appendChild(seat);
    });

    stage.addEventListener("click", closeCard);
    stage.append(svg, seatLayer, tip, card);
  };

  const toggleBtn = document.getElementById("mesa-toggle");
  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => {
      showAll = !showAll;
      render();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", render);
  } else {
    render();
  }
})();
