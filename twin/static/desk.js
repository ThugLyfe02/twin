"use strict";
let desk,
  tab = "Prepare",
  serial = 0;
const content = $("deskContent");
function control(label, fn) {
  const b = node("button", label);
  b.onclick = run(fn);
  return b;
}
function panel(title, action) {
  const box = node("article", null, "panel card"),
    head = node("div", null, "cardtop");
  head.append(node("h3", title));
  if (action) head.append(action);
  box.append(head);
  content.append(box);
  return box;
}
function item(box, title, details, ...buttons) {
  const el = row(title, details);
  if (buttons.length) {
    const bar = node("div", null, "deskActions");
    bar.append(...buttons);
    el.append(bar);
  }
  box.append(el);
}
function field(key, label, extra = {}) {
  return { key, label, ...extra };
}
async function loadDesk() {
  const ticket = ++serial,
    c = state.call;
  const ready = await api("/api/readiness");
  const snapshot =
    c?.consent && c.outcome !== "revoked"
      ? await api("/api/desk/" + c.id)
      : null;
  if (ticket !== serial || state.view !== "desk") return;
  $("reloadDesk").textContent = "Refresh";
  desk = snapshot;
  $("campaignTitle").textContent = desk
    ? c.campaign + " · " + c.transport
    : "Choose a consented session";
  $("summary").textContent = desk
    ? Object.entries(desk.outcomes)
        .map(([k, n]) => n + " " + k)
        .join("   /   ") +
      "   ·   " +
      desk.turns.length +
      " turns"
    : "";
  $("deskTabs").replaceChildren();
  const pages = {
    Prepare: prepare,
    "My Twin": () => run(personalPage)(),
    Transcript: transcript,
    Review: reviewDesk,
    Quotes: quotes,
    Tasks: tasks,
    Outbox: outbox,
    Setup: () => setup(ready),
  };
  if (!desk) {
    content.replaceChildren();
    setup(ready);
    return;
  }
  for (const key of Object.keys(pages)) {
    const b = control(key, () => {
      tab = key;
      return loadDesk();
    });
    if (tab === key) b.className = "primary";
    $("deskTabs").append(b);
  }
  content.replaceChildren();
  pages[tab]();
}
$("reloadDesk").onclick = run(loadDesk);
$("deskBtn").onclick = () => setView("desk");
$("practiceBtn").onclick = () => {
  const id = state.call.id,
    nonce = crypto.randomUUID();
  dialog(
    "Practice with Twin",
    [
      field("text", "Ask a question", {
        maxLength: 4000,
        value: $("utterance").value,
      }),
    ],
    "Ask Twin",
    async (v) => {
      const r = await api("/api/desk/" + id + "/practice", { ...v, nonce });
      await refresh(true);
      notice(r.answer);
    },
  );
};
function save(call, kind, key, values, prior) {
  return api("/api/desk/" + call + "/decision", {
    kind,
    key,
    version: prior?.version || 0,
    ...values,
  }).then(loadDesk);
}
function edit(kind, label, fields, prior, source) {
  const call = prior?.call || source?.call || state.call.id,
    key = prior?.key || String(source?.seq || crypto.randomUUID());
  dialog(
    label,
    fields.map((f) => ({ ...f, value: prior?.[f.key] ?? f.value })),
    "Save",
    (v) =>
      save(
        call,
        kind,
        key,
        {
          ...v,
          source: source?.seq ?? prior?.source,
          due: v.due || null,
          done: prior?.done || false,
        },
        prior,
      ),
  );
}
function prepare() {
  for (const [kind, title, fields] of [
    [
      "plan",
      "Session objectives",
      [
        field("text", "Target outcome"),
        field("owner", "Boundary or walk-away condition"),
      ],
    ],
    [
      "stakeholder",
      "Decision makers",
      [field("text", "Name and role"), field("owner", "Decision or concern")],
    ],
  ]) {
    const box = panel(
      title,
      control("Add", () => edit(kind, title, fields)),
    );
    const records = desk.decisions.filter((d) => d.kind === kind);
    if (!records.length)
      box.append(node("p", "Add an entry for " + state.call.name + ".", "dim"));
    for (const d of records)
      item(
        box,
        d.text,
        d.name + " · " + d.owner,
        control("Edit", () => edit(kind, title, fields, d)),
      );
  }
  const box = panel("Session history");
  for (const c of desk.calls)
    item(
      box,
      c.name,
      c.started.slice(0, 16).replace("T", " ") +
        " UTC · " +
        (c.outcome || c.status),
      control("Open", async () => {
        await leaveAudio();
        state.selected = c.id;
        setView("room");
        await refresh(true);
      }),
    );
}
function transcript() {
  const box = panel("Campaign transcript"),
    input = node("input"),
    filter = node("select"),
    results = node("div");
  input.placeholder = "Search words or a name";
  input.setAttribute("aria-label", "Search turns");
  for (const role of [
    "All speakers",
    "counterparty",
    "operator",
    "assistant",
    "Bookmarks",
  ])
    filter.add(new Option(role, role));
  filter.setAttribute("aria-label", "Filter transcript");
  box.append(input, filter, results);
  function render() {
    results.replaceChildren();
    const q = input.value.toLowerCase();
    for (const t of desk.turns) {
      const mark = desk.decisions.find(
        (d) => d.kind === "bookmark" && d.source === t.seq,
      );
      if (!(t.text + " " + t.name).toLowerCase().includes(q)) continue;
      if (
        filter.value === "Bookmarks"
          ? !mark
          : filter.selectedIndex && filter.value !== t.speaker
      )
        continue;
      item(
        results,
        t.text,
        [t.name, t.speaker, timeOf(t.at), "#" + t.seq, ...t.source_ids].join(
          " · ",
        ),
        control(mark ? "Edit bookmark" : "Bookmark", () =>
          edit(
            "bookmark",
            "Bookmark turn",
            [field("text", "Why this matters")],
            mark,
            t,
          ),
        ),
        taskButton(t),
      );
      if (mark) results.append(node("p", mark.text, "dim"));
    }
    if (!results.children.length)
      results.append(node("p", "No matching turns."));
  }
  input.oninput = filter.onchange = render;
  render();
}
function reviewDesk() {
  const stats = panel("Speaking share by word count"),
    total = Object.values(desk.words).reduce((a, b) => a + b, 0);
  for (const [k, n] of Object.entries(desk.words)) {
    const meter = node("progress");
    meter.max = total;
    meter.value = n;
    item(
      stats,
      k + " · " + Math.round((100 * n) / total) + "%",
      n + " words",
      meter,
    );
  }
  const issues = panel("Verification queue");
  for (const t of desk.issues) {
    const prior = desk.decisions.find(
      (d) => d.kind === "resolution" && d.source === t.seq,
    );
    item(
      issues,
      t.text,
      t.name +
        " · #" +
        t.seq +
        (prior ? " · " + prior.text + " / " + prior.owner : " · Open"),
      control(prior ? "Revise" : "Resolve", () =>
        edit(
          "resolution",
          "Document the answer",
          [
            field("text", "Reviewed answer"),
            field("owner", "Source and locator"),
          ],
          prior,
          t,
        ),
      ),
      taskButton(t),
    );
  }
  if (!desk.issues.length)
    issues.append(node("p", "No unresolved counterparty turns."));
  const risk = panel("Review signals");
  for (const t of desk.risks)
    item(risk, t.topic + " · " + t.text, t.name + " · event " + t.seq);
  if (!desk.risks.length)
    risk.append(node("p", "No flagged terms or clipped audio."));
}
function quotes() {
  const box = panel("Comparable offers");
  if (!desk.quotes.length)
    box.append(
      node(
        "p",
        "Record quotes with the same scope and currency to compare them.",
      ),
    );
  for (const group of desk.quotes) {
    const section = node("section");
    box.append(section);
    section.append(
      node(
        "h3",
        group.scope + " · " + group.currency + " " + group.spread + " spread",
      ),
    );
    for (const q of group.offers) {
      const details = node("details");
      details.append(
        node(
          "summary",
          q.name +
            " · " +
            group.currency +
            " " +
            q.amount +
            " · change " +
            q.delta,
        ),
      );
      for (const h of q.history)
        item(
          details,
          h.currency + " " + h.amount,
          h.at + " · " + h.basis + " · #" + h.seq,
        );
      section.append(details);
    }
  }
  const calc = panel(
    "Find terms within budget",
    control("Calculate", () =>
      dialog(
        "Annual limits",
        [
          field("seats", "Seats", { type: "number", min: 1 }),
          field("cap", "Customer budget (USD)", { type: "number", min: 1 }),
          field("floor", "Minimum annual revenue (USD)", {
            type: "number",
            min: 0,
          }),
        ],
        "Compare",
        async (v) => {
          const r = await api("/api/terms", { seats: Number(v.seats) });
          const fits = r.rows
            .filter((x) => +x.annual >= +v.floor && +x.annual <= +v.cap)
            .sort((a, b) => b.annual - a.annual);
          output.replaceChildren();
          if (!fits.length)
            output.append(node("p", "No authorized terms meet both limits."));
          for (const x of fits) {
            const text =
              v.seats +
              " seats · " +
              x.months +
              " months · " +
              (x.prepaid ? "prepaid" : "monthly") +
              " · USD " +
              x.annual +
              " annually";
            item(
              output,
              text,
              r.source + " · total USD " + x.total,
              control("Save option", () =>
                save(state.call.id, "offer_plan", crypto.randomUUID(), {
                  text,
                  owner: r.pack + " / " + r.source,
                }),
              ),
            );
          }
        },
      ),
    ),
  );
  const output = node("div");
  calc.append(output);
  for (const d of desk.decisions.filter((d) => d.kind === "offer_plan"))
    item(calc, d.text, d.name + " · " + d.owner);
}
const taskFields = [
  field("text", "Next step"),
  field("owner", "Owner"),
  field("due", "Due date", { type: "date" }),
];
function taskButton(t) {
  return control("Assign", () =>
    edit(
      "task",
      "Assign next step",
      [
        { ...taskFields[0], value: t.text, maxLength: 3000 },
        ...taskFields.slice(1),
      ],
      null,
      t,
    ),
  );
}
function tasks() {
  const box = panel(
    "Action list",
    control("New task", () => edit("task", "New task", taskFields)),
  );
  const rows = desk.decisions
    .filter((d) => d.kind === "task")
    .sort(
      (a, b) => Number(a.done) - Number(b.done) || a.due.localeCompare(b.due),
    );
  for (const d of rows) {
    const status = d.done
      ? "Done"
      : d.due < new Date().toISOString().slice(0, 10)
        ? "Overdue"
        : "Open";
    item(
      box,
      d.text,
      [status, d.due, d.owner, d.name, d.source ? "#" + d.source : ""].join(
        " · ",
      ),
      control(d.done ? "Reopen" : "Complete", () =>
        save(
          d.call,
          d.kind,
          d.key,
          {
            text: d.text,
            due: d.due,
            owner: d.owner,
            done: !d.done,
            source: d.source,
          },
          d,
        ),
      ),
      control("Edit", () => edit("task", "Edit task", taskFields, d)),
    );
  }
  if (rows.some((d) => !d.done))
    box.append(
      control("Download calendar", () => calendar(rows.filter((d) => !d.done))),
    );
  const notes = panel("Recorded commitments");
  for (const t of desk.notes)
    item(notes, t.text, t.name + " · #" + t.seq, taskButton(t));
}
function calendar(rows) {
  const escape = (s) =>
    s
      .replaceAll("\\", "\\\\")
      .replaceAll(",", "\\,")
      .replaceAll(";", "\\;")
      .replace(/\r?\n/g, "\\n");
  const lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Twin//Tasks//EN"];
  for (const d of rows)
    lines.push(
      "BEGIN:VEVENT",
      "UID:" +
        d.call +
        "-" +
        d.key.replace(/[^A-Za-z0-9_-]/g, "") +
        "@twin.local",
      "DTSTAMP:" +
        new Date().toISOString().replace(/[-:]/g, "").split(".")[0] +
        "Z",
      "DTSTART;VALUE=DATE:" + d.due.replaceAll("-", ""),
      "SUMMARY:" + escape(d.owner + " / " + d.text),
      "END:VEVENT",
    );
  lines.push("END:VCALENDAR", "");
  const a = node("a");
  a.href = URL.createObjectURL(
    new Blob([lines.join("\r\n")], { type: "text/calendar" }),
  );
  a.download = "twin-tasks.ics";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
function outbox() {
  const box = panel("Workflow delivery");
  if (!desk.jobs.length)
    box.append(
      node("p", "End a session or create a follow-up to see drafts here."),
    );
  for (const j of desk.jobs) {
    const act = (action, body = "") =>
      api("/api/desk/" + j.call + "/dispatch", {
        id: j.id,
        revision: j.revision,
        action,
        body,
      }).then(loadDesk);
    const buttons = [];
    if (j.state === "draft")
      buttons.push(
        control("Edit", () =>
          dialog(
            "Edit draft",
            [field("body", "Content", { value: j.body, maxLength: 4000 })],
            "Save",
            (v) => act("edit", v.body),
          ),
        ),
        control("Queue delivery", () => act("queue")),
      );
    if (j.state === "failed")
      buttons.push(control("Retry", () => act("retry")));
    if (["draft", "failed", "queued"].includes(j.state))
      buttons.push(control("Cancel", () => act("cancel")));
    item(
      box,
      j.body,
      [j.channel, j.state, j.attempts + " attempts", j.error]
        .filter(Boolean)
        .join(" · "),
      ...buttons,
    );
  }
}
function setup(ready) {
  const box = panel("Configuration");
  for (const [key, ok] of Object.entries(ready))
    item(box, key, ok ? "Configured" : "Unset");
  box.append(
    node(
      "p",
      "Presence only. Run the provider preflight to verify access.",
      "dim",
    ),
  );
}
