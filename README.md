# Life Hub

A local, personal "life AI" — one place that knows what's in the fridge, what
cleaning is due, and what's on the work calendar, so it can answer questions
and give a daily briefing across all of it. Deliberately separate from
HomeMind/Smithware (that's a B2B lead-gen tool with its own business-specific
safety rules that don't belong here).

## Status

**v0.2 — conversational, still no app integration.** The priority right now is
the assistant experience itself (talk to it, get an answer, have it act on
what you said) rather than automating data entry from other apps — that
comes after. No integration with any Android app yet; we don't yet know
whether the fridge-tracking, cleaning-tracking, or workday-planner apps
expose any data outside themselves (API, export, IFTTT/Tasker support). Until
that's confirmed, everything is tracked locally via CLI/chat, so it's useful
today. When we know what those apps actually support, we add adapters that
import into the same tables — the data model shouldn't need to change much.

## Why local-first

Same reasoning as HomeMind: a small Python service, SQLite for storage, no
cloud account, no dependency on a hosting provider. Runs on your PC to start;
the dashboard can be made phone-reachable over Tailscale later, the same way
HomeMind's `/usage` page is (see that repo's `docs/OPERATOR_DASHBOARD.md` for
the pattern — bind to one specific Tailscale IP, never `0.0.0.0`).

## Launching it

Double-click **`Open Life Hub.cmd`** (or the "Life Hub" shortcut on your
Desktop) — no terminal typing needed. It sets the window title, changes to
this folder automatically regardless of where it's launched from, runs the
chat program, and only pauses to show an error message if something goes
wrong (e.g. a missing API key) instead of just vanishing.

If you ever move this folder, re-run the desktop-shortcut setup (ask me, or
see the PowerShell snippet in this repo's git history) since the shortcut
points at a fixed path.

## Android APK

The Android app in `android-app/` is a small native WebView client for the
PC-hosted Life Hub server. Install the APK, start Life Hub on the PC, then
enter the phone URL printed by the desktop launcher, such as the same-wifi
`http://<LAN-IP>:8791` URL or the Tailscale URL.

## What's here today

```powershell
python -m lifeai init

python -m lifeai fridge add --name "Milk" --quantity 1 --unit gallon --expires 2026-07-25
python -m lifeai fridge list
python -m lifeai fridge list --expiring-within-days 3
python -m lifeai fridge consume ITEM_ID

python -m lifeai clean add --name "Vacuum living room" --area "Living room" --frequency-days 7
python -m lifeai clean list
python -m lifeai clean list --overdue
python -m lifeai clean done TASK_ID

python -m lifeai work add --title "Send invoice" --due 2026-07-22
python -m lifeai work list
python -m lifeai work list --status open
python -m lifeai work done ITEM_ID

python -m lifeai briefing
```

`briefing` is the seed of "ask it what needs attention today" instead of
checking three apps separately — and now there's an actual conversation on
top of it:

```powershell
pip install -e .

# One-time: set your OpenAI API key as an environment variable.
# Never paste the raw key into a chat session with any AI assistant --
# type it directly into your own terminal.
$env:OPENAI_API_KEY = "sk-..."       # current PowerShell session only
setx OPENAI_API_KEY "sk-..."         # persists across sessions

python -m lifeai chat
```

Then just talk to it: "add milk to the fridge, expires Friday," "what's
expiring soon," "mark vacuuming done," "what's on my plate this week." It
calls the same `fridge`/`clean`/`work`/`briefing` functions the CLI commands
above use — chat and CLI both operate on the exact same data.

## Architecture: provider-agnostic by design

`lifeai/ai_provider.py` defines an `AIProvider` protocol (one method:
`get_completion(messages, tools) -> AssistantTurn`) and the tool schemas/
dispatch logic, independent of any specific AI backend. `lifeai/chat.py` (the
conversation loop) only talks to that interface. `lifeai/providers/` holds
backend implementations — `openai_provider.py` today; a local Ollama or
Claude-API provider can be added later as a new module implementing the same
protocol, with no changes needed to the chat loop or tool definitions.

Model is configurable via `OPENAI_MODEL` (defaults to `gpt-4o-mini` in
`providers/openai_provider.py`) — OpenAI's model lineup changes over time, so
check your account's current models rather than assuming that default is
still current.

## Routing to Claude Code, Codex, and HomeMind (the relay)

`lifeai/relay.py` classifies each chat message and, for coding/technical
work, routes it to a real coding agent as a subprocess instead of handling
it internally — see the routing rules in that file's docstring. Two
backends:

- **Claude Code** — always tries the headless CLI first (`claude -p
  --output-format stream-json`), which works with either an existing
  `claude login` session (your Claude subscription) or `ANTHROPIC_API_KEY`.
  It only falls back to automating the Claude desktop app's window (visible,
  slower, needs a local Ollama vision model) if the CLI can't be found or
  isn't authenticated. To make sure you're on the headless path, run `claude
  login` once in your own terminal (or set `ANTHROPIC_API_KEY`) and restart
  Life Hub — you should never see the Claude window pop up after that.
- **Codex** — `npx @openai/codex exec --json`, needs `@openai/codex`
  reachable via `npx` and its own separate login/API key configured.

Say "switch to claude" / "switch to codex" (or just describe coding vs.
mobile-app work) to route explicitly; "stop session" returns to Life Hub's
own internal tools.

## Next steps

1. Get the exact names of the fridge/cleaning/workday apps and check what
   each one actually supports for outside access (API, CSV/Sheets export,
   IFTTT, Tasker). This is the real gate on real integration — worth doing
   before building any adapter.
2. Depending on what's available: either a scheduled import job (if an app
   exports data somewhere reachable) or keep manual entry for that source.
3. A local dashboard (same stdlib-`http.server` pattern as HomeMind, no new
   dependency) for viewing the briefing on a phone, and eventually a phone-
   reachable version of chat itself over Tailscale.
4. Conversation memory across sessions (today's chat history is in-memory
   only, per run) — a lightweight persisted transcript, once the core
   experience feels right.
5. A second provider (local Ollama, already set up on this machine for
   HomeMind, or Claude) for private/offline/cheap fallback, using the same
   `AIProvider` protocol.

## Design notes

- SQLite database at `data/lifehub.db`, gitignored (personal data, not
  checked in).
- Three tables today: `fridge_items`, `cleaning_tasks`, `work_items`. Kept
  intentionally simple and separate rather than one generic "events" table,
  since each domain has different fields (expiry vs. recurrence vs. due
  date) and simple domain-specific tables are easier to extend correctly
  later than a premature generic schema.
- No smart-home device control in v0. This only aggregates and reasons over
  information; it doesn't act on anything (no locks, thermostats, etc.) until
  that's explicitly asked for and scoped separately.
