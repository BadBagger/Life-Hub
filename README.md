# Life Hub

A local, personal "life AI" — one place that knows what's in the fridge, what
cleaning is due, and what's on the work calendar, so it can answer questions
and give a daily briefing across all of it. Deliberately separate from
HomeMind/Smithware (that's a B2B lead-gen tool with its own business-specific
safety rules that don't belong here).

## Status

**v0 — manual-entry MVP.** No integration with any Android app yet. We don't
yet know whether the fridge-tracking, cleaning-tracking, or workday-planner
apps expose any data outside themselves (API, export, IFTTT/Tasker support).
Until that's confirmed, this tracks the same information locally via a small
CLI, so it's useful today and gives the AI something real to reason over. When
we know what those apps actually support, we add adapters that import into
the same tables instead of manual entry — the data model shouldn't need to
change much.

## Why local-first

Same reasoning as HomeMind: a small Python service, SQLite for storage, no
cloud account, no dependency on a hosting provider. Runs on your PC to start;
the dashboard can be made phone-reachable over Tailscale later, the same way
HomeMind's `/usage` page is (see that repo's `docs/OPERATOR_DASHBOARD.md` for
the pattern — bind to one specific Tailscale IP, never `0.0.0.0`).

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

`briefing` is the actual point of this: one command that pulls food expiring
soon, cleaning that's overdue, and work items due soon into a single plain-
English summary — the seed of "ask it what needs attention today" instead of
checking three apps separately.

## Next steps

1. Get the exact names of the fridge/cleaning/workday apps and check what
   each one actually supports for outside access (API, CSV/Sheets export,
   IFTTT, Tasker). This is the real gate on real integration — worth doing
   before building any adapter.
2. Depending on what's available: either a scheduled import job (if an app
   exports data somewhere reachable) or keep manual entry for that source.
3. A local dashboard (same stdlib-`http.server` pattern as HomeMind, no new
   dependency) for viewing the briefing on a phone.
4. A natural-language layer on top (local Ollama model, already set up on
   this machine for HomeMind, or an API-based assistant) so you can ask
   things like "what's expiring this week" instead of running CLI commands.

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
