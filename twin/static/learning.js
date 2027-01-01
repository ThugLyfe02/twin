"use strict";

function historyPanel(m, path, update) {
  const { profiles, records, unmatched } = m.learning;
  const box = panel(
    "Learning sources",
    control(
      m.policy.adapt ? "Disable learned wording" : "Enable learned wording",
      () => update({ adapt: !m.policy.adapt }),
    ),
  );
  const summary = node(
    "p",
    records.filter((x) => !x.excluded).length +
      " active sources · " +
      unmatched +
      " unmatched outcomes",
  );
  box.append(summary);
  for (const [name, p] of Object.entries(profiles)) {
    const signals = Object.entries(p.markers)
      .map(([k, n]) => k + " " + n)
      .join(" · ");
    item(
      box,
      name + " · " + p.count + " samples",
      p.sentence_words +
        " median words per sentence · " +
        p.questions +
        " with questions · " +
        p.contractions +
        " with contractions",
    );
    box.append(node("small", signals));
  }
  if (!records.length)
    box.append(
      node(
        "p",
        "Operator turns are analyzed automatically outside rehearsals. Import a history file to start with previous work.",
      ),
    );
  const file = node("input");
  file.type = "file";
  file.accept = ".json";
  file.setAttribute("aria-label", "Raw history JSON");
  const review = node("div");
  const read = async () => {
    if (!file.files.length) throw Error("Choose a history file first.");
    if (file.files[0].size > 10000000)
      throw Error("Use the local importer for files above 10 MB.");
    const rows = JSON.parse(await file.files[0].text());
    const r = await api(path + "/history", { rows, preview: true });
    review.replaceChildren();
    item(
      review,
      r.added + " new records",
      Object.entries({ ...r.channels, ...r.skipped })
        .map(([k, v]) => k + " " + v)
        .join(" · "),
    );
    if (r.added)
      review.append(
        control("Import reviewed records", async () => {
          await api(path + "/history", { rows });
          await loadDesk();
        }),
      );
  };
  file.onchange = () => review.replaceChildren();
  const details = node("details");
  details.append(
    node("summary", "Import call transcripts, email text or CRM outcomes"),
  );
  details.append(
    node(
      "p",
      "Use one JSON array. Each line needs a stable deal ID and date. Full email exports and CSV files use the local importer.",
    ),
  );
  const template = [
    {
      kind: "call",
      id: "turn-1",
      speaker: "owner",
      deal: "deal-1",
      date: "2025-01-01",
      text: "Replace with your words",
    },
    {
      kind: "email",
      id: "email-1",
      speaker: "owner",
      deal: "deal-1",
      date: "2025-01-02",
      text: "Replace with your email",
    },
    { kind: "outcome", deal: "deal-1", date: "2025-02-01", outcome: "won" },
  ];
  const pre = node("pre", JSON.stringify(template, null, 2));
  pre.style.whiteSpace = "pre-wrap";
  details.append(pre, file, control("Preview import", read), review);
  box.append(details);
  const log = node("details");
  log.append(node("summary", "Inspect or exclude a source"));
  for (const x of records.slice().reverse()) {
    item(
      log,
      "#" + x.seq + " · " + x.channel + " · " + x.when,
      [x.topic, x.action, x.outcome, x.excluded ? "Excluded" : "Included"]
        .filter(Boolean)
        .join(" · "),
      control(x.excluded ? "Restore source" : "Exclude source", async () => {
        await api(path + "/flag", { source: x.seq, excluded: !x.excluded });
        await loadDesk();
      }),
    );
  }
  box.append(log);
}
