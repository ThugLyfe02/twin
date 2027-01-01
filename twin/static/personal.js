"use strict";

async function personalPage() {
  const call = state.call.id;
  const path = "/api/personal/" + call;
  const m = await api(path);
  if (state.call.id !== call || tab !== "My Twin" || state.view !== "desk")
    return;
  content.replaceChildren();
  const p = m.policy;
  const update = async (patch) => {
    await api(path + "/policy", {
      policy: { ...p, ...patch },
      version: m.version,
    });
    await loadDesk();
  };
  const select = (key, label, options, value) =>
    field(key, label, { options, value });
  const num = (key, label, min, max) =>
    field(key, label, { type: "number", min, max, value: p[key] });
  historyPanel(m, path, update);
  const profile = panel(
    "Negotiation policy",
    control("Edit policy", () =>
      dialog(
        "Negotiation policy",
        [
          select(
            "mode",
            "Use in conversations",
            ["shadow", "active", "paused"],
            p.mode,
          ),
          select("style", "Voice style", ["direct", "warm"], p.style),
          select(
            "priority",
            "Rank offers by",
            ["annual revenue", "total value", "cash upfront"],
            p.priority,
          ),
          num("floor", "Annual revenue floor in USD", 0, 1e12),
          num("discount", "Maximum discount (%)", 0, 100),
          num("months", "Longest term in months", 1, 240),
          num("minimum", "Minimum outcomes per strategy", 2, 100),
        ],
        "Save policy",
        update,
      ),
    ),
  );
  item(
    profile,
    p.mode.toUpperCase() + " · " + p.style + " · " + p.priority,
    "Applies to " +
      state.call.campaign +
      " / " +
      state.call.transport +
      " · version " +
      m.version,
  );
  profile.append(
    node(
      "p",
      {
        shadow:
          "Compare recommendations privately while the standard assistant replies.",
        active:
          "Twin uses your strategy for clarification questions. Reviewed source answers stay verbatim.",
        paused: "Personal recommendations are disabled.",
      }[p.mode],
    ),
  );
  item(
    profile,
    "USD " +
      p.floor +
      " floor · " +
      p.discount +
      "% maximum discount · " +
      p.months +
      " months maximum",
    "The offer calculator enforces these limits. Proposals and settlement still require separate operator review.",
  );
  const rules = panel("Standing instructions");
  for (const topic of m.topics)
    item(
      rules,
      topic,
      p.rules[topic] || "Follow evidence",
      control("Change", () =>
        dialog(
          "Preference for " + topic,
          [
            select(
              "action",
              "Preferred response",
              ["automatic", ...m.actions],
              p.rules[topic] || "automatic",
            ),
          ],
          "Save",
          (v) => {
            const next = { ...p.rules };
            if (v.action === "automatic") delete next[topic];
            else next[topic] = v.action;
            return update({ rules: next });
          },
        ),
      ),
    );
  const lab = panel("Decision simulator");
  const prompt = node("input");
  prompt.placeholder = "Can you discount the annual rate?";
  prompt.setAttribute("aria-label", "Negotiation scenario");
  prompt.style.width = "100%";
  const results = node("div");
  lab.append(
    prompt,
    control("Explain decision", async () => {
      const r = await api(path + "/simulate", {
        text: prompt.value || prompt.placeholder,
      });
      results.replaceChildren();
      item(
        results,
        r.action + " · " + r.line,
        r.why +
          " · " +
          r.topic +
          (r.style_source ? " · wording from " + r.style_source : "") +
          (r.rate_source ? " · " + r.rate_source : ""),
      );
      const grid = node("div");
      results.append(grid);
      table(
        grid,
        ["Approach", "Wins", "Losses", "Unrated", "Score"],
        r.ranks.map((x) => [
          x.action,
          x.won,
          x.lost,
          x.unknown,
          x.eligible ? x.score : "Insufficient data",
        ]),
      );
      results.append(
        node(
          "small",
          r.sources.length
            ? "Source events " + r.sources.join(", ")
            : "No matching history yet.",
        ),
      );
    }),
    results,
  );
  const options = panel("Offer comparison");
  const matrix = node("div");
  options.append(
    control("Find best offer", () =>
      dialog(
        "Model an offer",
        [
          field("seats", "Seats", { type: "number", min: 1 }),
          field("budget", "Annual budget in USD", {
            type: "number",
            min: 1,
            step: "0.01",
          }),
        ],
        "Evaluate",
        async (v) => {
          const r = await api(path + "/deal", v);
          matrix.replaceChildren(node("h3", r.decision));
          for (const x of r.options)
            item(
              matrix,
              x.months +
                " mo · " +
                (x.prepaid ? "prepaid" : "monthly") +
                " · USD " +
                x.annual +
                " per year",
              x.blocked.join(" / ") ||
                "Eligible · USD " + x.initial + " due initially · " + r.source,
            );
        },
      ),
    ),
    matrix,
  );
  const teach = panel("Teach from a conversation");
  const turns = desk.turns.filter(
    (t) => t.speaker === "counterparty" && t.call === call,
  );
  if (!turns.length)
    teach.append(
      node("p", "Add a counterparty turn in Session room to teach a decision."),
    );
  for (const t of turns.slice().reverse()) {
    const last = m.samples.find((x) => x.source === t.seq);
    item(
      teach,
      t.text,
      last
        ? last.excluded
          ? "Excluded"
          : last.action + " · " + last.reason
        : "Event " + t.seq,
      control(last ? "Revise" : "Teach", () =>
        dialog(
          "What would you do?",
          [
            select(
              "action",
              "Your response",
              m.actions,
              last?.action || "clarify",
            ),
            field("reason", "Why", {
              value: last?.reason || "",
              maxLength: 500,
            }),
            select(
              "outcome",
              "Outcome if the call has no final result",
              ["unknown", "won", "lost"],
              last?.outcome || "unknown",
            ),
            select(
              "use",
              "Use this lesson",
              ["yes", "no"],
              last?.excluded ? "no" : "yes",
            ),
          ],
          "Save lesson",
          async (v) => {
            await api(path + "/teach", {
              action: v.action,
              reason: v.reason,
              outcome: v.outcome,
              source: t.seq,
              version: last?.version || 0,
              excluded: v.use === "no",
            });
            await loadDesk();
          },
        ),
      ),
    );
  }
  if (state.call.status === "ended") {
    const result = panel(
      "Final deal result",
      control("Record outcome", () =>
        dialog(
          "Update outcome",
          [
            select(
              "outcome",
              "Result",
              ["won", "lost", "unknown"],
              m.result?.outcome || "unknown",
            ),
            field("reason", "What changed?", { maxLength: 500 }),
          ],
          "Save",
          async (v) => {
            await api(path + "/result", {
              ...v,
              version: m.result?.version || 0,
            });
            await loadDesk();
          },
        ),
      ),
    );
    item(
      result,
      m.result?.outcome || state.call.outcome,
      m.result?.reason || "Original call outcome",
    );
  }
  const history = panel("Historical decisions");
  const file = node("input");
  file.type = "file";
  file.accept = ".json";
  file.setAttribute("aria-label", "Decision history JSON");
  history.append(
    node(
      "p",
      "Import up to 500 decisions. Use one unique key per deal. The file stays in your workspace.",
    ),
    file,
    control("Import history", async () => {
      if (!file.files.length)
        throw Error("Choose a decision history JSON file.");
      const data = JSON.parse(await file.files[0].text());
      const r = await api(path + "/import", { examples: data });
      notice(r.added + " decisions imported.");
      await loadDesk();
    }),
    control("Download template", () => {
      const a = node("a");
      a.href = URL.createObjectURL(
        new Blob(
          [
            JSON.stringify(
              [
                {
                  key: "replace-with-deal-id",
                  when: new Date().toISOString().slice(0, 10),
                  topic: "price",
                  action: "hold",
                  outcome: "unknown",
                  reason: "Replace this example with your decision",
                },
              ],
              null,
              2,
            ),
          ],
          { type: "application/json" },
        ),
      );
      a.download = "decision-template.json";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    }),
  );
  for (const s of m.samples.slice().reverse())
    item(
      history,
      s.topic +
        " · " +
        s.action +
        " · " +
        s.outcome +
        (s.excluded ? " · excluded" : ""),
      s.when + " · #" + s.version + " · " + s.reason,
    );
  const replay = panel("Decision replay");
  const matches = m.replay.filter((r) => r.predicted === r.actual).length;
  item(
    replay,
    matches + " of " + m.replay.length + " choices matched",
    "Current policy replayed against earlier examples. This is a consistency check, not a forecast.",
  );
  for (const r of m.replay.filter((r) => r.predicted !== r.actual))
    item(
      replay,
      "Twin chose " + r.predicted + " · you chose " + r.actual,
      "Event " + r.version,
    );
  const versions = panel("Policy history");
  for (const rev of m.versions.slice().reverse())
    item(
      versions,
      "Version " +
        rev.version +
        " · " +
        rev.policy.mode +
        " · " +
        rev.policy.style,
      rev.at +
        " · " +
        rev.policy.discount +
        "% maximum · " +
        rev.policy.months +
        " months",
      control("Restore", () => update(rev.policy)),
    );
}
