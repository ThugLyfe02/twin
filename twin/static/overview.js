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
  if (d.scheduler && d.scheduler.status !== "unseen")
    health.append(
      node(
        "small",
        "Scheduled scans · " +
          d.scheduler.status +
          " · " +
          d.scheduler.failures +
          " failed or interrupted in " +
          d.scheduler.runs +
          " runs · " +
          d.scheduler.added +
          " added",
      ),
    );
  showEvidence();
  await loadLab();
  drawSpectra();
}
window.addEventListener("resize", drawSpectra);
setInterval(() => {
  if (state.view === "overview" && !document.hidden && !$("modal").open)
    run(loadOverview)();
}, 15000);

let labTicket = 0;
async function loadLab() {
  const ticket = ++labTicket,
    call = pulseData.call,
    body = $("labBody"),
    download = $("labExport");
  download.disabled = true;
  if (!call) {
    body.textContent = "Choose a consented session to begin.";
    return;
  }
  const params = new URLSearchParams({
    topic: $("labTopic").value,
    source: $("labSource").value,
    days: $("labDays").value,
  });
  const data = await api(
    "/api/personal/" + encodeURIComponent(call) + "/effectiveness?" + params,
  );
  if (ticket !== labTicket || call !== pulseData.call) return;
  const pct = (x) => (x === null ? "—" : Math.round(x * 100) + "%");
  const fmt = (x) => x.map(pct).join(" – ");
  const title = data.leader
    ? "Observed lead · " + data.leader
    : "No reliable lead";
  body.replaceChildren(
    node("b", title),
    node(
      "p",
      data.closed +
        " closed / " +
        data.cases +
        " distinct cases · minimum " +
        data.minimum +
        " closed per tactic",
    ),
  );
  const csv = [
    [
      "topic",
      "channel",
      "days",
      "action",
      "wins",
      "losses",
      "unknown",
      "rate",
      "wilson_low",
      "wilson_high",
      "still_needed",
    ],
  ];
  for (const r of data.ranks) {
    const line = node("div", null, "labRow"),
      track = node("div", null, "labTrack");
    if (r.rate !== null) {
      const interval = node("div");
      interval.style.left = r.interval[0] * 100 + "%";
      interval.style.width = (r.interval[1] - r.interval[0]) * 100 + "%";
      const point = node("i");
      point.style.left = r.rate * 100 + "%";
      track.append(interval, point);
    }
    line.append(
      node("b", r.action),
      node("span", r.won + "W · " + r.lost + "L · " + r.unknown + " open"),
      track,
      node("strong", pct(r.rate)),
      node("span", r.rate === null ? "No closes" : fmt(r.interval)),
      node("small", r.needed ? r.needed + " more needed" : "Sample reached"),
    );
    body.append(line);
    csv.push([
      data.topic,
      data.channel,
      data.days,
      r.action,
      r.won,
      r.lost,
      r.unknown,
      r.rate,
      ...r.interval,
      r.needed,
    ]);
  }
  body.append(
    node(
      "p",
      "Dots show win rates. Bands show 95% Wilson intervals. Historical associations cannot prove a tactic caused a win.",
    ),
  );
  for (const warning of data.blocks)
    body.append(node("div", warning, "labWarning"));
  const v = data.validation;
  if (v)
    body.append(
      node(
        "p",
        "Time check · " +
          v.earlier +
          " earlier deals · " +
          v.later +
          " from " +
          v.from +
          " · earlier candidate " +
          (v.candidate || "undetermined"),
      ),
    );
  const q = data.quality;
  body.append(
    node(
      "small",
      "Whole campaign and transport · " +
        (q.same_day || 0) +
        " close-day and " +
        (q.after_close || 0) +
        " later tactic records withheld · " +
        (q.superseded || 0) +
        " earlier observations replaced · " +
        (q.revisions || 0) +
        " outcome revisions" +
        (pulseData.intake
          ? " · Last webhook " +
            new Date(pulseData.intake.at * 1000).toLocaleString()
          : ""),
    ),
  );
  download.disabled = false;
  download.onclick = () => {
    const link = node("a");
    link.href = URL.createObjectURL(
      new Blob([csv.map((row) => row.join(",")).join("\r\n")], {
        type: "text/csv",
      }),
    );
    link.download =
      "twin-" + data.topic + "-" + data.channel + "-" + data.days + ".csv";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  };
}
for (const key of ["labTopic", "labSource", "labDays"])
  document.getElementById(key).onchange = () => run(loadLab)();
