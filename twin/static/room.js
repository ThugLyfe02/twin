"use strict";
const $ = (id) => document.getElementById(id);
const state = {
  selected: null,
  call: null,
  revision: -1,
  ticket: 0,
  busy: false,
  token: sessionStorage.getItem("twinToken") || "",
  view: "overview",
  client: null,
};

function node(tag, text, cls) {
  const n = document.createElement(tag);
  if (text != null) n.textContent = text;
  if (cls) n.className = cls;
  return n;
}

function notice(text) {
  $("notice").textContent = text;
  $("notice").hidden = !text;
}
async function api(path, body) {
  const headers = state.token
    ? {
        Authorization: "Bearer " + state.token,
      }
    : {};
  const init = {
    headers,
    cache: "no-store",
  };
  if (body !== undefined) {
    init.method = "POST";
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const r = await fetch(path, init);
  if (!r.ok) {
    if (r.status === 401 && !$("modal").open) login();
    let detail;
    try {
      detail = (await r.json()).detail;
    } catch {
      detail = r.statusText;
    }
    throw Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  if (r.headers.get("content-type") === "application/pdf") return r.blob();
  return (r.headers.get("content-type") || "").includes("application/json")
    ? r.json()
    : r.text();
}

function run(action) {
  return async (e) => {
    if (e) e.preventDefault();
    try {
      await action(e);
    } catch (err) {
      notice(err.message);
    }
  };
}

function dialog(title, fields, label, submit) {
  $("modalTitle").textContent = title;
  $("submit").textContent = label;
  $("dialogError").textContent = "";
  const inputs = {};
  $("fields").replaceChildren();
  for (const f of fields) {
    const wrap = node("label", f.label),
      input = node(f.options ? "select" : "input");
    input.name = f.key;
    input.required = f.required !== false;
    if (f.options) for (const o of f.options) input.add(new Option(o, o));
    else {
      input.type = f.type || "text";
      input.maxLength = f.maxLength || 140;
    }
    if (f.value !== undefined) input.value = f.value;
    if (f.min !== undefined) input.min = f.min;
    if (f.max !== undefined) input.max = f.max;
    if (f.step) input.step = f.step;
    wrap.append(input);
    $("fields").append(wrap);
    inputs[f.key] = input;
  }
  $("dialogForm").onsubmit = async (e) => {
    e.preventDefault();
    $("submit").disabled = true;
    try {
      await submit(
        Object.fromEntries(
          Object.entries(inputs).map(([k, i]) => [k, i.value.trim()]),
        ),
      );
      $("modal").close();
    } catch (err) {
      $("dialogError").textContent = err.message;
    } finally {
      $("submit").disabled = false;
    }
  };
  $("modal").showModal();
}
$("dismiss").onclick = $("cancel").onclick = () => $("modal").close();

function login() {
  dialog(
    "Operator access",
    [
      {
        key: "token",
        label: "Workspace token",
        type: "password",
      },
    ],
    "Unlock",
    async (v) => {
      state.token = v.token;
      await api("/api/state");
      sessionStorage.setItem("twinToken", v.token);
      await refresh(true);
      notice("");
    },
  );
}

function list(el, items, empty, render) {
  el.replaceChildren();
  if (!items.length) {
    el.append(node("p", empty, "dim"));
    return;
  }
  for (const item of items) el.append(render(item));
}

function row(a, b) {
  const n = node("div", a, "listrow");
  if (b) n.append(node("small", b));
  return n;
}
const timeOf = (s) =>
  new Date(s).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });

function line(event) {
  const d = event.data,
    el = node("div", null, "entry"),
    head = node("div", null, "entryhead");
  const other = d.speaker === "counterparty",
    who = other
      ? "Counterparty"
      : d.speaker === "operator"
        ? "Operator"
        : "Assistant";
  head.append(
    node("span", who.slice(0, 1), "role" + (other ? " other" : "")),
    node("strong", who),
    node("time", timeOf(event.at)),
  );
  el.append(head, node("p", d.text));
  return el;
}

function display(c) {
  const changed = !state.call || state.call.id !== c.id;
  if (changed) $("dossier").replaceChildren();
  state.call = c;
  $("practiceBtn").hidden =
    c.status !== "active" || !["internal", "rehearsal"].includes(c.transport);
  if (state.view === "desk") {
    if (changed || c.outcome === "revoked") run(loadDesk)();
    else $("reloadDesk").textContent = "Refresh updates";
  }
  const active = c.status === "active",
    turns = c.events.filter((e) => e.kind === "turn"),
    last = turns.at(-1),
    evidence = last?.data.evidence;
  $("sessionName").textContent = c.name;
  $("transport").textContent = c.transport;
  $("callStatus").textContent = c.status;
  $("callStatus").className = "state " + c.status;
  $("modeMetric").textContent =
    c.mode === "copilot" ? "Co-pilot" : "Autonomous";
  const endScroll =
    changed ||
    $("timeline").scrollHeight -
      $("timeline").scrollTop -
      $("timeline").clientHeight <
      36;
  list(
    $("timeline"),
    turns,
    "The transcript will appear here when a turn is added.",
    line,
  );
  if (endScroll) $("timeline").scrollTop = $("timeline").scrollHeight;
  $("cue").textContent =
    last?.data.move ||
    (active
      ? "Add a turn to start the co-pilot."
      : "Waiting for session input.");
  $("inputHint").textContent =
    c.status === "waiting"
      ? "Record consent to begin."
      : c.status === "ended"
        ? "Session closed."
        : c.transport === "rehearsal"
          ? "Internal rehearsal"
          : "Saved to the local vault";
  for (const e of $("turnForm").elements) e.disabled = !active;
  $("modeBtn").textContent =
    c.mode === "copilot" ? "Autonomous · F8" : "Co-pilot · F9";
  $("modeBtn").disabled = !active || c.transport === "vapi";
  $("endBtn").disabled = c.status === "ended";
  $("consentBtn").hidden =
    c.status !== "waiting" || !["internal", "rehearsal"].includes(c.transport);
  $("noteBtn").disabled = $("offerBtn").disabled = !active;
  $("draftBtn").disabled = !c.consent || c.outcome === "revoked";
  $("bridgeBtn").hidden = c.transport !== "livekit" || !active;
  $("evidenceBadge").textContent = evidence?.status || "Pending";
  $("evidence").replaceChildren();
  if (evidence?.answer) $("evidence").append(node("p", evidence.answer));
  else
    $("evidence").append(
      node(
        "p",
        evidence
          ? "Verify this claim before using it."
          : "Awaiting a question.",
        "dim",
      ),
    );
  if (evidence?.sources.length) {
    const s = evidence.sources[0];
    $("evidence").append(node("span", s.id + " / " + s.locator, "sourceid"));
  }
  list(
    $("offers"),
    c.current_offers,
    "Quotes appear here across lines in this campaign.",
    (e) =>
      row(
        e.data.currency + " " + e.data.amount + " · " + e.name,
        e.data.scope + " · event " + e.seq,
      ),
  );
  for (const change of c.changes.slice(-3))
    $("offers").append(
      row(
        "Revised quote: " +
          change.previous.data.amount +
          " → " +
          change.current.data.amount,
        "Events " + change.previous.seq + " and " + change.current.seq,
      ),
    );
  list(
    $("notes"),
    c.events.filter((e) => e.kind === "commitment"),
    "No commitments recorded.",
    (e) => row(e.data.text, timeOf(e.at)),
  );
  list(
    $("recall"),
    c.recall,
    "No earlier commitments or quotes for this contact in this campaign.",
    (e) =>
      row(
        e.data.text || e.data.currency + " " + e.data.amount,
        e.at.slice(0, 10) + " · " + e.call.slice(0, 8),
      ),
  );
  const follow = c.events.find((e) => e.kind === "follow_up");
  if (follow)
    $("notes").append(
      row(
        follow.data.text,
        "Post-call drafts · " + follow.data.channels.join(", "),
      ),
    );
  const advice = c.events
    .filter((e) => e.kind === "advice" && last && e.seq > last.seq)
    .at(-1)?.data;
  if (advice && advice.backend !== "local rules") {
    $("cue").textContent = advice.question;
    if (advice.status === "VERIFY") {
      $("evidenceBadge").textContent = "VERIFY";
      $("evidence").replaceChildren(
        node("p", "The critic flagged this answer for verification."),
      );
    }
  }
  if (advice?.personal) {
    const p = advice.personal;
    $("evidence").append(
      row(
        p.mode + " · " + p.action + " · " + p.topic,
        p.why +
          " · policy " +
          p.version +
          (p.rate_source ? " · " + p.rate_source : ""),
      ),
    );
    if (p.mode === "active" && advice.status === "VERIFY")
      $("cue").textContent = p.line;
  }
  if (advice?.audio)
    $("evidence").append(
      node(
        "small",
        "Channel level " +
          advice.audio.rms_dbfs +
          " dBFS · " +
          advice.audio.clipped_samples +
          " clipped samples",
      ),
    );
  if (state.whisper && last && state.lastWhisper !== c.id + ":" + last.seq) {
    state.lastWhisper = c.id + ":" + last.seq;
    speakCue();
  }
  followFeed(c);
  updateTimer();
}

function updateTimer() {
  const last = state.call?.events.filter((e) => e.kind === "turn").at(-1);
  const rem = last
    ? Math.ceil(
        (Date.parse(last.at) + last.data.pause_seconds * 1000 - Date.now()) /
          1000,
      )
    : 0;
  $("silence").textContent =
    rem > 0 ? "Hold silence · " + rem + "s" : "Operator channel";
}
async function refresh(force = false) {
  const ticket = ++state.ticket,
    s = await api("/api/state");
  if (ticket !== state.ticket) return;
  $("activeCount").textContent = s.active;
  $("totalCount").textContent = s.total;
  state.termMonths = s.terms_months.map(String);
  $("domainMetric").textContent = s.sample ? "Example subscription" : s.domain;
  $("railDomain").textContent = s.sample
    ? "Example domain pack"
    : "Local domain pack";
  const changed = s.revision !== state.revision;
  if (changed || force) {
    $("callSelect").replaceChildren(
      ...s.calls.map((c) => new Option(c.name + " · " + c.campaign, c.id)),
    );
    if (!state.selected || !s.calls.some((c) => c.id === state.selected))
      state.selected = s.calls[0]?.id;
    $("callSelect").value = state.selected || "";
    $("workspace").hidden = !state.selected;
    if (state.selected) {
      const c = await api("/api/calls/" + state.selected);
      if (ticket !== state.ticket) return;
      display(c);
    }
    state.revision = s.revision;
  }
}

function cmd(path, data, id = state.selected) {
  return api("/api/calls/" + encodeURIComponent(id) + "/" + path, {
    nonce: crypto.randomUUID(),
    ...data,
  });
}

function editEvent(title, fields, action, build = (x) => x) {
  const id = state.selected;
  dialog(title, fields, "Save", async (v) => {
    await cmd(action, build(v), id);
    await refresh(true);
  });
}
$("newBtn").onclick = () =>
  dialog(
    "New session",
    [
      {
        key: "name",
        label: "Contact or organization",
      },
      {
        key: "identity",
        label: "Stable contact ID or E.164 number",
      },
      {
        key: "campaign",
        label: "Campaign",
        value: "Studio evaluation",
      },
    ],
    "Create session",
    async (v) => {
      const c = await api("/api/calls", v);
      state.selected = c.id;
      setView("room");
      await refresh(true);
    },
  );
$("batchBtn").onclick = () =>
  dialog(
    "Parallel rehearsal",
    [
      {
        key: "lines",
        label: "Number of synthetic lines",
        type: "number",
        min: 1,
        max: 30,
        value: 6,
      },
    ],
    "Run lines",
    async (v) => {
      const r = await api("/api/rehearsals", {
        lines: Number(v.lines),
      });
      state.selected = r.first_call;
      setView("room");
      await refresh(true);
      notice(
        r.lines +
          " rehearsal lines launched. Select a session to follow its transcript and shared quotes.",
      );
    },
  );
$("callSelect").onchange = run(async () => {
  await leaveAudio();
  state.selected = $("callSelect").value;
  await refresh(true);
});
$("turnForm").onsubmit = run(async () => {
  const txt = $("utterance").value.trim();
  if (!txt) return;
  await cmd("turn", {
    text: txt,
    speaker: $("speaker").value,
  });
  $("utterance").value = "";
  await refresh(true);
});
$("consentBtn").onclick = () =>
  editEvent(
    "Record consent",
    [
      {
        key: "basis",
        label: "Evidence of affirmative consent",
      },
    ],
    "consent",
  );
$("offerBtn").onclick = () =>
  editEvent(
    "Record comparable quote",
    [
      {
        key: "amount",
        label: "Quoted amount",
        type: "number",
        min: 0.01,
        step: "0.01",
      },
      {
        key: "currency",
        label: "Currency",
        options: ["USD", "CAD", "EUR", "GBP"],
      },
      {
        key: "scope",
        label: "Scope, quantity and period",
      },
      {
        key: "basis",
        label: "Quote source or transcript reference",
      },
    ],
    "offer",
  );
$("noteBtn").onclick = () =>
  editEvent(
    "Record commitment",
    [
      {
        key: "text",
        label: "Agreed action and owner",
        maxLength: 4000,
      },
    ],
    "commitment",
  );
$("draftBtn").onclick = () =>
  editEvent(
    "Queue follow-up draft",
    [
      {
        key: "channel",
        label: "Workflow",
        options: [
          "crm",
          "email",
          "sms",
          "calendar",
          "agreement",
          "payment",
          "brief",
        ],
      },
      {
        key: "text",
        label: "Draft content",
        maxLength: 4000,
      },
    ],
    "draft",
  );
$("endBtn").onclick = () =>
  editEvent(
    "End session",
    [
      {
        key: "outcome",
        label: "Outcome",
        options: ["completed", "follow-up", "won", "lost", "revoked"],
      },
    ],
    "end",
  );
async function changeMode(mode) {
  if (!state.call || state.call.status !== "active") return;
  if (state.client && mode === "autonomous")
    await state.client.localParticipant.setMicrophoneEnabled(false);
  await cmd("mode", {
    mode,
  });
  await refresh(true);
  if (state.client && mode === "copilot")
    await state.client.localParticipant.setMicrophoneEnabled(true);
}
$("modeBtn").onclick = run(() =>
  changeMode(state.call.mode === "copilot" ? "autonomous" : "copilot"),
);
window.addEventListener("keydown", (e) => {
  if (
    !e.repeat &&
    !$("modal").open &&
    state.view === "room" &&
    !$("modeBtn").disabled &&
    ["F8", "F9"].includes(e.key)
  )
    run(() => changeMode(e.key === "F8" ? "autonomous" : "copilot"))(e);
});
function speakCue() {
  speechSynthesis.cancel();
  speechSynthesis.speak(new SpeechSynthesisUtterance($("cue").textContent));
}
$("glanceBtn").onclick = () => {
  const focused = document.body.classList.toggle("focused");
  $("glanceBtn").textContent = focused ? "Exit focus" : "Focus";
};
$("listenBtn").onclick = run(() => {
  if (!window.speechSynthesis)
    throw Error("Speech synthesis is unavailable on this device.");
  state.whisper = !state.whisper;
  $("listenBtn").textContent = state.whisper
    ? "Mute whisper"
    : "Enable whisper";
  if (state.whisper) speakCue();
  else speechSynthesis.cancel();
});
let feedId = null,
  feedController = null;
function followFeed(call) {
  const id = call.status === "active" ? call.id : null;
  if (feedId === id) return;
  feedController?.abort();
  feedId = id;
  if (!id) return;
  const ctrl = (feedController = new AbortController());
  const after = call.events.at(-1)?.seq || 0;
  async function listen() {
    const headers = state.token
      ? { Authorization: "Bearer " + state.token }
      : {};
    const response = await fetch("/api/calls/" + id + "/feed?after=" + after, {
      headers,
      signal: ctrl.signal,
    });
    if (!response.ok) return;
    const reader = response.body.getReader(),
      decoder = new TextDecoder();
    let buffer = "";
    while (!ctrl.signal.aborted) {
      const part = await reader.read();
      if (part.done) break;
      buffer += decoder.decode(part.value, { stream: true });
      const boundary = buffer.lastIndexOf("\n\n");
      if (boundary >= 0) {
        const messages = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        if (messages.includes("data:") && state.selected === id)
          await refresh(true);
      }
    }
  }
  listen()
    .catch(() => {})
    .finally(() => {
      if (feedController === ctrl) feedId = null;
    });
}
$("briefBtn").onclick = run(async () => {
  const content = await api("/api/calls/" + state.selected + "/brief");
  const url = URL.createObjectURL(
    new Blob([content], {
      type: "text/markdown",
    }),
  );
  const a = node("a");
  a.href = url;
  a.download = "twin-" + state.selected + ".md";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

function termInput() {
  return {
    seats: Number($("seats").value),
    monthly_benefit: $("benefit").value || null,
  };
}

function table(target, head, rows) {
  const wrap = node("div", null, "tablewrap"),
    t = node("table"),
    h = node("thead"),
    hr = node("tr"),
    b = node("tbody");
  head.forEach((s) => hr.append(node("th", s)));
  h.append(hr);
  t.append(h, b);
  rows.forEach((r) => {
    const tr = node("tr");
    r.forEach((s) => tr.append(node("td", s)));
    b.append(tr);
  });
  wrap.append(t);
  target.replaceChildren(wrap);
}
$("priceForm").onsubmit = run(async () => {
  const r = await api("/api/terms", termInput());
  table(
    $("terms"),
    ["Months", "Billing", "Annual USD", "ROI"],
    r.rows.map((v) => [
      v.months,
      v.prepaid ? "Prepaid" : "Monthly",
      v.annual,
      v.roi_pct === null ? "—" : v.roi_pct + "%",
    ]),
  );
  $("terms").append(node("small", "Source " + r.source + " · " + r.pack));
});
$("simBtn").onclick = () =>
  dialog(
    "Budget scenarios",
    [
      {
        key: "low",
        label: "Assumed annual budget floor (USD)",
        type: "number",
        min: 1,
        value: 6000,
      },
      {
        key: "high",
        label: "Assumed annual budget ceiling (USD)",
        type: "number",
        min: 1,
        value: 8000,
      },
    ],
    "Simulate",
    async (v) => {
      const r = await api("/api/scenarios", {
        ...termInput(),
        low: Number(v.low),
        high: Number(v.high),
      });
      table(
        $("terms"),
        ["Months", "Billing", "Annual USD", "Within budget"],
        r.rows.map((x) => [
          x.months,
          x.prepaid ? "Prepaid" : "Monthly",
          x.annual,
          x.within_budget + " / " + x.scenarios,
        ]),
      );
      $("terms").append(node("small", r.distribution + " · seed " + r.seed));
    },
  );
async function library() {
  const pack = await api("/api/domain");
  $("packID").textContent = pack.id;
  list($("libraryList"), pack.chunks, "No reviewed sources.", (c) => {
    const el = node("article", null, "source");
    el.append(
      node("small", c.id + " / " + c.locator),
      node("h3", c.title),
      node("p", c.text),
      node("small", c.subject + " → " + c.relation + " → " + c.object),
    );
    return el;
  });
}
$("searchForm").onsubmit = run(async () => {
  const r = await api("/api/search", {
    text: $("query").value,
  });
  const el = node("div", null, "result");
  el.append(
    node("strong", r.status),
    node("p", r.answer || "Review the source before making a claim."),
    node("small", r.sources.map((s) => s.id).join(" · ")),
  );
  $("searchResult").replaceChildren(el);
});
$("arenaBtn").onclick = run(async () => {
  const r = await api("/api/arena", {});
  $("arenaResult").replaceChildren(
    row(r.evaluated + " unresolved turns · " + r.winner, r.directive),
  );
});
$("auditBtn").onclick = run(async () => {
  const r = await api("/api/vault");
  $("auditResult").replaceChildren(
    row(r.events + " signed events verified", r.calls + " session chains"),
  );
});

function setView(v) {
  state.view = v;
  const title = {
    overview: "Overview",
    room: "Session room",
    library: "Source library",
    review: "Call review",
    desk: "Campaign",
  }[v];
  $("title").textContent = $("crumb").textContent = title;
  for (const p of ["overview", "room", "library", "review", "desk"])
    $(p + "View").hidden = p !== v;
  document
    .querySelectorAll(".nav")
    .forEach((n) => n.classList.toggle("active", n.dataset.view === v));
  if (v === "overview") run(loadOverview)();
  if (v === "desk") run(loadDesk)();
  if (v === "library") run(library)();
}
document
  .querySelectorAll(".nav")
  .forEach((n) => (n.onclick = () => setView(n.dataset.view)));
async function leaveAudio() {
  if (state.client) {
    await state.client.disconnect();
    state.client = null;
    $("bridgeBtn").textContent = "Join + transcribe mic";
  }
}
$("bridgeBtn").onclick = run(async () => {
  if (state.client) {
    await leaveAudio();
    return;
  }
  const info = await api("/api/calls/" + state.selected + "/join", {});
  const sdk = await import("/sdk/livekit-client.esm.mjs");
  const room = new sdk.Room();
  room.on(sdk.RoomEvent.TrackSubscribed, (track) => {
    if (track.kind === "audio") {
      const el = track.attach();
      el.dataset.peerAudio = "true";
      document.body.append(el);
    }
  });
  room.on(sdk.RoomEvent.TrackUnsubscribed, (track) =>
    track.detach().forEach((el) => el.remove()),
  );
  await room.connect(info.url, info.token);
  state.client = room;
  $("bridgeBtn").textContent = "Leave audio";
  await room.startAudio();
  await changeMode("copilot");
});
async function poll() {
  try {
    if (!$("modal").open) await refresh();
  } catch (e) {
    notice(e.message);
  } finally {
    setTimeout(poll, 1100);
  }
}
setInterval(updateTimer, 250);
setView("overview");
poll();

$("pdfBtn").onclick = () =>
  dialog(
    "Export proposal",
    [
      {
        key: "months",
        label: "Term in months",
        options: state.termMonths,
      },
      {
        key: "billing",
        label: "Billing",
        options: ["Monthly", "Annual upfront"],
      },
    ],
    "Download PDF",
    async (v) => {
      const blob = await api("/api/calls/" + state.selected + "/proposal", {
        ...termInput(),
        months: Number(v.months),
        prepaid: v.billing === "Annual upfront",
      });
      const url = URL.createObjectURL(blob),
        a = node("a");
      a.href = url;
      a.download = "twin-proposal.pdf";
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
  );

$("queueBtn").onclick = run(async () => {
  const r = await api("/api/queue-test", {});
  $("queueResult").replaceChildren(
    row(
      r.brief,
      Object.entries(r.lines)
        .map(([i, s]) => "Line " + i + " · " + s)
        .join(" / "),
    ),
  );
});
$("dossierBtn").onclick = () =>
  dialog(
    "Campaign source lookup",
    [
      {
        key: "q",
        label: "Search terms (leave blank for recent sources)",
        required: false,
      },
    ],
    "Search",
    async (v) => {
      const r = await api(
        "/api/calls/" +
          state.selected +
          "/dossier?q=" +
          encodeURIComponent(v.q),
      );
      list($("dossier"), r, "No matching sources in this campaign.", (s) =>
        row(s.body, s.title + " · " + s.locator + " · " + s.id),
      );
    },
  );

$("stakeBtn").onclick = () =>
  dialog(
    "Stakeholder brief",
    [
      {
        key: "role",
        label: "Audience",
        options: ["finance", "implementation", "review"],
      },
    ],
    "Prepare",
    async (v) => {
      const r = await api(
        "/api/calls/" + state.selected + "/stakeholder/" + v.role,
      );
      list($("dossier"), r.facts, "No recorded items for this audience.", (f) =>
        row(f.text, f.source),
      );
    },
  );
