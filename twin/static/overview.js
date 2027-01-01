"use strict";
let pulseTicket = 0,
  pulseData;
function drawSpectra() {
  const el = $("spectra"),
    w = el.clientWidth,
    h = el.clientHeight;
  if (!w) return;
  const ctx = el.getContext("2d");
  el.width = w * 2;
  el.height = h * 2;
  ctx.scale(2, 2);
  const g = ctx.createLinearGradient(0, 0, w, 0);
  ["#7056ff00", "#8063ff", "#ed98ff", "#918cff", "#46ecff", "#9c7bff"].forEach(
    (c, i) => g.addColorStop(i / 5, c),
  );
  ctx.strokeStyle = g;
  ctx.lineWidth = 0.88;
  ctx.globalCompositeOperation = "screen";
  for (let j = 0; j < 98; j++) {
    let t = j / 97;
    ctx.beginPath();
    for (let x = 0; x <= w; x += 1) {
      let u = x / w,
        y =
          0.52 +
          0.29 * Math.sin(u * 10 - 1 + t * 3.4) * Math.sin(3.14 * u) +
          0.12 * Math.sin(u * 17 + t * 2.4) +
          0.42 * (t - 0.5);
      ctx.lineTo(x, y * h);
    }
    ctx.globalAlpha = 0.18 + 0.56 * Math.pow(Math.cos(t * 7), 8);
    ctx.stroke();
  }
}
function showEvidence() {
  const filter = $("filterEvidence").value,
    box = $("evidenceRows");
  box.replaceChildren();
  const names = {
    operator: "Operator turn",
    call: "Transcript",
    email: "Sent email",
    outcome: "Deal result",
  };
  for (const r of pulseData.recent
    .filter((r) => !filter || r.channel === filter)
    .slice(0, 6)) {
    const line = node("div", null, "pulseLine");
    line.append(
      node("b", names[r.channel]),
      node("span", r.topic || "Outcome"),
      node("span", r.action || r.outcome || "Style only"),
      node("time", r.when),
    );
    box.append(line);
  }
  if (!box.children.length)
    box.append(node("p", "No matching records in the latest 30 sources."));
}
async function loadOverview() {
  const ticket = ++pulseTicket,
    sel = $("pulseSession");
  const d = await api(
    "/api/overview" +
      (sel.value ? "?call=" + encodeURIComponent(sel.value) : ""),
  );
  if (ticket !== pulseTicket || state.view !== "overview") return;
  pulseData = d;
  if (document.activeElement !== sel) {
    sel.replaceChildren(
      ...d.scopes.map(
        (s) =>
          new Option(
            s.campaign + " · " + s.transport + " · " + s.id.slice(0, 6),
            s.id,
          ),
      ),
    );
    sel.value = d.call || "";
  }
  sel.onchange = run(loadOverview);
  $("filterEvidence").onchange = showEvidence;
  $("inspectMemory").onclick = run(async () => {
    if (!d.call) {
      $("newBtn").click();
      return;
    }
    state.selected = d.call;
    await refresh(true);
    if (state.call?.id !== d.call)
      throw Error("Select this session in the session room.");
    tab = "My Twin";
    setView("desk");
  });
  $("voiceCheck").onclick = () => $("voiceSheet").showModal();
  $("voiceState").textContent = d.missing.length
    ? "Missing server settings"
    : "Settings present · provider verification required";
  $("needed").replaceChildren(...d.missing.map((k) => node("div", k)));
  const { email = 0, call = 0, operator = 0 } = d.channels,
    { won = 0, lost = 0 } = d.results;
  const sum = (obj) => Object.values(obj).reduce((a, b) => a + b, 0);
  $("profileCaption").textContent =
    (d.scopes.find((s) => s.id === d.call)?.transport === "rehearsal"
      ? "Rehearsal · "
      : "") +
    sum(d.channels) +
    " active records  /  " +
    sum(d.actions) +
    " decision examples";
  $("pulseStats").replaceChildren(
    ...[
      ["Sent emails", email, "✉"],
      ["Call excerpts", call + operator, "≋"],
      ["Linked deals", won + lost, "◇"],
      [
        "Win rate",
        won + lost ? Math.round((100 * won) / (won + lost)) + "%" : "—",
        "→",
      ],
    ].map(([label, n, icon]) => {
      const el = node("article");
      el.append(node("i", icon), node("span", label), node("strong", n));
      return el;
    }),
  );
  const patterns = $("patterns");
  patterns.replaceChildren();
  for (const [k, label] of Object.entries({
    clarify: "Clarify",
    trade: "Trade terms",
    hold: "Hold firm",
    escalate: "Escalate",
  })) {
    const line = node("div", null, "pulseLine"),
      n = d.actions[k] || 0;
    const m = node("progress");
    m.max = sum(d.actions) || 1;
    m.value = n;
    m.setAttribute("aria-label", label);
    line.append(node("span", label), m, node("b", n));
    patterns.append(line);
  }
  patterns.append(
    node(
      "small",
      won +
        " won  ·  " +
        lost +
        " lost  ·  " +
        d.unmatched +
        " unmatched outcomes",
    ),
  );
  const health = $("feedHealth");
  health.replaceChildren();
  for (const [k, { configured, last }] of Object.entries(d.sync)) {
    const stale = last && Date.now() / 1000 - last.at > 1800;
    const line = node("div", null, "pulseLine");
    line.append(
      node("b", k),
      node(
        "span",
        last
          ? last.added +
              " added · " +
              new Date(last.at * 1000).toLocaleTimeString([], {
                hour: "2-digit",
                minute: "2-digit",
              })
          : "",
      ),
      node(
        "small",
        !configured
          ? "Not configured"
          : !last
            ? "Awaiting sync"
            : last.failed
              ? "Check sync"
              : stale
                ? "Overdue"
                : "Synced",
        configured && last && !last.failed && !stale ? "synced" : "",
      ),
    );
    health.append(line);
  }
  health.append(node("small", "Reports from the 15-minute sync worker"));
  showEvidence();
  drawSpectra();
}
window.addEventListener("resize", drawSpectra);
setInterval(() => {
  if (state.view === "overview" && !document.hidden && !$("modal").open)
    run(loadOverview)();
}, 15000);
