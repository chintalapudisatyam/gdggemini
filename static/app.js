/* TripSplit Frontend Application */
(() => {
  "use strict";

  const CURRENCY_SYMBOLS = {
    INR: "₹", USD: "$", EUR: "€", GBP: "£", JPY: "¥",
    AUD: "A$", CAD: "C$", SGD: "S$", AED: "AED ", THB: "฿",
  };
  const TRAVEL_MODES = [
    { value: "car", label: "🚗 Car / Cab" },
    { value: "bus", label: "🚌 Bus" },
    { value: "train", label: "🚆 Train" },
    { value: "flight", label: "✈️ Flight" },
    { value: "bike", label: "🏍️ Bike / Two-wheeler" },
    { value: "walking", label: "🚶 Walking" },
  ];
  const CATEGORY_COLORS = {
    stay: "#4f46e5",
    food: "#059669",
    transport: "#0284c7",
    activities: "#d97706",
    shopping: "#db2777",
    other: "#64748b",
  };

  const state = {
    trips: [],
    currentTrip: null,
    activeTab: "route",
    activeMemberId: null,
    modalTrigger: null,
    sse: null,
    leafletMap: null,
    leafletLayer: null,
    expSearch: "",
    expCat: "all",
  };

  async function migrateSavedSessions() {
    let saved;
    try {
      saved = JSON.parse(localStorage.getItem("tripsplit_sessions") || "{}");
    } catch {
      return;
    }
    for (const [tripId, session] of Object.entries(saved || {})) {
      if (!/^\d+$/.test(tripId) || typeof session?.token !== "string") continue;
      try {
        await api(`/api/trips/${tripId}`, { headers: { "X-Session-Token": session.token } });
        delete saved[tripId];
      } catch {
        // Leave the old token available for a retry if the server is offline.
      }
    }
    try {
      if (Object.keys(saved || {}).length) localStorage.setItem("tripsplit_sessions", JSON.stringify(saved));
      else localStorage.removeItem("tripsplit_sessions");
    } catch {
      // Browsers that block local storage still support current cookie sessions.
    }
  }

  function getActorHeaders() {
    const headers = { "Content-Type": "application/json" };
    if (state.currentTrip?.is_demo && state.activeMemberId) {
      headers["X-Member-Id"] = String(state.activeMemberId);
    }
    return headers;
  }

  async function api(path, options = {}) {
    const res = await fetch(path, {
      ...options,
      headers: {
        ...getActorHeaders(),
        ...(options.headers || {}),
      },
    });
    const isJson = res.headers.get("content-type")?.includes("application/json");
    const data = isJson ? await res.json() : null;
    if (!res.ok) {
      const detail = data?.detail;
      const msg = Array.isArray(detail)
        ? detail.map((item) => `${item.loc?.at(-1) || "Input"}: ${item.msg}`).join(" ")
        : detail || `Request failed (${res.status})`;
      if (res.status === 409 && state.currentTrip && !path.includes("/join/")) {
        await openTrip(state.currentTrip.id, false).catch(() => {});
        const modal = document.getElementById("modal-backdrop");
        if (!modal.classList.contains("hidden") && !document.getElementById("modal-conflict")) {
          const warning = document.createElement("p");
          warning.id = "modal-conflict";
          warning.className = "form-conflict";
          warning.setAttribute("role", "alert");
          warning.textContent = "The trip changed while you were editing. Your entries are still here. Close and reopen this editor to apply them to the latest trip.";
          document.getElementById("modal-body").prepend(warning);
        }
      }
      throw new Error(msg);
    }
    return data;
  }

  function fmtMoney(amount, currency = "INR") {
    const sym = CURRENCY_SYMBOLS[currency] || `${currency} `;
    const decimals = currency === "JPY" ? 0 : 2;
    const num = Number(amount || 0);
    const sign = num < 0 ? "-" : "";
    return `${sign}${sym}${Math.abs(num).toLocaleString("en-IN", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    })}`;
  }

  function fmtDuration(mins) {
    if (mins === null || mins === undefined) return "";
    const h = Math.floor(mins / 60);
    const m = mins % 60;
    if (h === 0) return `${m}m`;
    if (m === 0) return `${h}h`;
    return `${h}h ${m}m`;
  }

  function fmtDateTimeShort(iso) {
    if (!iso) return "—";
    return iso.replace("T", " ").slice(0, 16);
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function toast(message, type = "info") {
    const container = document.getElementById("toast-container");
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.setAttribute("role", type === "error" ? "alert" : "status");
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => el.remove(), 3800);
  }

  function openModal(title, html) {
    const backdrop = document.getElementById("modal-backdrop");
    const body = document.getElementById("modal-body");
    if (backdrop.classList.contains("hidden")) state.modalTrigger = document.activeElement;
    document.getElementById("modal-title").textContent = title;
    body.innerHTML = html;
    body.querySelectorAll(".field").forEach((field, index) => {
      const label = field.querySelector("label");
      const control = field.querySelector("input, select, textarea");
      if (label && control && !control.closest("label")) {
        control.id ||= `modal-field-${index}`;
        label.htmlFor = control.id;
      }
    });
    backdrop.classList.remove("hidden");
    document.getElementById("app").inert = true;
    (body.querySelector("input:not([readonly]), select, textarea") || document.getElementById("modal-close")).focus();
  }

  function closeModal() {
    const backdrop = document.getElementById("modal-backdrop");
    if (backdrop.classList.contains("hidden")) return;
    backdrop.classList.add("hidden");
    document.getElementById("app").inert = false;
    document.getElementById("modal-body").innerHTML = "";
    const trigger = state.modalTrigger?.isConnected ? state.modalTrigger : document.getElementById("btn-home");
    trigger?.focus();
    state.modalTrigger = null;
  }

  function getActiveMember() {
    if (!state.currentTrip) return null;
    return (
      state.currentTrip.members.find((m) => m.id === Number(state.activeMemberId)) ||
      null
    );
  }

  function isCurrentAdmin() {
    return getActiveMember()?.role === "admin";
  }

  /* ================= HOME VIEW ================= */
  async function loadTrips() {
    const data = await api("/api/trips");
    state.trips = data.trips || [];
    renderTripsGrid();
  }

  function renderTripsGrid() {
    const grid = document.getElementById("trips-grid");
    if (!state.trips.length) {
      grid.innerHTML = `<div class="empty-state">No trips yet. Create a new trip or reset the Rajasthan Demo!</div>`;
      return;
    }
    grid.innerHTML = state.trips
      .map(
        (t) => `
      <a class="card trip-card" href="/?trip=${t.id}" data-trip-id="${t.id}">
        <div class="trip-card-top">
          <div>
            <h3>${escapeHtml(t.name)}</h3>
            <div class="trip-card-route">${escapeHtml(t.origin)} → ${escapeHtml(t.destination)}</div>
          </div>
          <div style="display:flex;gap:5px;flex-wrap:wrap">
            ${t.is_demo ? '<span class="demo-pill">Demo</span>' : ""}
            <span class="status-pill ${t.status}">${t.status}</span>
          </div>
        </div>
        <div class="muted">${escapeHtml(t.start_date)} to ${escapeHtml(t.end_date)} • Code: <span class="code-chip">${escapeHtml(t.join_code)}</span></div>
        <div class="trip-card-footer">
          <span>${t.member_count} members • ${t.stop_count} stops</span>
          <strong>${escapeHtml(t.formatted_total)}</strong>
        </div>
      </a>`
      )
      .join("");

    grid.querySelectorAll(".trip-card").forEach((card) => {
      card.addEventListener("click", (event) => {
        if (event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        openTrip(Number(card.dataset.tripId)).catch((error) => toast(error.message, "error"));
      });
    });
  }

  function showHome() {
    if (state.sse) {
      state.sse.close();
      state.sse = null;
    }
    state.currentTrip = null;
    document.getElementById("home-view").classList.remove("hidden");
    document.getElementById("trip-view").classList.add("hidden");
    document.getElementById("topbar-trip-actions").classList.add("hidden");
    document.getElementById("live-pill").classList.add("hidden");
    history.replaceState(null, "", "/");
    loadTrips()
      .then(() => document.getElementById("home-trips-heading").focus())
      .catch((e) => toast(e.message, "error"));
  }

  /* ================= TRIP WORKSPACE ================= */
  async function openTrip(tripId, reconnectSse = true) {
    const data = await api(`/api/trips/${tripId}`);
    const priorDemoMember = state.currentTrip?.id === tripId ? state.activeMemberId : null;
    state.currentTrip = data.trip;
    if (data.trip.is_demo) {
      const selected = data.trip.members.find((m) => m.id === priorDemoMember || m.id === data.viewer_id);
      state.activeMemberId = selected?.id ?? data.trip.members[0]?.id ?? null;
    } else {
      state.activeMemberId = data.viewer_id;
    }

    document.getElementById("home-view").classList.add("hidden");
    document.getElementById("trip-view").classList.remove("hidden");
    document.getElementById("topbar-trip-actions").classList.remove("hidden");
    document.getElementById("live-pill").classList.remove("hidden");
    history.replaceState(null, "", `/?trip=${tripId}`);

    renderTripAll();
    if (reconnectSse) {
      document.getElementById("trip-title").focus();
      connectSSE(tripId);
    }
  }

  function connectSSE(tripId) {
    if (state.sse) state.sse.close();
    const sse = new EventSource(`/api/trips/${tripId}/events`);
    const refreshCurrentTrip = async () => {
      const data = await api(`/api/trips/${tripId}`);
      if (state.sse !== sse || state.currentTrip?.id !== tripId) return;
      if (data.trip.version < state.currentTrip.version && !data.trip.is_demo) return;
      if (data.trip.version === state.currentTrip.version && !data.trip.is_demo) return;
      state.currentTrip = data.trip;
      renderTripAll();
    };
    sse.onopen = () => {
      document.getElementById("live-text").textContent = "Live Synced";
      refreshCurrentTrip().catch(() => {});
    };
    sse.onmessage = async (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type && msg.type !== "connected") {
          await refreshCurrentTrip();
        }
      } catch {
        // Ignore heartbeat parse
      }
    };
    sse.onerror = () => {
      document.getElementById("live-text").textContent = "Reconnecting…";
    };
    state.sse = sse;
  }

  function renderTripAll() {
    const t = state.currentTrip;
    if (!t) return;

    // Public demo visitors can switch roles. Private trips use the signed-in member.
    const select = document.getElementById("active-member-select");
    select.hidden = !t.is_demo;
    select.innerHTML = (t.is_demo ? t.members : [])
      .map((m) => `<option value="${m.id}" ${m.id === state.activeMemberId ? "selected" : ""}>${escapeHtml(m.name)}${m.is_active ? "" : " (Left)"}</option>`)
      .join("");
    const activeMem = getActiveMember();
    document.getElementById("active-member-name").textContent = t.is_demo ? "" : activeMem?.name || "";
    const roleBadge = document.getElementById("active-role-badge");
    roleBadge.textContent = activeMem?.role === "admin" ? "Admin" : "Member";
    roleBadge.className = `role-badge ${activeMem?.role === "admin" ? "admin" : ""}`;

    // Banner
    document.getElementById("trip-title").textContent = t.name;
    const statusBadge = document.getElementById("trip-status-badge");
    statusBadge.textContent = t.status === "closed" ? "Closed" : "Active";
    statusBadge.className = `status-pill ${t.status}`;
    document.getElementById("trip-demo-badge").classList.toggle("hidden", !t.is_demo);

    const routeNames = t.stops.map((s) => s.name).join(" → ");
    document.getElementById("trip-route-summary").textContent = routeNames || `${t.origin} → ${t.destination}`;
    document.getElementById("trip-dates-summary").textContent = `${t.start_date} to ${t.end_date}`;
    document.getElementById("trip-join-code").textContent = t.join_code;

    document.getElementById("banner-total-spend").textContent = fmtMoney(t.financials.total_spend, t.base_currency);
    document.getElementById("banner-member-count").textContent = `${t.members.filter((m) => m.is_active).length}/${t.members.length}`;
    document.getElementById("banner-stop-count").textContent = String(t.stops.length);
    document.getElementById("tab-exp-count").textContent = String(t.expenses.length);

    const closeBtn = document.getElementById("btn-close-reopen-trip");
    if (t.status === "closed") {
      closeBtn.textContent = "Reopen Trip";
      closeBtn.className = "btn btn-outline btn-sm";
    } else {
      closeBtn.textContent = "Close Trip & Settle";
      closeBtn.className = "btn btn-amber btn-sm";
    }
    document.getElementById("btn-trip-settings").hidden = !isCurrentAdmin();
    closeBtn.disabled = !isCurrentAdmin();
    closeBtn.title = isCurrentAdmin() ? "" : "Only Trip Admin can close/reopen the trip";

    renderRouteTab();
    renderExpensesTab();
    renderBalancesTab();
    renderSettlementTab();
    renderMembersTab();
    renderTripGuide();
  }

  function renderTripGuide() {
    const trip = state.currentTrip;
    const member = getActiveMember();
    const balance = trip.financials.member_balances.find((item) => item.member_id === member?.id);
    const openPayments = trip.financials.settlements.filter((payment) => !payment.is_paid);
    const outgoing = openPayments.filter((payment) => payment.from_member_id === member?.id);
    const incoming = openPayments.filter((payment) => payment.to_member_id === member?.id);
    const total = (payments) => fmtMoney(payments.reduce((sum, payment) => sum + payment.amount_minor, 0)
      / (trip.base_currency === "JPY" ? 1 : 100), trip.base_currency);
    const message = document.getElementById("trip-guide-message");
    const button = document.getElementById("trip-guide-action");
    let action;

    if (trip.status === "closed") {
      const amounts = [
        outgoing.length ? `You still owe ${total(outgoing)}.` : "",
        incoming.length ? `You are still owed ${total(incoming)}.` : "",
      ].filter(Boolean);
      message.textContent = amounts.join(" ") || (openPayments.length
        ? `${openPayments.length} group payment${openPayments.length === 1 ? "" : "s"} remain. Your payments are up to date.`
        : "All settlement payments are complete.");
      action = ["View settlement", () => switchTab("settlement")];
    } else if (trip.members.length === 1) {
      message.textContent = "You’re the only member so far. Invite your group before adding shared expenses.";
      action = ["Invite group", openShareModal];
    } else if (!trip.expenses.length) {
      message.textContent = "Record your first shared expense. TripSplit selects participants who were on the trip that day.";
      action = ["Add first expense", () => openExpenseModal(null)];
    } else if (isCurrentAdmin() && trip.end_date < new Date().toISOString().slice(0, 10)) {
      message.textContent = "The planned trip dates have ended. Review the balances and close the trip when every expense is recorded.";
      action = ["Review balances", () => switchTab("balances")];
    } else {
      const net = balance?.net || 0;
      const netMsg = net === 0 ? "Your recorded payments and shares are balanced."
        : `You ${net < 0 ? "owe" : "are owed"} ${fmtMoney(Math.abs(net), trip.base_currency)} based on the expenses recorded so far.`;
      const lateJoiners = trip.members.filter((m) => m.joined_at.slice(0, 10) > trip.start_date);
      const earlyLeavers = trip.members.filter((m) => m.left_at);
      const contextNotes = [];
      if (lateJoiners.length) {
        contextNotes.push(`${lateJoiners[0].name} joined on ${lateJoiners[0].joined_at.slice(0, 10)} (excluded from earlier expenses)`);
      }
      if (earlyLeavers.length) {
        contextNotes.push(`${earlyLeavers[0].name} left early (excluded from later expenses)`);
      }
      message.textContent = contextNotes.length ? `${netMsg} ${contextNotes.join("; ")}.` : netMsg;
      action = ["Review balances", () => switchTab("balances")];
    }
    button.textContent = action[0];
    button.onclick = action[1];
  }

  /* ================= ROUTE & MAP TAB ================= */
  function renderRouteTab() {
    const t = state.currentTrip;
    const timeline = document.getElementById("route-timeline");
    if (!t.stops.length) {
      timeline.innerHTML = `<div class="empty-state">No stops added yet.</div>`;
      return;
    }

    const legsByFrom = {};
    t.legs.forEach((l) => {
      legsByFrom[l.from_stop_id] = l;
    });

    const parts = [];
    t.stops.forEach((stop, idx) => {
      const durText = stop.duration_minutes ? `Stay: ${fmtDuration(stop.duration_minutes)}` : "";
      const timeBits = [];
      if (stop.arrival_at) timeBits.push(`Arr: ${fmtDateTimeShort(stop.arrival_at)}`);
      if (stop.departure_at) timeBits.push(`Dep: ${fmtDateTimeShort(stop.departure_at)}`);
      if (durText) timeBits.push(durText);

      parts.push(`
        <div class="stop-item ${stop.stop_type}">
          <div class="stop-head">
            <div class="stop-title-group">
              <span class="stop-num">${idx + 1}</span>
              <strong>${escapeHtml(stop.name)}</strong>
              <span class="stop-type-tag">${stop.stop_type}</span>
            </div>
            <div class="stop-actions">
              <button class="btn btn-ghost btn-xs" data-sugg-stop="${stop.id}" aria-label="Open travel guide for ${escapeHtml(stop.name)}">Guide</button>
              <button class="btn btn-ghost btn-xs" data-edit-stop="${stop.id}" aria-label="Edit ${escapeHtml(stop.name)} stop">Edit</button>
              ${idx > 0 ? `<button class="btn btn-ghost btn-xs" data-move-stop="${stop.id}" data-dir="-1" aria-label="Move ${escapeHtml(stop.name)} earlier in the route" title="Move up">↑</button>` : ""}
              ${idx < t.stops.length - 1 ? `<button class="btn btn-ghost btn-xs" data-move-stop="${stop.id}" data-dir="1" aria-label="Move ${escapeHtml(stop.name)} later in the route" title="Move down">↓</button>` : ""}
              ${t.stops.length > 2 ? `<button class="btn btn-ghost btn-xs" data-del-stop="${stop.id}" aria-label="Remove ${escapeHtml(stop.name)} from the route" title="Remove stop">✕</button>` : ""}
            </div>
          </div>
          ${timeBits.length ? `<div class="stop-times">${timeBits.map((b) => `<span>${escapeHtml(b)}</span>`).join("")}</div>` : ""}
          ${stop.notes ? `<div class="stop-notes">${escapeHtml(stop.notes)}</div>` : ""}
        </div>
      `);

      if (idx < t.stops.length - 1) {
        const leg = legsByFrom[stop.id];
        const nextStop = t.stops[idx + 1];
        const modeOptions = TRAVEL_MODES.map(
          (m) => `<option value="${m.value}" ${leg?.travel_mode === m.value ? "selected" : ""}>${m.label}</option>`
        ).join("");
        const estTxt = leg?.estimated_minutes ? `~${fmtDuration(leg.estimated_minutes)}` : "";
        parts.push(`
          <div class="leg-connector">
            <div class="leg-mode-group">
              <span>${escapeHtml(stop.name)} → ${escapeHtml(nextStop.name)}</span>
              ${leg ? `<label class="sr-only" for="leg-mode-${leg.id}">Travel mode from ${escapeHtml(stop.name)} to ${escapeHtml(nextStop.name)}</label><select id="leg-mode-${leg.id}" class="leg-mode-select" data-leg-id="${leg.id}">${modeOptions}</select>` : ""}
              ${estTxt ? `<span class="leg-est">${estTxt}</span>` : ""}
            </div>
            <button class="btn btn-outline btn-xs" data-insert-at="${idx + 1}" aria-label="Insert Stop Here, between ${escapeHtml(stop.name)} and ${escapeHtml(nextStop.name)}">+ Insert Stop Here</button>
          </div>
        `);
      }
    });

    timeline.innerHTML = parts.join("");

    timeline.querySelectorAll("[data-insert-at]").forEach((btn) => {
      btn.addEventListener("click", () => openStopModal(null, Number(btn.dataset.insertAt)));
    });
    timeline.querySelectorAll("[data-edit-stop]").forEach((btn) => {
      const stop = t.stops.find((s) => s.id === Number(btn.dataset.editStop));
      btn.addEventListener("click", () => openStopModal(stop, null));
    });
    timeline.querySelectorAll("[data-del-stop]").forEach((btn) => {
      btn.addEventListener("click", () => deleteStop(Number(btn.dataset.delStop)));
    });
    timeline.querySelectorAll("[data-move-stop]").forEach((btn) => {
      btn.addEventListener("click", () => moveStop(Number(btn.dataset.moveStop), Number(btn.dataset.dir)));
    });
    timeline.querySelectorAll("[data-leg-id]").forEach((sel) => {
      sel.addEventListener("change", () => updateLegMode(Number(sel.dataset.legId), sel.value));
    });
    timeline.querySelectorAll("[data-sugg-stop]").forEach((btn) => {
      btn.addEventListener("click", () => loadStopGuide(Number(btn.dataset.suggStop)));
    });

    renderMaps();
  }

  function renderMaps() {
    const t = state.currentTrip;
    renderSvgRouteMap(t);

    const mapEl = document.getElementById("leaflet-map");
    if (typeof window.L === "undefined") {
      mapEl.classList.add("hidden");
      document.getElementById("map-mode-badge").textContent = "Route Diagram";
      return;
    }

    const coordStops = t.stops.filter((s) => s.latitude !== null && s.longitude !== null);
    if (!coordStops.length) {
      mapEl.classList.add("hidden");
      return;
    }
    mapEl.classList.remove("hidden");

    if (!state.leafletMap) {
      state.leafletMap = L.map("leaflet-map", { scrollWheelZoom: false });
      L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        attribution: "© OpenStreetMap",
      }).addTo(state.leafletMap);
      state.leafletLayer = L.layerGroup().addTo(state.leafletMap);
    }

    state.leafletLayer.clearLayers();
    const latlngs = coordStops.map((s) => [s.latitude, s.longitude]);
    if (latlngs.length > 1) {
      L.polyline(latlngs, { color: "#4f46e5", weight: 4, opacity: 0.85, dashArray: "6 6" }).addTo(state.leafletLayer);
    }
    coordStops.forEach((s, i) => {
      const color = s.stop_type === "origin" ? "#059669" : s.stop_type === "destination" ? "#e11d48" : "#4f46e5";
      L.circleMarker([s.latitude, s.longitude], {
        radius: 8,
        fillColor: color,
        color: "#fff",
        weight: 2,
        fillOpacity: 1,
      })
        .bindPopup(`<strong>${i + 1}. ${escapeHtml(s.name)}</strong><br/>${escapeHtml(s.stop_type)}`)
        .addTo(state.leafletLayer);
    });

    if (latlngs.length === 1) {
      state.leafletMap.setView(latlngs[0], 10);
    } else {
      state.leafletMap.fitBounds(latlngs, { padding: [26, 26] });
    }
    setTimeout(() => state.leafletMap?.invalidateSize(), 120);
  }

  function renderSvgRouteMap(trip) {
    const el = document.getElementById("svg-route-map");
    const stops = trip.stops;
    if (!stops.length) {
      el.innerHTML = "";
      return;
    }
    const width = 460;
    const padX = 36;
    const stepX = stops.length > 1 ? (width - padX * 2) / (stops.length - 1) : 0;
    const legsByFrom = {};
    trip.legs.forEach((l) => { legsByFrom[l.from_stop_id] = l; });
    const modeEmoji = { car: "🚗", bus: "🚌", train: "🚆", flight: "✈️", bike: "🏍️", walking: "🚶" };

    let lines = "";
    let nodes = "";
    stops.forEach((s, i) => {
      const x = stops.length === 1 ? width / 2 : padX + i * stepX;
      const y = 46;
      if (i < stops.length - 1) {
        const nx = padX + (i + 1) * stepX;
        const leg = legsByFrom[s.id];
        lines += `<line x1="${x}" y1="${y}" x2="${nx}" y2="${y}" stroke="#6366f1" stroke-width="3" stroke-dasharray="5 4" />`;
        const icon = modeEmoji[leg?.travel_mode || "car"] || "🚗";
        lines += `<text x="${(x + nx) / 2}" y="${y - 10}" text-anchor="middle" font-size="13">${icon}</text>`;
      }
      const fill = s.stop_type === "origin" ? "#059669" : s.stop_type === "destination" ? "#e11d48" : "#4f46e5";
      nodes += `<circle cx="${x}" cy="${y}" r="10" fill="${fill}" stroke="#fff" stroke-width="2.5" />`;
      nodes += `<text x="${x}" y="${y + 4}" text-anchor="middle" font-size="10" fill="#fff" font-weight="700">${i + 1}</text>`;
      nodes += `<text x="${x}" y="${y + 26}" text-anchor="middle" font-size="11" fill="#0f172a" font-weight="600">${escapeHtml(s.name.slice(0, 11))}</text>`;
    });

    const routeSummary = stops.map((stop, index) => {
      const leg = index < stops.length - 1
        ? trip.legs.find((item) => item.from_stop_id === stop.id && item.to_stop_id === stops[index + 1].id)
        : null;
      return leg
        ? `${stop.name} by ${leg.travel_mode} to ${stops[index + 1].name}`
        : stop.name;
    }).join(". ");
    el.innerHTML = `<svg role="img" aria-label="Route diagram. ${escapeHtml(routeSummary)}" viewBox="0 0 ${width} 86" width="100%" height="86" focusable="false">${lines}${nodes}</svg>`;
  }

  async function loadStopGuide(stopId) {
    const t = state.currentTrip;
    const idx = t.stops.findIndex((s) => s.id === stopId);
    const stop = t.stops[idx];
    if (!stop) return;
    const prev = idx > 0 ? t.stops[idx - 1] : null;
    const leg = prev ? t.legs.find((l) => l.from_stop_id === prev.id && l.to_stop_id === stop.id) : null;

    const card = document.getElementById("suggestions-card");
    const body = document.getElementById("sugg-body");
    document.getElementById("sugg-title").textContent = `${stop.name} Travel Guide`;
    document.getElementById("sugg-subtitle").textContent = "Loading suggestions…";
    body.innerHTML = `<p class="muted">Fetching places to visit &amp; local food…</p>`;
    card.classList.remove("hidden");

    try {
      const qs = new URLSearchParams({ stop_name: stop.name, travel_mode: leg?.travel_mode || "car" });
      if (prev) qs.set("prev_stop_name", prev.name);
      const data = await api(`/api/suggestions?${qs.toString()}`);
      document.getElementById("sugg-subtitle").textContent =
        data.estimated_travel_minutes_from_prev
          ? `Est. ${fmtDuration(data.estimated_travel_minutes_from_prev)} from ${prev.name} by ${leg?.travel_mode || "car"}`
          : `Curated places, food & tips (${data.source.replace("_", " ")})`;
      body.innerHTML = `
        <h4>Places to Visit</h4>
        <ul>${data.places_to_visit.map((p) => `<li>${escapeHtml(p)}</li>`).join("")}</ul>
        <h4>Local Food to Try</h4>
        <ul>${data.local_food.map((f) => `<li>${escapeHtml(f)}</li>`).join("")}</ul>
        ${data.travel_tip ? `<div class="sugg-tip"><strong>Tip:</strong> ${escapeHtml(data.travel_tip)}</div>` : ""}
      `;
    } catch (e) {
      body.innerHTML = `<p class="muted">${escapeHtml(e.message)}</p>`;
    }
  }

  async function moveStop(stopId, delta) {
    const ids = state.currentTrip.stops.map((s) => s.id);
    const idx = ids.indexOf(stopId);
    const target = idx + delta;
    if (idx < 0 || target < 0 || target >= ids.length) return;
    [ids[idx], ids[target]] = [ids[target], ids[idx]];
    try {
      const data = await api(`/api/trips/${state.currentTrip.id}/stops/reorder`, {
        method: "POST",
        body: JSON.stringify({ stop_ids: ids, expected_version: state.currentTrip.version }),
      });
      state.currentTrip = data.trip;
      renderTripAll();
      toast("Route reordered", "success");
    } catch (e) {
      toast(e.message, "error");
    }
  }

  async function deleteStop(stopId) {
    try {
      const data = await api(`/api/trips/${state.currentTrip.id}/stops/${stopId}`, { method: "DELETE" });
      state.currentTrip = data.trip;
      renderTripAll();
      toast("Stop removed", "success");
    } catch (e) {
      toast(e.message, "error");
    }
  }

  async function updateLegMode(legId, mode) {
    try {
      const data = await api(`/api/trips/${state.currentTrip.id}/legs/${legId}`, {
        method: "PATCH",
        body: JSON.stringify({ travel_mode: mode, expected_version: state.currentTrip.version }),
      });
      state.currentTrip = data.trip;
      renderTripAll();
      toast(`Travel mode updated to ${mode}`, "success");
    } catch (e) {
      toast(e.message, "error");
    }
  }

  /* ================= EXPENSES TAB ================= */
  function renderExpensesTab() {
    const t = state.currentTrip;
    const list = document.getElementById("expenses-list");
    const q = state.expSearch.trim().toLowerCase();
    const filtered = t.expenses.filter((e) => {
      if (state.expCat !== "all" && e.category !== state.expCat) return false;
      if (q && !e.title.toLowerCase().includes(q) && !e.paid_by_name.toLowerCase().includes(q)) return false;
      return true;
    });

    if (!filtered.length) {
      list.innerHTML = `<div class="empty-state">No matching expenses yet. Click <strong>+ Add Expense</strong> to log shared costs!</div>`;
      return;
    }

    list.innerHTML = filtered
      .map((e) => {
        const hasOverride = e.shares.some((s) => s.is_admin_override);
        const origBadge =
          e.original_currency && e.original_currency !== t.base_currency
            ? `<span class="badge-soft">${escapeHtml(e.original_currency)} (${e.exchange_rate}x)</span>`
            : "";
        return `
        <div class="expense-row">
          <div class="expense-left">
            <div class="expense-title-line">
              <strong>${escapeHtml(e.title)}</strong>
              <span class="cat-tag">${escapeHtml(e.category)}</span>
              ${e.is_fixed_cost ? '<span class="fixed-tag">Fixed / Advance</span>' : ""}
              ${hasOverride ? '<span class="override-tag">Admin Override</span>' : ""}
              ${origBadge}
            </div>
            <div class="expense-meta">
              Paid by <strong>${escapeHtml(e.paid_by_name)}</strong> • ${escapeHtml(e.expense_date)}
              ${e.stop_name ? ` • @ ${escapeHtml(e.stop_name)}` : ""}
              • Split: <strong>${escapeHtml(e.split_type)}</strong>
            </div>
            ${e.notes ? `<div class="muted">${escapeHtml(e.notes)}</div>` : ""}
            <div class="expense-shares-chips">
              ${e.shares
                .map(
                  (s) =>
                    `<span class="share-chip">${escapeHtml(s.member_name)}: ${fmtMoney(s.amount, t.base_currency)}${s.is_admin_override ? " ★" : ""}</span>`
                )
                .join("")}
            </div>
          </div>
          <div class="expense-right">
            <div class="expense-amount">${escapeHtml(e.formatted_amount)}</div>
            <div style="display:flex;gap:6px">
              <button class="btn btn-ghost btn-xs" data-edit-exp="${e.id}" aria-label="Edit expense ${escapeHtml(e.title)}" ${t.status === "closed" ? "disabled" : ""}>Edit</button>
              <button class="btn btn-danger btn-xs" data-del-exp="${e.id}" aria-label="Delete expense ${escapeHtml(e.title)}" ${t.status === "closed" ? "disabled" : ""}>Delete</button>
            </div>
          </div>
        </div>
      `;
      })
      .join("");

    list.querySelectorAll("[data-edit-exp]").forEach((btn) => {
      const exp = t.expenses.find((x) => x.id === Number(btn.dataset.editExp));
      btn.addEventListener("click", () => openExpenseModal(exp));
    });
    list.querySelectorAll("[data-del-exp]").forEach((btn) => {
      btn.addEventListener("click", () => deleteExpense(Number(btn.dataset.delExp)));
    });
  }

  async function deleteExpense(expenseId) {
    try {
      const data = await api(`/api/trips/${state.currentTrip.id}/expenses/${expenseId}`, {
        method: "DELETE",
      });
      state.currentTrip = data.trip;
      renderTripAll();
      toast("Expense deleted", "success");
    } catch (e) {
      toast(e.message, "error");
    }
  }

  /* ================= BALANCES TAB ================= */
  function renderBalancesTab() {
    const t = state.currentTrip;
    const fin = t.financials;
    const grid = document.getElementById("balances-cards");

    grid.innerHTML = fin.member_balances
      .map((b) => {
        const label =
          b.status === "owed"
            ? `Owed ${fmtMoney(b.net, t.base_currency)}`
            : b.status === "owes"
            ? `Owes ${fmtMoney(Math.abs(b.net), t.base_currency)}`
            : "Settled";
        return `
        <div class="balance-card">
          <div class="balance-top">
            <div class="avatar" style="background:${b.avatar_color}">${escapeHtml(b.name[0]?.toUpperCase() || "?")}</div>
            <div>
              <strong>${escapeHtml(b.name)}</strong>
              <div class="muted">${b.role === "admin" ? "Trip Admin" : "Member"} ${b.is_active ? "" : "• Left"}</div>
            </div>
          </div>
          <div class="net-figure ${b.status}">${escapeHtml(label)}</div>
          <div class="bal-sub">
            <span>Paid: ${fmtMoney(b.paid, t.base_currency)}</span>
            <span>Share: ${fmtMoney(b.consumed, t.base_currency)}</span>
          </div>
        </div>
      `;
      })
      .join("");

    renderSettlementRows(document.getElementById("live-settlement-preview"), fin.settlements, t, false);
  }

  /* ================= SETTLEMENT & ANALYTICS TAB ================= */
  function renderSettlementTab() {
    const t = state.currentTrip;
    const fin = t.financials;

    const closedBanner = document.getElementById("closed-banner");
    if (t.status === "closed") {
      closedBanner.classList.remove("hidden");
      closedBanner.textContent = `Trip closed on ${fmtDateTimeShort(t.closed_at)}. Final cost analysis and minimised settlement plan locked below.`;
    } else {
      closedBanner.classList.add("hidden");
    }

    document.getElementById("analytics-kpis").innerHTML = `
      <div class="kpi-card"><span class="kpi-label">Total Trip Cost</span><strong>${fmtMoney(fin.total_spend, t.base_currency)}</strong></div>
      <div class="kpi-card"><span class="kpi-label">Avg Per Person</span><strong>${fmtMoney(fin.avg_per_person, t.base_currency)}</strong></div>
      <div class="kpi-card"><span class="kpi-label">Advance / Fixed Costs</span><strong>${fmtMoney(fin.fixed_cost, t.base_currency)}</strong></div>
      <div class="kpi-card"><span class="kpi-label">Min. Settlement Transfers</span><strong>${fin.settlements.length}</strong></div>
    `;

    renderCategoryChart(fin, t.base_currency);
    renderDailyChart(fin, t.base_currency);
    renderPaidConsumedChart(fin, t.base_currency);
    const finalList = document.getElementById("final-settlement-list");
    renderSettlementRows(finalList, fin.settlements, t, t.status === "closed");
    document.getElementById("settlement-description").textContent = t.status === "closed"
      ? "Record payments here as they are made."
      : "Preview the transfers here. Close the trip before recording payments.";
  }

  function renderCategoryChart(fin, currency) {
    const el = document.getElementById("chart-category");
    const nonZero = fin.category_breakdown.filter((c) => c.amount_minor > 0);
    if (!nonZero.length) {
      el.innerHTML = `<div class="empty-state">Add expenses to view category breakdown.</div>`;
      return;
    }
    const r = 56;
    const circ = 2 * Math.PI * r;
    let offset = 0;
    const arcs = nonZero
      .map((c) => {
        const dash = (c.amount_minor / fin.total_spend_minor) * circ;
        const seg = `<circle cx="75" cy="75" r="${r}" fill="none" stroke="${CATEGORY_COLORS[c.category] || "#64748b"}" stroke-width="22" stroke-dasharray="${dash} ${circ - dash}" stroke-dashoffset="${-offset}" transform="rotate(-90 75 75)" />`;
        offset += dash;
        return seg;
      })
      .join("");

    const legend = nonZero
      .map(
        (c) => `
        <div style="display:flex;justify-content:space-between;align-items:center;font-size:0.84rem;gap:8px;margin-bottom:6px">
          <span style="display:flex;align-items:center;gap:6px;text-transform:capitalize">
            <span style="width:10px;height:10px;border-radius:3px;background:${CATEGORY_COLORS[c.category] || "#64748b"}"></span>
            ${escapeHtml(c.category)}
          </span>
          <strong>${fmtMoney(c.amount, currency)} (${c.percentage}%)</strong>
        </div>`
      )
      .join("");

    el.innerHTML = `
      <div style="display:flex;align-items:center;gap:18px;flex-wrap:wrap">
        <svg aria-hidden="true" focusable="false" width="150" height="150" viewBox="0 0 150 150">
          ${arcs}
          <text x="75" y="72" text-anchor="middle" font-size="11" fill="#64748b">Total</text>
          <text x="75" y="88" text-anchor="middle" font-size="13" font-weight="800" fill="#0f172a">${fmtMoney(fin.total_spend, currency)}</text>
        </svg>
        <div style="flex:1;min-width:170px">${legend}</div>
      </div>
    `;
  }

  function renderDailyChart(fin, currency) {
    const el = document.getElementById("chart-daily");
    const days = fin.day_wise_trend;
    if (!days.length) {
      el.innerHTML = `<div class="empty-state">No daily spending data yet.</div>`;
      return;
    }
    const maxAmt = Math.max(...days.map((d) => d.amount_minor), 1);
    const barW = Math.min(48, Math.floor(320 / days.length));
    const width = Math.max(340, days.length * (barW + 22) + 30);

    const bars = days
      .map((d, i) => {
        const h = Math.max(8, Math.round((d.amount_minor / maxAmt) * 125));
        const x = 22 + i * (barW + 22);
        const y = 148 - h;
        return `
          <rect x="${x}" y="${y}" width="${barW}" height="${h}" rx="6" fill="#4f46e5" />
          <text x="${x + barW / 2}" y="${y - 6}" text-anchor="middle" font-size="10" font-weight="700" fill="#0f172a">${fmtMoney(d.amount, currency)}</text>
          <text x="${x + barW / 2}" y="168" text-anchor="middle" font-size="10" fill="#64748b">${escapeHtml(d.date.slice(5))}</text>
        `;
      })
      .join("");

    const trendSummary = days.map((day) => `${day.date}: ${fmtMoney(day.amount, currency)}`).join("; ");
    const dataList = days.map((day) => `<li>${escapeHtml(day.date)}: ${escapeHtml(fmtMoney(day.amount, currency))}</li>`).join("");
    el.innerHTML = `<svg role="img" aria-label="Daily spending by date. ${escapeHtml(trendSummary)}" viewBox="0 0 ${width} 182" width="100%" height="182" focusable="false">${bars}</svg><ul class="sr-only" aria-label="Daily spending values">${dataList}</ul>`;
  }

  function renderPaidConsumedChart(fin, currency) {
    const el = document.getElementById("chart-paid-consumed");
    const rows = fin.member_balances;
    if (!rows.length) {
      el.innerHTML = `<div class="empty-state">No member data yet.</div>`;
      return;
    }
    const maxVal = Math.max(...rows.map((r) => Math.max(r.paid_minor, r.consumed_minor)), 1);
    el.innerHTML = `
      <div style="display:flex;gap:14px;font-size:0.8rem;margin-bottom:10px">
        <span style="display:inline-flex;align-items:center;gap:5px"><span style="width:10px;height:10px;border-radius:3px;background:#059669"></span> Paid Upfront</span>
        <span style="display:inline-flex;align-items:center;gap:5px"><span style="width:10px;height:10px;border-radius:3px;background:#4f46e5"></span> Actual Consumed Share</span>
      </div>
      ${rows
        .map((r) => {
          const paidPct = Math.round((r.paid_minor / maxVal) * 100);
          const consPct = Math.round((r.consumed_minor / maxVal) * 100);
          return `
          <div style="margin-bottom:12px">
            <div style="display:flex;justify-content:space-between;font-size:0.84rem;margin-bottom:4px">
              <strong>${escapeHtml(r.name)}</strong>
              <span class="muted">Paid ${fmtMoney(r.paid, currency)} • Consumed ${fmtMoney(r.consumed, currency)}</span>
            </div>
            <div style="display:grid;gap:4px">
              <div style="height:10px;background:#f1f5f9;border-radius:999px;overflow:hidden">
                <div style="height:100%;width:${paidPct}%;background:#059669;border-radius:999px"></div>
              </div>
              <div style="height:10px;background:#f1f5f9;border-radius:999px;overflow:hidden">
                <div style="height:100%;width:${consPct}%;background:#4f46e5;border-radius:999px"></div>
              </div>
            </div>
          </div>`;
        })
        .join("")}
    `;
  }

  function renderSettlementRows(container, settlements, trip, allowMark) {
    if (!settlements.length) {
      container.innerHTML = `<div class="empty-state">Everyone is completely settled up — 0 transfers needed!</div>`;
      return;
    }
    container.innerHTML = settlements
      .map(
        (s) => `
      <div class="settlement-row ${s.is_paid ? "paid" : ""}">
        <div class="settlement-flow">
          <strong>${escapeHtml(s.from_name)}</strong>
          <span class="arrow-pill">→ pays →</span>
          <strong>${escapeHtml(s.to_name)}</strong>
        </div>
        <div style="display:flex;align-items:center;gap:10px">
          <span class="settlement-amt">${escapeHtml(s.formatted)}</span>
          ${
            allowMark && (isCurrentAdmin() || [s.from_member_id, s.to_member_id].includes(state.activeMemberId))
              ? `<button class="btn ${s.is_paid ? "btn-emerald" : "btn-outline"} btn-xs" aria-pressed="${s.is_paid}" aria-label="${s.is_paid ? "Mark as unpaid" : "Mark as paid"}: ${escapeHtml(s.from_name)} pays ${escapeHtml(s.to_name)} ${escapeHtml(s.formatted)}" data-mark-settlement='${JSON.stringify({
                  from_member_id: s.from_member_id,
                  to_member_id: s.to_member_id,
                  amount_minor: s.amount_minor,
                  is_paid: !s.is_paid,
                })}'>${s.is_paid ? "✓ Paid" : "Mark Paid"}</button>`
              : ""
          }
        </div>
      </div>
    `
      )
      .join("");

    if (allowMark) {
      container.querySelectorAll("[data-mark-settlement]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const payload = JSON.parse(btn.dataset.markSettlement);
          try {
            const data = await api(`/api/trips/${trip.id}/settlements/mark`, {
              method: "POST",
              body: JSON.stringify(payload),
            });
            state.currentTrip = data.trip;
            renderTripAll();
          } catch (e) {
            toast(e.message, "error");
          }
        });
      });
    }
  }

  /* ================= MEMBERS & ACTIVITY TAB ================= */
  function renderMembersTab() {
    const t = state.currentTrip;
    const list = document.getElementById("members-list");
    const admin = isCurrentAdmin();
    const active = getActiveMember();

    list.innerHTML = t.members
      .map((m) => {
        const canSelfLeave = active && active.id === m.id && m.is_active;
        return `
        <div class="member-row ${m.is_active ? "" : "inactive"}">
          <div style="display:flex;align-items:center;gap:10px">
            <div class="avatar" style="background:${m.avatar_color}">${escapeHtml(m.name[0]?.toUpperCase() || "?")}</div>
            <div>
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                <strong>${escapeHtml(m.name)}</strong>
                <span class="role-badge ${m.role === "admin" ? "admin" : ""}">${m.role}</span>
                ${m.is_active ? '<span class="status-pill active">Active</span>' : '<span class="status-pill closed">Left</span>'}
              </div>
              <div class="muted">
                Joined: ${fmtDateTimeShort(m.joined_at)}
                ${m.left_at ? ` • Left: ${fmtDateTimeShort(m.left_at)}` : ""}
              </div>
            </div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            ${
              admin
                ? `<button class="btn btn-ghost btn-xs" data-toggle-role="${m.id}" aria-label="${m.role === "admin" ? `Make ${escapeHtml(m.name)} a member` : `Make ${escapeHtml(m.name)} an admin`}">${m.role === "admin" ? "Make Member" : "Make Admin"}</button>
                   <button class="btn btn-outline btn-xs" data-edit-member="${m.id}" aria-label="Edit ${escapeHtml(m.name)}'s trip membership">Join / Leave</button>`
                : canSelfLeave
                ? `<button class="btn btn-danger btn-xs" data-self-leave="${m.id}" aria-label="Mark ${escapeHtml(m.name)} as left">Mark Myself Left</button>`
                : ""
            }
          </div>
        </div>`;
      })
      .join("");

    list.querySelectorAll("[data-toggle-role]").forEach((btn) => {
      const m = t.members.find((x) => x.id === Number(btn.dataset.toggleRole));
      btn.addEventListener("click", async () => {
        try {
          const data = await api(`/api/trips/${t.id}/members/${m.id}`, {
            method: "PATCH",
            body: JSON.stringify({
              role: m.role === "admin" ? "member" : "admin",
              expected_version: t.version,
            }),
          });
          state.currentTrip = data.trip;
          renderTripAll();
          toast("Member role updated", "success");
        } catch (e) {
          toast(e.message, "error");
        }
      });
    });

    list.querySelectorAll("[data-edit-member]").forEach((btn) => {
      const m = t.members.find((x) => x.id === Number(btn.dataset.editMember));
      btn.addEventListener("click", () => openMemberEditModal(m));
    });

    list.querySelectorAll("[data-self-leave]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const data = await api(`/api/trips/${t.id}/members/${Number(btn.dataset.selfLeave)}`, {
            method: "PATCH",
            body: JSON.stringify({ is_active: false, expected_version: t.version }),
          });
          state.currentTrip = data.trip;
          renderTripAll();
          toast("Marked as left from now", "success");
        } catch (e) {
          toast(e.message, "error");
        }
      });
    });

    const feed = document.getElementById("activity-feed");
    feed.innerHTML = t.activities.length
      ? t.activities
          .map(
            (a) => `
          <div class="activity-item">
            <div>${escapeHtml(a.summary)}</div>
            <div class="activity-time">${fmtDateTimeShort(a.created_at)}</div>
          </div>`
          )
          .join("")
      : `<div class="muted">No activity recorded yet.</div>`;
  }

  /* ================= MODALS ================= */
  function openCreateTripModal() {
    const today = new Date().toISOString().slice(0, 10);
    const end = new Date(Date.now() + 3 * 86400000).toISOString().slice(0, 10);
    openModal(
      "Create a New Group Trip",
      `
      <form id="form-create-trip" class="form-grid">
        <div class="field"><label>Trip Name</label><input name="name" required placeholder="e.g. Goa New Year Trip" /></div>
        <div class="form-row-2">
          <div class="field"><label>Origin</label><input name="origin" required placeholder="e.g. Mumbai" /></div>
          <div class="field"><label>Destination</label><input name="destination" required placeholder="e.g. Goa" /></div>
        </div>
        <div class="field"><label>Intermediate Stops (comma-separated, optional)</label><input name="stops" placeholder="e.g. Pune, Kolhapur" /></div>
        <div class="form-row-2">
          <div class="field"><label>Start Date</label><input type="date" name="start_date" value="${today}" required /></div>
          <div class="field"><label>End Date</label><input type="date" name="end_date" value="${end}" required /></div>
        </div>
        <div class="form-row-2">
          <div class="field">
            <label>Base Currency</label>
            <select name="base_currency">
              ${Object.keys(CURRENCY_SYMBOLS).map((c) => `<option value="${c}">${c} (${CURRENCY_SYMBOLS[c].trim()})</option>`).join("")}
            </select>
          </div>
          <div class="field"><label>Your Name (Trip Admin)</label><input name="creator_name" required placeholder="e.g. Aman" /></div>
        </div>
        <button type="submit" class="btn btn-primary btn-lg">Create Trip &amp; Get Invite Code</button>
      </form>
    `
    );
    document.getElementById("form-create-trip").addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      const stops = String(fd.get("stops") || "")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      try {
        const res = await api("/api/trips", {
          method: "POST",
          body: JSON.stringify({
            name: fd.get("name"),
            origin: fd.get("origin"),
            destination: fd.get("destination"),
            start_date: fd.get("start_date"),
            end_date: fd.get("end_date"),
            base_currency: fd.get("base_currency"),
            creator_name: fd.get("creator_name"),
            initial_stops: stops,
          }),
        });
        closeModal();
        await openTrip(res.trip.id);
        toast("Trip created! Share the join code with your group.", "success");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  function openJoinTripModal(prefillCode = "") {
    openModal(
      "Join an Ongoing Trip",
      `
      <form id="form-join-trip" class="form-grid">
        <div class="field">
          <label>Trip Join Code</label>
          <input name="join_code" required value="${escapeHtml(prefillCode)}" placeholder="e.g. RAJ2026" style="text-transform:uppercase" />
        </div>
        <div id="join-preview-box" class="muted"></div>
        <div class="field"><label>Your Name</label><input name="name" required placeholder="e.g. Neha" /></div>
        <div class="field">
          <label>Effective Join Date &amp; Time (optional — defaults to right now)</label>
          <input type="datetime-local" name="joined_at" />
          <span class="muted" style="font-size:0.75rem">Leave blank to record current timestamp. Set a date to simulate joining on a specific trip day.</span>
        </div>
        <button type="submit" class="btn btn-primary btn-lg">Join Trip</button>
      </form>
    `
    );
    const codeInput = document.querySelector("#form-join-trip [name='join_code']");
    const previewBox = document.getElementById("join-preview-box");
    async function checkCode() {
      const code = codeInput.value.trim().toUpperCase();
      if (code.length < 4) { previewBox.textContent = ""; return; }
      try {
        const p = await api(`/api/trips/join/${encodeURIComponent(code)}`);
        previewBox.innerHTML = `<div class="badge-soft">${escapeHtml(p.name)} (${escapeHtml(p.origin)} → ${escapeHtml(p.destination)}, ${p.member_count} members)</div>`;
      } catch {
        previewBox.textContent = "";
      }
    }
    codeInput.addEventListener("blur", checkCode);
    if (prefillCode) checkCode();

    document.getElementById("form-join-trip").addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      const code = String(fd.get("join_code") || "").trim().toUpperCase();
      const joinedAt = String(fd.get("joined_at") || "").trim();
      try {
        const res = await api(`/api/trips/join/${encodeURIComponent(code)}`, {
          method: "POST",
          body: JSON.stringify({
            name: fd.get("name"),
            joined_at: joinedAt || null,
          }),
        });
        closeModal();
        await openTrip(res.trip.id);
        toast(res.rejoined ? `Welcome back, ${res.member.name}!` : `Joined as ${res.member.name}!`, "success");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  function openStopModal(existingStop = null, insertAt = null) {
    const t = state.currentTrip;
    const isEdit = Boolean(existingStop);
    openModal(
      isEdit ? `Edit Stop: ${existingStop.name}` : insertAt !== null ? `Insert Stop at #${insertAt + 1}` : "Add New Stop",
      `
      <form id="form-stop" class="form-grid">
        <div class="field"><label>Stop / City Name</label><input name="name" required value="${escapeHtml(existingStop?.name || "")}" placeholder="e.g. Ajmer" /></div>
        ${
          !isEdit
            ? `<div class="field"><label>Travel Mode arriving at this stop</label>
               <select name="travel_mode">${TRAVEL_MODES.map((m) => `<option value="${m.value}">${m.label}</option>`).join("")}</select></div>`
            : ""
        }
        <div class="form-row-2">
          <div class="field"><label>Planned Arrival</label><input type="datetime-local" name="arrival_at" value="${escapeHtml((existingStop?.arrival_at || "").slice(0, 16))}" /></div>
          <div class="field"><label>Planned Departure</label><input type="datetime-local" name="departure_at" value="${escapeHtml((existingStop?.departure_at || "").slice(0, 16))}" /></div>
        </div>
        <div class="field"><label>Duration of Stay (minutes, auto-calculated if left blank)</label><input type="number" min="0" name="duration_minutes" value="${existingStop?.duration_minutes ?? ""}" placeholder="e.g. 240" /></div>
        <div class="field"><label>Notes</label><textarea name="notes" rows="2" placeholder="Stay name, sightseeing plan, pickup point...">${escapeHtml(existingStop?.notes || "")}</textarea></div>
        <button type="submit" class="btn btn-primary btn-lg">${isEdit ? "Save Changes" : "Add Stop to Route"}</button>
      </form>
    `
    );
    document.getElementById("form-stop").addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      const durVal = String(fd.get("duration_minutes") || "").trim();
      const body = {
        name: fd.get("name"),
        arrival_at: fd.get("arrival_at") || null,
        departure_at: fd.get("departure_at") || null,
        duration_minutes: durVal ? Number(durVal) : null,
        notes: fd.get("notes") || "",
        expected_version: t.version,
      };
      try {
        let data;
        if (isEdit) {
          data = await api(`/api/trips/${t.id}/stops/${existingStop.id}`, {
            method: "PATCH",
            body: JSON.stringify(body),
          });
        } else {
          body.insert_at = insertAt;
          body.travel_mode_from_prev = fd.get("travel_mode") || "car";
          data = await api(`/api/trips/${t.id}/stops`, {
            method: "POST",
            body: JSON.stringify(body),
          });
        }
        state.currentTrip = data.trip;
        closeModal();
        renderTripAll();
        toast(isEdit ? "Stop updated" : "Stop added to route", "success");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  function checkEligibilityClient(member, expenseDateStr) {
    if (!expenseDateStr) return { ok: true, reason: "" };
    const expDate = expenseDateStr.slice(0, 10);
    const joinDate = member.joined_at.slice(0, 10);
    if (expDate < joinDate) {
      return { ok: false, reason: `Joined ${joinDate}` };
    }
    if (member.left_at) {
      const leaveDate = member.left_at.slice(0, 10);
      const isMidnightLeave = member.left_at.slice(11, 19) === "00:00:00";
      if (expDate > leaveDate || (expDate === leaveDate && isMidnightLeave)) {
        return { ok: false, reason: `Left ${leaveDate}` };
      }
      if (expDate === leaveDate && !member.is_active && expenseDateStr.length > 10) {
        if (expenseDateStr.slice(0, 16) > member.left_at.slice(0, 16)) {
          return { ok: false, reason: `Left ${member.left_at.slice(0, 16).replace("T", " ")}` };
        }
      }
    }
    return { ok: true, reason: "" };
  }

  function openExpenseModal(existingExp = null) {
    const t = state.currentTrip;
    const isEdit = Boolean(existingExp);
    const admin = isCurrentAdmin();
    const activeMem = getActiveMember();
    const defaultDate = existingExp
      ? existingExp.expense_date
      : t.end_date >= new Date().toISOString().slice(0, 10) && t.start_date <= new Date().toISOString().slice(0, 10)
      ? new Date().toISOString().slice(0, 10)
      : t.start_date;

    const existingSharesMap = {};
    if (existingExp) {
      existingExp.shares.forEach((s) => { existingSharesMap[s.member_id] = s; });
    }
    const initialHasOverride = existingExp ? existingExp.shares.some((s) => s.is_admin_override) : false;

    openModal(
      isEdit ? `Edit Expense: ${existingExp.title}` : "Add Shared Expense",
      `
      <form id="form-expense" class="form-grid">
        <div class="field"><label>Title</label><input name="title" required value="${escapeHtml(existingExp?.title || "")}" placeholder="e.g. Jaipur Dinner or Scooter Rental" /></div>
        <div class="form-row-2">
          <div class="field"><label>Amount (${escapeHtml(t.base_currency)})</label><input type="number" step="0.01" min="0.01" name="amount" required value="${existingExp ? existingExp.amount : ""}" placeholder="1200" /></div>
          <div class="field">
            <label>Category</label>
            <select name="category">
              ${["stay", "food", "transport", "activities", "shopping", "other"]
                .map((c) => `<option value="${c}" ${existingExp?.category === c ? "selected" : ""}>${c[0].toUpperCase() + c.slice(1)}</option>`)
                .join("")}
            </select>
          </div>
        </div>
        <div class="form-row-2">
          <div class="field"><label>Expense Date</label><input type="date" name="expense_date" required value="${escapeHtml(defaultDate)}" /></div>
          <div class="field">
            <label>Paid By</label>
            <select name="paid_by_id">
              ${t.members
                .map((m) => `<option value="${m.id}" ${(existingExp?.paid_by_id || activeMem?.id) === m.id ? "selected" : ""}>${escapeHtml(m.name)}</option>`)
                .join("")}
            </select>
          </div>
        </div>
        <div class="form-row-2">
          <div class="field">
            <label>Stop (optional)</label>
            <select name="stop_id">
              <option value="">— General / Whole Trip —</option>
              ${t.stops.map((s) => `<option value="${s.id}" ${existingExp?.stop_id === s.id ? "selected" : ""}>${escapeHtml(s.name)}</option>`).join("")}
            </select>
          </div>
          <div class="field">
            <label>Split Type</label>
            <select name="split_type" id="exp-split-type">
              <option value="equal" ${existingExp?.split_type === "equal" ? "selected" : ""}>Equal Split</option>
              <option value="exact" ${existingExp?.split_type === "exact" ? "selected" : ""}>Exact Amounts</option>
              <option value="percentage" ${existingExp?.split_type === "percentage" ? "selected" : ""}>Percentages (%)</option>
              <option value="shares" ${existingExp?.split_type === "shares" ? "selected" : ""}>Shares / Weights</option>
            </select>
          </div>
        </div>
        <label class="check-row">
          <input type="checkbox" name="is_fixed_cost" ${existingExp?.is_fixed_cost ? "checked" : ""} />
          <span><strong>Fixed / Advance Cost</strong> (hotel, cab, tickets known upfront)</span>
        </label>

        <div>
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;flex-wrap:wrap;gap:6px">
            <label style="font-size:0.82rem;font-weight:700">Split Among (Late joiners/leavers auto-filtered)</label>
            ${
              admin
                ? `<label style="display:inline-flex;align-items:center;gap:5px;font-size:0.78rem;color:var(--rose);font-weight:600;cursor:pointer">
                     <input type="checkbox" id="exp-admin-override" ${initialHasOverride ? "checked" : ""} style="width:auto" />
                     Admin Override (include out-of-window)
                   </label>`
                : ""
            }
          </div>
          <fieldset id="exp-participants-box" class="form-grid participant-fieldset">
          <legend class="sr-only">People included in this expense</legend>
        </fieldset>
          <div id="exp-split-preview" class="muted" style="margin-top:8px"></div>
        </div>

        <div class="field"><label>Notes (optional)</label><input name="notes" value="${escapeHtml(existingExp?.notes || "")}" placeholder="Optional receipt note..." /></div>
        <button type="submit" class="btn btn-primary btn-lg">${isEdit ? "Save Expense" : "Add Expense"}</button>
      </form>
    `
    );

    const form = document.getElementById("form-expense");
    const dateInput = form.querySelector("[name='expense_date']");
    const amtInput = form.querySelector("[name='amount']");
    const splitSel = document.getElementById("exp-split-type");
    const overrideChk = document.getElementById("exp-admin-override");
    const partBox = document.getElementById("exp-participants-box");
    const previewEl = document.getElementById("exp-split-preview");

    function renderParticipants(preserveChecked = false) {
      const prevChecked = {};
      const prevInputs = {};
      if (preserveChecked) {
        partBox.querySelectorAll("[data-mid]").forEach((row) => {
          const mid = row.dataset.mid;
          prevChecked[mid] = row.querySelector(".p-chk").checked;
          const inp = row.querySelector(".p-val");
          if (inp) prevInputs[mid] = inp.value;
        });
      }

      const expDate = dateInput.value;
      const allowOverride = Boolean(overrideChk?.checked);
      const splitType = splitSel.value;

      partBox.innerHTML = `<legend class="sr-only">People included in this expense</legend>` + t.members
        .map((m) => {
          const elig = checkEligibilityClient(m, expDate);
          const lockedOut = !elig.ok && !allowOverride;
          let checked;
          if (preserveChecked && m.id in prevChecked) {
            checked = lockedOut ? false : prevChecked[m.id];
          } else if (existingExp) {
            checked = Boolean(existingSharesMap[m.id]) && !lockedOut;
          } else {
            checked = elig.ok;
          }

          const defaultVal =
            prevInputs[m.id] ??
            (existingSharesMap[m.id]
              ? splitType === "exact"
                ? existingSharesMap[m.id].amount
                : existingSharesMap[m.id].share_value ?? ""
              : "");

          return `
          <div class="check-row ${lockedOut ? "disabled" : ""}" data-mid="${m.id}" style="justify-content:space-between">
            <label style="display:flex;align-items:center;gap:8px;cursor:${lockedOut ? "not-allowed" : "pointer"};margin:0">
              <input type="checkbox" class="p-chk" ${checked ? "checked" : ""} ${lockedOut ? "disabled" : ""} />
              <span><strong>${escapeHtml(m.name)}</strong></span>
              ${!elig.ok ? `<span class="override-tag">${escapeHtml(elig.reason)}</span>` : ""}
            </label>
            ${
              splitType !== "equal"
                ? `<input type="number" step="0.01" min="0" class="p-val input-sm" aria-label="${splitType === "exact" ? "Amount" : splitType === "percentage" ? "Percentage" : "Weight"} for ${escapeHtml(m.name)}" placeholder="${splitType === "exact" ? "Amount" : splitType === "percentage" ? "%" : "Weight"}" value="${escapeHtml(defaultVal)}" ${lockedOut ? "disabled" : ""} />`
                : ""
            }
          </div>`;
        })
        .join("");

      partBox.querySelectorAll(".p-chk, .p-val").forEach((el) => {
        el.addEventListener("input", updateSplitPreview);
        el.addEventListener("change", updateSplitPreview);
      });
      updateSplitPreview();
    }

    function updateSplitPreview() {
      const amt = parseFloat(amtInput.value || "0");
      const splitType = splitSel.value;
      const selected = [];
      partBox.querySelectorAll("[data-mid]").forEach((row) => {
        if (row.querySelector(".p-chk").checked) {
          const mid = Number(row.dataset.mid);
          const m = t.members.find((x) => x.id === mid);
          const val = parseFloat(row.querySelector(".p-val")?.value || "0");
          selected.push({ id: mid, name: m.name, val });
        }
      });

      if (!selected.length || !(amt > 0)) {
        previewEl.textContent = "Enter amount and select at least 1 participant.";
        return;
      }
      if (splitType === "equal") {
        const factor = t.base_currency === "JPY" ? 1 : 100;
        const totalMinor = Math.round(amt * factor);
        const base = Math.floor(totalMinor / selected.length);
        const rem = totalMinor % selected.length;
        const summary = selected
          .map((s, idx) => `${s.name}: ${fmtMoney((base + (idx < rem ? 1 : 0)) / factor, t.base_currency)}`)
          .join(" • ");
        previewEl.textContent = `Exact split: ${summary}`;
      } else if (splitType === "exact") {
        const sum = selected.reduce((a, b) => a + (isNaN(b.val) ? 0 : b.val), 0);
        const diff = amt - sum;
        previewEl.textContent =
          Math.abs(diff) < 0.005
            ? `Exact sum matches ${fmtMoney(amt, t.base_currency)} ✓`
            : `Remaining to assign: ${fmtMoney(diff, t.base_currency)}`;
      } else if (splitType === "percentage") {
        const sum = selected.reduce((a, b) => a + (isNaN(b.val) ? 0 : b.val), 0);
        previewEl.textContent = `Total percentage: ${sum.toFixed(1)}% (must equal 100%)`;
      } else {
        previewEl.textContent = `Splitting proportionally across ${selected.length} weighted participants.`;
      }
    }

    dateInput.addEventListener("change", () => renderParticipants(false));
    if (overrideChk) overrideChk.addEventListener("change", () => renderParticipants(true));
    splitSel.addEventListener("change", () => renderParticipants(true));
    amtInput.addEventListener("input", updateSplitPreview);

    renderParticipants(false);

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData(form);
      const splitType = splitSel.value;
      const participants = [];
      partBox.querySelectorAll("[data-mid]").forEach((row) => {
        if (row.querySelector(".p-chk").checked) {
          const item = { member_id: Number(row.dataset.mid) };
          const rawVal = row.querySelector(".p-val")?.value;
          if (splitType === "exact") item.amount = parseFloat(rawVal || "0");
          if (splitType === "percentage" || splitType === "shares") item.share_value = parseFloat(rawVal || "1");
          participants.push(item);
        }
      });

      const stopVal = String(fd.get("stop_id") || "");
      const payload = {
        title: fd.get("title"),
        amount: parseFloat(fd.get("amount")),
        category: fd.get("category"),
        expense_date: fd.get("expense_date"),
        paid_by_id: Number(fd.get("paid_by_id")),
        split_type: splitType,
        participants,
        is_fixed_cost: Boolean(fd.get("is_fixed_cost")),
        stop_id: stopVal ? Number(stopVal) : null,
        notes: fd.get("notes") || "",
        allow_admin_override: Boolean(overrideChk?.checked),
        expected_version: t.version,
      };

      try {
        const data = isEdit
          ? await api(`/api/trips/${t.id}/expenses/${existingExp.id}`, { method: "PATCH", body: JSON.stringify(payload) })
          : await api(`/api/trips/${t.id}/expenses`, { method: "POST", body: JSON.stringify(payload) });
        state.currentTrip = data.trip;
        closeModal();
        renderTripAll();
        toast(isEdit ? "Expense updated" : "Expense added!", "success");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  function openMemberEditModal(member) {
    const t = state.currentTrip;
    openModal(
      `Manage Member: ${member.name}`,
      `
      <form id="form-member-edit" class="form-grid">
        <div class="field">
          <label>Joined Date &amp; Time</label>
          <input type="datetime-local" name="joined_at" value="${escapeHtml(member.joined_at.slice(0, 16))}" />
        </div>
        <div class="field">
          <label>Status</label>
          <select name="status" id="mem-status-sel">
            <option value="active" ${member.is_active ? "selected" : ""}>Active</option>
            <option value="left" ${!member.is_active ? "selected" : ""}>Left / Inactive from a date</option>
          </select>
        </div>
        <div class="field ${member.is_active ? "hidden" : ""}" id="mem-left-wrap">
          <label>Left Effective Date &amp; Time (not charged after this)</label>
          <input type="datetime-local" name="left_at" value="${escapeHtml((member.left_at || new Date().toISOString()).slice(0, 16))}" />
        </div>
        <button type="submit" class="btn btn-primary btn-lg">Save Member Status</button>
      </form>
    `
    );
    const sel = document.getElementById("mem-status-sel");
    const leftWrap = document.getElementById("mem-left-wrap");
    sel.addEventListener("change", () => leftWrap.classList.toggle("hidden", sel.value === "active"));

    document.getElementById("form-member-edit").addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      const isActive = sel.value === "active";
      try {
        const data = await api(`/api/trips/${t.id}/members/${member.id}`, {
          method: "PATCH",
          body: JSON.stringify({
            joined_at: fd.get("joined_at") || null,
            is_active: isActive,
            left_at: isActive ? null : fd.get("left_at") || null,
            clear_left_at: isActive,
            expected_version: t.version,
          }),
        });
        state.currentTrip = data.trip;
        closeModal();
        renderTripAll();
        toast("Member updated", "success");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  function openTripSettings() {
    const trip = state.currentTrip;
    if (!isCurrentAdmin()) return;
    const currencies = Object.keys(CURRENCY_SYMBOLS).map((currency) =>
      `<option value="${currency}" ${currency === trip.base_currency ? "selected" : ""}>${currency}</option>`
    ).join("");
    openModal("Trip Settings", `
      <form id="form-trip-settings" class="form-grid">
        <div class="field"><label>Trip name</label><input name="name" maxlength="140" required value="${escapeHtml(trip.name)}" /></div>
        <div class="form-row-2">
          <div class="field"><label>Start date</label><input type="date" name="start_date" required value="${escapeHtml(trip.start_date)}" /></div>
          <div class="field"><label>End date</label><input type="date" name="end_date" required value="${escapeHtml(trip.end_date)}" /></div>
        </div>
        <div class="field">
          <label>Base currency</label>
          <select name="base_currency" ${trip.expenses.length ? "disabled" : ""}>${currencies}</select>
          ${trip.expenses.length ? '<span class="muted">Currency is fixed after the first expense.</span>' : ""}
        </div>
        <button class="btn btn-primary" type="submit">Save settings</button>
      </form>
    `);
    document.getElementById("form-trip-settings").addEventListener("submit", async (event) => {
      event.preventDefault();
      const fields = Object.fromEntries(new FormData(event.currentTarget));
      try {
        const response = await api(`/api/trips/${trip.id}`, {
          method: "PATCH",
          body: JSON.stringify({ ...fields, expected_version: trip.version }),
        });
        state.currentTrip = response.trip;
        closeModal();
        renderTripAll();
        toast("Trip settings saved.", "success");
      } catch (error) {
        toast(error.message, "error");
      }
    });
  }

  function openShareModal() {
    const t = state.currentTrip;
    const shareUrl = `${window.location.origin}/join/${t.join_code}`;
    openModal(
      "Invite Group Members",
      `
      <div class="form-grid">
        <p class="muted">Anyone joining mid-trip via this link or code will automatically have their join timestamp recorded so they aren't charged for earlier expenses.</p>
        <div class="field">
          <label>Join Code</label>
          <input readonly value="${escapeHtml(t.join_code)}" style="font-weight:800;letter-spacing:0.1em" />
        </div>
        <div class="field">
          <label>Shareable Invite Link</label>
          <input readonly id="share-url-inp" value="${escapeHtml(shareUrl)}" />
        </div>
        <button id="btn-copy-invite" class="btn btn-primary btn-lg">Copy Invite Link</button>
      </div>
    `
    );
    document.getElementById("btn-copy-invite").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(shareUrl);
        toast("Invite link copied.", "success");
      } catch {
        const input = document.getElementById("share-url-inp");
        input.focus();
        input.select();
        toast("Copy the selected invite link.", "info");
      }
    });
  }

  /* ================= GLOBAL BINDINGS ================= */
  function bindEvents() {
    document.getElementById("btn-home").addEventListener("click", showHome);
    document.getElementById("modal-close").addEventListener("click", closeModal);
    document.getElementById("modal-dialog").addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        closeModal();
      } else if (event.key === "Tab") {
        const focusable = [...event.currentTarget.querySelectorAll("button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href]")]
          .filter((control) => control.getClientRects().length > 0);
        const first = focusable[0];
        const last = focusable.at(-1);
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    });
    document.getElementById("modal-backdrop").addEventListener("click", (e) => {
      if (e.target.id === "modal-backdrop") closeModal();
    });

    document.getElementById("btn-open-create-modal").addEventListener("click", openCreateTripModal);
    document.getElementById("btn-open-join-modal").addEventListener("click", () => openJoinTripModal(""));

    document.getElementById("btn-open-demo").addEventListener("click", async () => {
      try {
        await loadTrips();
        const demo = state.trips.find((t) => t.is_demo);
        if (demo) await openTrip(demo.id);
      } catch (error) {
        toast(error.message, "error");
      }
    });

    document.getElementById("btn-reset-demo").addEventListener("click", async () => {
      try {
        const res = await api("/api/trips/demo/reset", { method: "POST" });
        await loadTrips();
        toast("Rajasthan Demo reset to clean initial state!", "success");
        if (state.currentTrip?.is_demo) {
          state.currentTrip = res.trip;
          renderTripAll();
        }
      } catch (e) {
        toast(e.message, "error");
      }
    });

    document.getElementById("active-member-select").addEventListener("change", (e) => {
      state.activeMemberId = Number(e.target.value);
      renderTripAll();
    });

    document.getElementById("btn-share-trip").addEventListener("click", openShareModal);
    document.getElementById("btn-quick-expense").addEventListener("click", () => openExpenseModal(null));
    document.getElementById("btn-add-expense-tab").addEventListener("click", () => openExpenseModal(null));
    document.getElementById("btn-add-stop-top").addEventListener("click", () => openStopModal(null, null));
    document.getElementById("btn-close-sugg").addEventListener("click", () => {
      document.getElementById("suggestions-card").classList.add("hidden");
      document.querySelector("[data-sugg-stop]")?.focus();
    });

    document.getElementById("btn-add-member-direct").addEventListener("click", () => {
      if (state.currentTrip?.is_demo) openJoinTripModal(state.currentTrip.join_code);
      else if (state.currentTrip) openShareModal();
    });

    document.getElementById("btn-trip-settings").addEventListener("click", openTripSettings);

    document.getElementById("btn-close-reopen-trip").addEventListener("click", async () => {
      const t = state.currentTrip;
      if (!t) return;
      const endpoint = t.status === "closed" ? "reopen" : "close";
      try {
        const data = await api(`/api/trips/${t.id}/${endpoint}`, { method: "POST" });
        state.currentTrip = data.trip;
        renderTripAll();
        if (endpoint === "close") {
          switchTab("settlement");
          toast("Trip closed! End-of-trip settlement plan generated.", "success");
        } else {
          toast("Trip reopened", "success");
        }
      } catch (err) {
        toast(err.message, "error");
      }
    });

    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
      btn.addEventListener("keydown", (event) => {
        const tabs = [...document.querySelectorAll(".tab-btn")];
        const index = tabs.indexOf(btn);
        const adjacent = {
          ArrowLeft: (index + tabs.length - 1) % tabs.length,
          ArrowRight: (index + 1) % tabs.length,
          Home: 0,
          End: tabs.length - 1,
        }[event.key];
        if (adjacent === undefined) return;
        event.preventDefault();
        switchTab(tabs[adjacent].dataset.tab);
        tabs[adjacent].focus();
      });
    });

    document.getElementById("exp-search").addEventListener("input", (e) => {
      state.expSearch = e.target.value;
      renderExpensesTab();
    });
    document.getElementById("exp-cat-filter").addEventListener("change", (e) => {
      state.expCat = e.target.value;
      renderExpensesTab();
    });

    document.getElementById("btn-copy-settlement").addEventListener("click", async () => {
      const t = state.currentTrip;
      if (!t) return;
      const lines = [
        `TripSplit Settlement — ${t.name}`,
        `Total Spend: ${fmtMoney(t.financials.total_spend, t.base_currency)}`,
        "",
        ...(t.financials.settlements.length
          ? t.financials.settlements.map((s) => `• ${s.from_name} pays ${s.to_name} ${s.formatted}${s.is_paid ? " (Paid)" : ""}`)
          : ["All settled!"]),
      ];
      try {
        await navigator.clipboard.writeText(lines.join("\n"));
        toast("Settlement summary copied.", "success");
      } catch {
        toast("Clipboard unavailable. You can still export the settlement as a CSV.", "error");
      }
    });

    document.getElementById("btn-export-csv").addEventListener("click", () => {
      if (state.currentTrip) window.location.href = `/api/trips/${state.currentTrip.id}/export?format=csv`;
    });
    document.getElementById("btn-print-report").addEventListener("click", () => window.print());
  }

  function switchTab(tabName) {
    state.activeTab = tabName;
    document.querySelectorAll(".tab-btn").forEach((button) => {
      const selected = button.dataset.tab === tabName;
      button.classList.toggle("active", selected);
      button.setAttribute("aria-selected", String(selected));
      button.tabIndex = selected ? 0 : -1;
    });
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("hidden", p.id !== `tab-${tabName}`));
    if (tabName === "route" && state.leafletMap) {
      setTimeout(() => state.leafletMap.invalidateSize(), 100);
    }
  }

  async function init() {
    bindEvents();
    await migrateSavedSessions();
    await loadTrips();

    // Check /join/CODE or ?trip=ID
    const pathMatch = window.location.pathname.match(/^\/join\/([A-Za-z0-9]+)/);
    const params = new URLSearchParams(window.location.search);
    if (pathMatch) {
      openJoinTripModal(pathMatch[1].toUpperCase());
    } else if (params.get("trip")) {
      await openTrip(Number(params.get("trip")));
    }
  }

  init().catch((e) => toast(e.message, "error"));
})();
