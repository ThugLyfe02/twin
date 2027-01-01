# Twin

Twin is an internal voice operations workspace. An operator can run 30 concurrent synthetic negotiations, follow individual transcripts, compare sourced quotes, switch assistant modes, and produce a proposal from a reviewed rate card. The same vault and answer policy serve the LiveKit SIP worker and the Vapi custom model endpoint.

## Run the session room

Use Python 3.11 or newer. The base install runs on a laptop without a GPU, phone number or provider account.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -e .
python -m twin serve
```

Open **http://127.0.0.1:8765**. The session selector starts with a fictional Meridian Studio conversation. Choose **Run rehearsal**, enter 30 lines and watch individual agents record comparable offers in one campaign. Each agent saves the best matching quote it observed with a reference to the originating call and event. Rehearsal offers are isolated from real calls.

**New session** opens a line in the waiting state. Record consent, enter a transcript turn, and inspect the source and the operator cue. Try “What does onboarding include?” and then “Does the agreement guarantee a particular uptime?” The first returns a reviewed excerpt. The second requests verification. A new session with the same stable contact ID, campaign and transport can recall previous commitments. **Source library** shows the example policy. **Call review** runs the daily replay, checks the signed event chains and exercises the queue handoff.

The checked-out Cloud workspace has a prepared virtual environment. From the repository root use `.venv/bin/python -m twin serve`. Windows activation is `.venv\Scripts\activate`. The base app uses loopback access. A remote operator connection requires an explicitly configured `TWIN_OPERATOR_TOKEN` and a trusted HTTPS ingress. The API exposes its schemas at `/docs`. Environment variables are read from the process. The shell can load a private configuration file using `set -a; . ./.env; set +a`.

## The voice path

```text
Verified SIP trunk → per-caller LiveKit room → twin-voice
                                               ├─ disclosure and DTMF consent
Remote microphone track → Deepgram Nova-3     ├─ final turns → vault → HUD
Operator microphone track → separate STT      ├─ reviewed answer / VERIFY
                                               └─ ElevenLabs Flash → caller
Vapi internal lines → authenticated custom model → same turn and evidence engine
Operator HUD → worksheet / PDF / stakeholder brief → durable workflow outbox
```

### LiveKit and SIP

The server reads [livekit.yaml](livekit.yaml). The SIP service reads a separate credential-bearing configuration. The trunk and dispatch rule live in LiveKit's API. The renderer writes all three types in the formats their consumers expect. Each dispatch rule restricts routing to a specific trunk and assigns a separate room to each caller.

1. Install the voice extra and the browser audio client with `python -m pip install -e '.[voice]'` and `npm ci`. The optional compose stack uses Linux host networking. On macOS or Windows use a Linux host or a managed LiveKit deployment for the SIP edge.
2. Set `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `DEEPGRAM_API_KEY`, `ELEVEN_API_KEY` and `ELEVEN_VOICE_ID`. Supply an ElevenLabs voice you own or have permission to use. Professional voice enrollment happens in the voice provider account. For a self-hosted loopback API, the URL is `ws://127.0.0.1:7880`. A browser connecting from another machine needs a reachable WSS URL.
3. Render the files using your assigned E.164 number and actual carrier signaling CIDRs. Additional `--carrier-cidr` arguments add carrier ranges. Credentials are generated into ignored files with owner-only permissions.

```sh
python -m integrations.routes --number "$TWIN_DID" --carrier-cidr "$TWIN_CARRIER_CIDR"
docker compose -f infra/compose.yaml up -d
lk sip inbound create infra/generated/inbound.json
```

4. Use the returned trunk ID. Render and register the dispatch rule, then start the worker in a second terminal with the same `TWIN_DATA` and domain pack as the HUD.

```sh
python -m integrations.routes --number "$TWIN_DID" --carrier-cidr "$TWIN_CARRIER_CIDR" --trunk-id "$TWIN_TRUNK_ID"
lk sip dispatch create infra/generated/dispatch.json
python -m integrations.voice start
```

5. Route the provider DID to the SIP edge. The manifest uses TCP/UDP 5060 for SIP, UDP 10000–10100 for RTP, 7880 for signaling, TCP 7881 and UDP 50000–50100 for WebRTC. Bind Redis to loopback. Set the advertised address and firewall rules for the deployment. Configure TLS ingress and carrier media encryption according to the trunk. Docker Compose orchestrates the media services. Run the Python services from the project environment.

The assistant identifies itself and asks the caller to press **1** before transcription. **9** stops capture and disconnects the line. Interim utterances can prefetch reviewed questions. Barge-in cancels pending speech and clears queued audio. **Join + transcribe mic** joins the active SIP room from an operator browser. **F9** enables co-pilot mode and the joined operator's microphone. **F8** returns to autonomous mode. Use **Focus** for a single-cue display and **Enable whisper** for per-turn speech on the operator device. Use a headset for these local cues. Browser microphone capture requires localhost or HTTPS. The worker processes each subscribed microphone track independently.

An existing ElevenLabs voice ID supplies the voice. The reviewed knowledge pack and the optional strategist/critic supply behavior. Professional cloning, handset acoustics, earpiece isolation and hardware smart-glasses integration require separate enrollment or device testing.

### Vapi outbound

Create a private JSON manifest with a unique campaign ID and a `participants` array. Every item has `name`, an E.164 `number`, `written_opt_in`, and `transcription_opt_in` references. Each batch accepts 1–30 distinct internal endpoints. Provision a verified originating number and the authorized ElevenLabs voice in Vapi. The receiving server needs `TWIN_VAPI_SECRET` and the same vault used by the launcher.

```sh
python -m integrations.vapi path/to/enrolled-lines.json
# Submits calls and can incur provider charges
python -m integrations.vapi path/to/enrolled-lines.json --send
```

Submission also uses `VAPI_API_KEY`, `VAPI_PHONE_ID`, `ELEVEN_VOICE_ID` and `TWIN_PUBLIC_URL`. Route only the required HTTPS callback paths from Vapi to the service. Custom-model tokens are scoped to the webhook routes separately from operator credentials. The adapter reserves a campaign/number pair before submission. An ambiguous provider response enters reconciliation. Inspect the provider call log and the local dial record before scheduling another campaign. Your provider sets actual concurrency and caller-ID reputation.

### Hold queues

`python -m integrations.queues` runs five synthetic queues, picks the first confirmed supervisor, and releases the other four. For a configured internal PBX, `--enrolled-pbx manifest.json` enables the LiveKit adapter. The manifest contains one to five `lines`, one `operator`, and an optional `timeout_seconds` up to 7200. Each endpoint has `number`, `written_opt_in`, and optional `dtmf` for its phone tree. Set `LIVEKIT_OUTBOUND_TRUNK` to a provisioned outbound trunk ID. Configure the PBX or supervisor to send DTMF **2** when ready. Answering the phone alone cannot win the race. The adapter rings the operator in a separate room, plays a short private brief, and moves the operator to the winning room. This requires LiveKit participant-move support. End-to-end timing depends on dialing, pickup and playback.

## Grounding, reasoning and memory

- [domain/subscription.json](domain/subscription.json) is validated against [the domain schema](domain/schema.json) and defines a **fictional** Northline subscription, source IDs, locators, reviewed answer aliases, graph edges and pricing inputs. Set `TWIN_DOMAIN` to your reviewed pack. No real product, ticket size, contract, voice sample or customer corpus was provided.
- [domain/lightrag.json](domain/lightrag.json) is the portable LightRAG custom-KG preload. Install `python -m pip install -e '.[graph]'`, then run `python -m integrations.graph`. The loader inserts source chunks, entities and relationships into LightRAG, persists a vector index under `var/lightrag`, and verifies edge provenance. The offline index uses lexical hash embeddings. The live answer path reads a compiled, in-memory view of the reviewed pack so it can run without a model server. Optional LightRAG backends can be selected with `TWIN_GRAPH_STORAGE` and `TWIN_VECTOR_STORAGE` plus their native database settings.
- A complete match against a reviewed question and a source review score of at least 0.92 can release the stored excerpt. Other matches show candidates and **VERIFY**. This score is a pack-review field. It does not measure factual probability. An optional OpenAI-compatible endpoint, configured with `TWIN_REASONER_URL`, `TWIN_REASONER_MODEL` and `TWIN_REASONER_KEY`, runs a strategist and a critic concurrently. The strategist selects a vetted question. The critic may withhold a source. Timeouts and malformed votes fall back to verification. These calls send the current utterance and matched excerpt to the configured endpoint.
- To index your supplied CRM export, correspondence, or handbook, run `python -m integrations.research --campaign "Studio evaluation" --title "Implementation notes" --file notes.txt`. PDF input uses the `documents` extra. For a chosen public page, use `--url` and `FIRECRAWL_API_KEY`. **Look up campaign sources** searches these dated excerpts. Importing a document makes its text retrievable. Publishing an automated spoken guarantee requires a reviewed domain entry.
- For spoken shared pricing, try “We can quote USD 4,200 for annual support.” On another consented line in the same campaign and transport, ask “What is the lowest USD quote for annual support?” The answer cites the exact saved event. A later revised quote supersedes the earlier price for that line.
- Tables of confirmed quotes use explicit amounts, currency, scope, source and timestamps. A changed quote retains both event references. The HUD also shows confirmed commitments and prior-contact history. **Stakeholder brief** builds finance, implementation or review notes from those records.
- The worker records channel duration, RMS level and clipping. It does not label anyone deceptive, derive a hidden walk-away price, or claim to infer emotional vulnerability from a waveform. The scenario model samples an operator-supplied budget range and reports how often each authorized offer fits. It has no empirical buyer conversion model.

## Proposals and downstream workflows

The worksheet uses decimal arithmetic, policy-defined discounts and cent rounding. It shows the monthly unit price, annual cost, term total and conditional ROI. With the example pack, ten seats for 24 months prepaid cost USD 6,624 annually and USD 13,248 over the term. The PDF names the source and labels the benefit assumption. The Monte Carlo worksheet uses a seeded triangular distribution to make its scenario counts reproducible.

Ending a consented session atomically creates a CRM recap, an email draft and, when there are commitments, a calendar draft. Set `TWIN_AUTO_QUEUE=crm,email,calendar` to enqueue selected automatic drafts for the configured receiver on actual provider calls. Rehearsal completion keeps these as local drafts.

Use **Create follow-up draft** to enqueue a CRM, email, SMS, calendar, agreement, payment or brief payload. The outbox stores the draft durably. Configure a receiver in n8n or Make and set `TWIN_WORKFLOW_URL` and `TWIN_WORKFLOW_SECRET`. Run `python -m twin deliver` from a periodic job to send the next eligible draft. Verify the HMAC-SHA256 of the raw body using `X-Twin-Signature`. Deduplicate using `Idempotency-Key`. Delivery uses a lease and bounded retries. The receiver owns real recipient resolution, delivery and CRM credentials.

```sh
python -m integrations.settlement studio-intro --seats 10 --months 24 --prepaid
```

This command previews the initial installment and source-bound terms. Use `--stage stripe` for a test-mode Stripe Checkout session or `--stage docusign` for a demo draft envelope containing the proposal. Staging requires an internal reviewer name/email and the corresponding variables in [.env.example](.env.example). The checkout amount covers the initial installment. Signed master terms, taxes, recurring billing, binding redlines, live settlement and outbound distribution require the actual commercial documents and account configuration.

## Nightly review and the vault

```sh
python -m twin rehearse --lines 30
python -m twin arena --export var/briefs
python -m twin nightwatch --utc-hour 2
python -m twin verify
```

The persistent `nightwatch` process reviews the previous UTC day. Restarting it catches the most recent due review. Running `arena --day YYYY-MM-DD` replays a specific date. It scores approved clarification prompts against unresolved turns and records observed call outcomes. Operational and synthetic champions are stored separately. The operational fallback reads the selected directive on subsequent turns. The score measures topic coverage. No neural weights are trained and no conversion uplift is inferred. Markdown briefs contain commitments and source-backed question/answer cards for an Obsidian vault.

Audio alignment is a separate optional GPU workflow. In a compatible WhisperX environment install the project and WhisperX, then run `python -m integrations.forensics CALL_ID recording.wav --device cuda --diarize` for an open, consented session. WhisperX aligns word times. Its diarization model requires the corresponding Hugging Face access and `HF_TOKEN`. The importer preserves anonymous speaker labels, source file digest and segment IDs.

SQLite WAL transactions serialize event inserts and preserve idempotency. Every event signs the preceding per-call event digest with HMAC-SHA256. Verification detects edits and internal chain breaks. A party with control of the database and signing key can rewrite history. Tail deletion requires an independently retained checkpoint to detect.

The default local demo database is plaintext. For an encrypted vault, install `python -m pip install -e '.[vault]'`, use a fresh private `TWIN_DATA` directory, and set a securely generated 64-hex-digit `TWIN_SQLCIPHER_KEY` before first launch. Keep the encryption key separately and back up the vault with its signing key. The media providers see audio on their configured paths. SQLCipher covers the vault database; exported PDFs, Markdown and a separately configured LightRAG index need their own storage protection.

## Verification and deployment status

Run `python -m unittest discover -s tests -v`. The suite exercises lifecycle and consent, duplicate delivery, memory isolation, deterministic pricing, PDFs, 30 concurrent calls, signatures, and the provider/workflow boundaries. Vapi and external settlement tests use mock transports. Local browser testing covered desktop and mobile layouts, consent, source lookup, quotes, PDF download, rehearsal monitoring and queue handoff.

### Carrier-free media test

With the voice extra installed and Docker running, execute the following from the checkout. The test creates throwaway service credentials, an inbound and outbound trunk, and a dispatch rule. One private SIP leg calls the other. A WebRTC participant joins the new room and publishes a three-second test signal. The script removes its Compose project after the run. Docker needs the pinned service images and the Node fixture image. The test line uses a fully internal Docker network.

```sh
npm ci --prefix tests/media
python tests/sip_loopback.py
```

This checkout includes the local runtime, deployment configuration and account adapters. This build has no enrolled personal voice, live carrier account, paid inference credentials, commercial data, or headset pairing. The implemented stack selects LiveKit, Vapi, Deepgram, ElevenLabs and LightRAG from the alternatives in the brief. It does not include native smart-glasses firmware, silent third-party monitoring, invented executive identities, Hume-based bluff scoring, automatic likeness videos, a generic code-execution sandbox or live neural-weight mutation. Full PSTN round-trip latency and hardware feedback must be measured on the target deployment.

## First call readiness

Run `python -m integrations.preflight` before submitting the first Vapi call. It checks access to the originating number and ElevenLabs voice, and verifies that the public callback accepts its dedicated credential. It reports only setting names and HTTP status.

In Codex Cloud, store VAPI_API_KEY as a personal HTTP secret restricted to api.vapi.ai and ELEVEN_API_KEY as a personal HTTP secret restricted to api.elevenlabs.io. Store VAPI_PHONE_ID and ELEVEN_VOICE_ID as environment variables. TWIN_VAPI_SECRET must be a cryptographically random direct environment secret shared by the launcher and callback server. TWIN_OPERATOR_TOKEN is a separate random direct environment secret protecting the HUD. TWIN_PUBLIC_URL is the public HTTPS origin serving the callbacks. An authenticated Cloud preview requires an ingress solution that permits authenticated provider callbacks.

For a local installation, put values in the ignored .env file with owner-only permissions (chmod 600 .env), then load it into the process. Keep all credential values out of chat and Git. Connect the same ElevenLabs account within Vapi's provider settings. Copy the voice ID for your enrolled personal voice from ElevenLabs. A Vapi-managed Deepgram transcription setup uses the provider configuration in Vapi.

Start with one enrolled personal destination and a short call. Verify voice identity, interruption behavior, source grounding and hangup before increasing concurrency. Measure actual turn latency on that call. Populate a personal knowledge pack with your real services and approved claims before enabling broader autonomous use.

## Campaign workspace

Open **Campaign** from a consented session. The workspace groups sessions by campaign and transport. Use **Refresh updates** to apply new activity while preserving your current search or comparison until you are ready.

| Tool | How to use it |
| --- | --- |
| Session objectives | Save a target outcome and walk-away condition before speaking. These are operator notes. |
| Decision makers | Record each stakeholder's role and outstanding concern. |
| Ask Twin | In an open internal session, enter a question to rehearse the actual answer policy and save both turns. |
| Campaign transcript | Search all included sessions by name or text and filter by speaker. |
| Bookmarks | Annotate an exact turn and revisit it through the Bookmarks filter. |
| Speaking share | Compare transcribed word counts by role. This measures words, not elapsed speaking time. |
| Review signals | Inspect budget, timing, approval and cancellation keywords alongside audio clipping events when available. |
| Verification queue | Record the answer and source for a flagged question. This is a review note and does not publish new voice claims. |
| Quote comparison | Rank current offers for matching currency and scope, then expand the revision history to inspect the source. |
| Budget matching | Enter seat count, annual budget and minimum revenue. Save acceptable options with the rate card reference. |
| Action list | Assign a turn or commitment to an owner, set a due date and track completion or overdue work. |
| Calendar export | Download open tasks as all-day events in an ICS file. |
| Campaign outcomes | See session counts by outcome and reopen individual histories. |
| Outbox | Review and edit automatic drafts, queue or cancel them, and retry failed delivery. A separate workflow worker handles transmission. |
| Setup | Inspect which settings are present without displaying their values. Run the CLI preflight for provider verification. |

Decisions and delivery changes append signed events. Version checks reject stale edits. The campaign snapshot reads all included history into memory, so very large campaigns may need pagination. Rehearsal data stays separate from provider calls. If you explicitly queue a draft, the configured workflow worker can transmit it.

## My Twin

Select a consented session and open **Campaign → My Twin**. Policies, decisions and results are scoped to that campaign and transport. One operator owns each workspace. Use a dedicated internal campaign to calibrate your choices. An empty history uses defaults. No real deals are bundled.

1. **Negotiation policy** sets a minimum annual revenue, maximum discount and longest acceptable term. Defaults allow zero discount, 12 months and no positive floor.
2. **Communication style** selects direct or warm versions of reviewed questions.
3. **Standing instructions** assign clarify, hold, trade or escalate to pricing, timing, approval, scope or other topics. Automatic releases the override.
4. **Shadow mode** privately displays the proposed action while the standard reply runs. Active applies it to verification follow-ups. Paused bypasses personal advice.
5. **Offer ranking** compares eligible terms by annual revenue, total value or first installment. The calculator explains each rejection. Limits apply to this calculator and the personal counteroffer path. Check separate PDF and settlement tools independently.
6. **Conditional counteroffers** use a narrow input format. With the sample pack, set 8% maximum discount, 24 months maximum, a USD 6600 floor and trade for price. Try “Our annual budget is USD 6650 for 10 seats.” in the simulator. In active mode with the local rules engine, Ask Twin proposes USD 6624 per year conditional on annual prepayment and a 24-month term. The optional remote critic path keeps numeric offers in the simulator. This never signs a contract.
7. **Turn coaching** lets you select a counterparty turn, record your preferred action and explain your choice. The reason is a private note. Behavioral learning uses the structured labels.
8. **Contact recall** prefers the latest eligible correction for a returning contact in the same scope. An explicit rule takes precedence. Lost choices lose contact priority.
9. **History import** accepts a JSON array of up to 500 deals. Use stable keys, one decision per deal. Duplicate identical rows are ignored. Conflicting identifiers reject the batch atomically. The template shows the format.
10. **Outcome learning** computes (wins + 2) / (wins + losses + 4) for each strategy. One case contributes at most one vote per topic. Unknown results stay outside the denominator. Five resolved cases per competing action and a 0.10 score gap are the default thresholds. Scores are descriptive associations, not causal effects or closing probabilities.
11. **Delayed outcomes** allow an operator to record a later win, loss or unknown result after hangup. The original call outcome remains visible in Campaign. My Twin uses the latest corrected result. Active practice and LiveKit playback record the strategy used on verification turns. Vapi model callbacks cannot establish playback, so use Teach for those calls.
12. **Decision explanations** expose the selected action, policy version, matching source events and competing scores. Simulator inputs do not enter learning history.
13. **Decision replay** compares the current policy against recorded choices in date order, excluding the target deal from earlier examples. This measures consistency with recorded actions, including observed actions. It is not an independent evaluation of the operator or a time-accurate reconstruction of earlier policies.
14. **Lesson revision and exclusion** replace or withdraw a coached example while preserving its event history. An operator correction supersedes observed behavior for that session and topic.
15. **Policy rollback** restores a prior configuration as a new signed event. Stale edits are rejected. Revoking the underlying session removes its contributions from future decisions, including policies and imports attached to it.

The engine rebuilds decisions from the current vault on each applicable turn. No model weights are updated. Reviewed excerpts still take precedence over personalized follow-ups. Test with representative objections and compare the proposed responses with your own before activating a policy. Use a separate campaign for each materially different product or negotiation role.

## Learning from your history

Open **My Twin** in a consented session. Preview a JSON export, inspect the counts, then import. Explain a decision before and after excluding a source to see its effect. Restore the source to include it again. Exclusion preserves the audit record. Use the same campaign and transport for the sessions that should share evidence.

```json
[
  {"kind":"email","speaker":"owner","id":"mail-01","date":"2025-01-01","deal":"D1","text":"Thanks for the update. Could you clarify the budget?"},
  {"kind":"call","speaker":"owner","id":"turn-01","date":"2025-01-02","deal":"D1","text":"Could we trade a discount for annual payment?"},
  {"kind":"outcome","date":"2025-01-04","deal":"D1","outcome":"won"}
]
```

Use unique IDs and stable deal keys. Export CRM outcomes as CSV with headers kind,date,deal,outcome. Use won, lost or unknown. Correct an outcome with a later dated row. Check unmatched outcomes before relying on rankings. For diarized JSON supply recording_id, owner_speaker, date, deal and segments containing speaker and text. Verify the speaker once per recording. Raw audio needs transcription first.

Run these in the app environment with the same private TWIN_DATA. Replace CALL_ID and paths. Keep exports outside Git.

```sh
python -m twin.learning CALL_ID /private/exports --owner me@example.com --preview
python -m twin.learning CALL_ID /private/exports --owner me@example.com --watch
python -m integrations.history_sync CALL_ID --preview
python -m integrations.history_sync CALL_ID --watch
```

The folder watcher checks every minute. Use sent EML or MBOX files with your exact sender address. The Gmail watcher checks Sent every 15 minutes while running. Use Gmail read-only OAuth and inject TWIN_GMAIL_REFRESH_TOKEN, TWIN_GMAIL_CLIENT_ID and TWIN_GMAIL_CLIENT_SECRET through your service secret manager. For a short run use TWIN_GMAIL_ACCESS_TOKEN instead. Use --query and --limit to control the sample. Preview first. Repeated IDs are deduplicated. Changed content under the same ID stops import. The importer processes raw text locally on the Twin server and saves derived features and keyed identifiers. Original exports and existing Twin transcripts retain their own storage policies.

Twin separates email style from speech and excludes assistant turns from native learning. English rules estimate topics, actions and wording habits. Quoted replies, aliases and ambiguous language can cause mistakes. Three distinct non-lost examples agreeing at least 70% can guide a default. Unknown results count as behavior only. Outcome rankings, contact history, explicit preferences and commitment checks can override defaults. Replay shows up to 100 recent examples with earlier history and current policy. It is a diagnostic, not a causal estimate of sales lift. Keep suggestions in review until you have checked them against fresh decisions and verified losses as well as wins. This does not train a voice model or grant permission to send or sign.

## Overview and continuous learning

Open Overview to inspect saved evidence, filter the most recent 30 records, check sync health or enter My Twin via Explore memory. The waveform is decorative. Linked deals count distinct cases with a known result in the decision examples. The win rate excludes unknown outcomes and shows a dash without labels. It measures the selected evidence sample only. A session selector chooses a campaign and transport. Sync reports belong to the specific worker target. Dashboard data refreshes every 15 seconds. A successful scan older than 30 minutes is overdue.

### Run one sync worker

Use a private runtime secret manager or load the ignored owner-only .env file into the server environment. The app does not load that file automatically. Configure only the sources you want. Use a dedicated consented session in your personal campaign. Find its full ID in the authenticated /api/state calls list. Never point this worker at a synthetic session.

- Set TWIN_IMPORT_DIR to a dedicated private directory. Publish completed files by atomic rename. Use transcript JSON and outcome CSV as described above. Set TWIN_OWNER_EMAIL for EML or MBOX. A bad file is isolated so other files can still import. File removal does not erase learned history. Use My Twin to exclude records.
- For Gmail use the read-only settings above. TWIN_GMAIL_QUERY overrides the default 30-day negotiation query. Each scan considers up to 1,000 matching Sent IDs and skips known message bodies. For larger mailboxes backfill with narrower queries or MBOX.
- For HubSpot use a private app token with crm.objects.deals.read in TWIN_HUBSPOT_TOKEN. The worker pages through deals and reads closed results with a close date. Use custom text property twin_deal_id for the exact Gmail thread ID or transcript deal key. Otherwise the key is hubspot: followed by the HubSpot record ID. Unknown states are skipped. Later dated outcomes supersede earlier ones. Same-day conflicting labels require reconciliation. Reopening a deal does not remove its previous result automatically.

```sh
python -m integrations.pulse CALL_ID --preview
export TWIN_SYNC_CALL=CALL_ID
python -m twin serve
```

Set TWIN_SYNC_CALL in the running service environment for automatic startup. The worker runs immediately and waits 15 minutes after each scan. Keep one server process per vault. For a separate process leave TWIN_SYNC_CALL unset and use python -m integrations.pulse CALL_ID --watch instead. Keep the worker running on persistent storage. Check source failures and unmatched outcomes before relying on learned strategies. Native consented operator turns update on read without a worker. Provider and assistant speech are not examples of your own voice.

### First personal call

Use the Vapi setup above. Set TWIN_TEST_NUMBER to your own enrolled E.164 phone and TWIN_TEST_CONSENT to a nonsecret reference documenting your opt-in to this AI call and transcription. Use separate operator and webhook secrets. The Overview voice panel lists missing settings without exposing values. Run python -m integrations.selftest to check provider access. Only when ready to ring the enrolled phone, run python -m integrations.selftest --send. The launcher requests one disclosed call capped at 90 seconds and reserves this test once per number in the vault. A submitted response confirms provider acceptance only. Check the phone, provider log and Twin call review for actual completion. Reconcile ambiguous submissions before any retry.

## Which negotiation tactics win?

Open **Overview → Tactic performance**. Filter by topic, channel and time window, then download an aggregate CSV. A case contributes one latest active example per topic. Filtering happens after that selection. The date window uses the example date, updated to the result date where available. Quality counts cover the entire campaign and transport. Historical email and transcript analysis withholds actions on or after the first known close date because the exports have day precision. A later correction changes the label without moving that cutoff. Style counts can still include follow-ups. Reviewed examples and operator-entered outcomes rely on the supplied attribution.

Twin reports raw win rates and nominal 95% Wilson intervals. Ranking smooths each observed rate with two wins and two losses. The outcome recommendation requires two eligible tactics, at least a ten-point smoothed lead, separated intervals, and a lead that survives assigning all unknown results against the candidate. An earlier winner must remain ahead on later records. The cutoff uses the date at the 75th percentile and keeps that whole date in the later group. Each eligible tactic needs two later closes. Channel reversals and disjoint channels block promotion. Explicit preferences, contact history and policy limits retain priority. Filters only affect the report. Unknown outcomes can inform wording and habitual actions, never the win count.

These checks assess historical association. Customer mix, deal size and selection bias can drive apparent differences. Repeated inspection of the same records is not independent validation. Before adopting a playbook, compare allowed tactics prospectively on comparable opportunities, record assignments before outreach and include losses and unresolved deals. Use one durable opportunity key across all sources. Avoid importing a reviewed case again under a different key.

### Continuous operation on Linux

Choose one scheduler. The built-in TWIN_SYNC_CALL worker runs while the app is alive. For an always-on host use the supplied systemd units instead. Use a dedicated unprivileged twin account and group, a read-only application install at /opt/twin with its .venv, and private persistent storage at /var/lib/twin. The web app and scheduler must use the same vault, key, and optional SQLCipher settings. Back up the database and vault key together. Keep exports accessible only to the service account.

1. Put TWIN_SYNC_CALL and the required source settings in /etc/twin/history.env with mode 0600. Use a consented non-rehearsal target. Set TWIN_DATA=/var/lib/twin for both processes. Leave TWIN_SYNC_CALL unset on the web process when using the timer.
2. Run the preview from the continuous learning instructions before starting the timer. Install infra/twin-history.service and infra/twin-history.timer in /etc/systemd/system. Run systemctl daemon-reload followed by systemctl enable --now twin-history.timer.
3. Check journalctl -u twin-history.service and python -m integrations.continuous --health with the service environment. The command returns nonzero on unseen, stalled, overdue or degraded scans. Monitor from outside the host to detect complete outages. The timer retries failures and catches up missed runs after reboot. The worker holds a local exclusive file lock and keeps 96 scan summaries. Use a single host and local disk.

### Signed CRM and transcript pushes

Expose POST /hooks/history through HTTPS only. Set TWIN_HISTORY_CALL to the target call ID on the web app (defaults to TWIN_SYNC_CALL). Set TWIN_HISTORY_SECRET to an independent random secret of at least 32 characters in the web and sender secret stores. Do not expose it to browser code. A trusted adapter must verify consent and speaker identity upstream. Sign the exact request bytes. The endpoint accepts up to 500 rows and 1 MiB within five minutes of the sender time. Repeated records are deduplicated. Use stable IDs across push and file feeds.

```python
import hmac, json, os, time
import httpx


def push(rows):
    body = json.dumps({"rows": rows}).encode()
    ts = str(int(time.time()))
    signature = hmac.digest(
        os.environ["TWIN_HISTORY_SECRET"].encode(), ts.encode() + b"." + body, "sha256"
    ).hex()
    return (
        httpx.post(
            os.environ["TWIN_PUBLIC_URL"].rstrip("/") + "/hooks/history",
            headers={
                "X-Twin-Time": ts,
                "X-Twin-Signature": signature,
                "Content-Type": "application/json",
            },
            content=body,
            timeout=20,
        )
        .raise_for_status()
        .json()
    )
```

Use the call and outcome rows from the learning example, adding boolean consented=true to each owner call excerpt. Inspect skipped counts. No audio or email bodies are accepted as separate file attachments. For browser regression checks install Playwright and Chromium in the development environment and run python tests/experience.py after installing the project in editable mode. This uses a disposable synthetic vault.
