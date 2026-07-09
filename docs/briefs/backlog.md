# Brief: aslan backlog — deferred ideas, directions, and flags

**Status:** deferred (captured 2026-07-09). No work planned yet. Each entry is
self-contained so it can be picked up on its own.

Surfaced while building the resolvers / delete / edit / goal / read-back work.
The one item NOT here — name-based `--assignee`/`--project` resolution — was
judged the most immediately useful and built out in the same session.

---

## Directions (larger arcs)

### Batch / bulk operations
`digest` makes one API call per task, and building a task tree is N separate
CLI invocations. Asana has a `POST /batch` endpoint. A bulk mode (e.g.
`create-tree` from a small JSON/spec, and a batched `digest`) would cut latency
and rate-limit exposure. Sketch: a `--batch` path in `call`, or a dedicated
`tree` command taking a parent + list of subtasks.

### Section support
Tasks in project boards live in sections; there's no create-into-section or
move-to-section. Only matters if the client works with project boards rather
than bare My-Tasks items. Asana: `POST /sections/{gid}/addTask`.

### Events-based change tracking
`digest` is explicitly a subset of the Inbox (Asana exposes no Inbox API). The
`/events` sync-token API could give genuine "what changed since" tracking if
inbox-like behavior is ever wanted. Bigger lift; only if the need is real.

---

## Ideas (small, cheap)

### `--limit` / `--count` on typeahead commands
`search`/`projects`/`users` query mode caps at 20 results with no signal. A
flag to raise the cap would help broad lookups. (Help now says "top 20".)

### `task --full`
Fold subtasks + comments into the single `task` view behind a flag, instead of
`task` + `subtasks` + `comments` being three calls.

### `--json` / `--dry-run` on the older write commands
`done`/`reopen`/`comment`/`due` predate this work and lack `--json` and
`--dry-run`, unlike `create`/`set`/`delete`. A client standardizing on
`--json --dry-run` trips on exactly those four. Add for uniformity.

### `set` confirm-guard (maybe)
Only `delete` has `--yes`. `set` can reassign or clear fields — the other
consequential write. Probably fine without a guard, but noted.

---

## Flags (awareness, not necessarily work)

### Rate-limit / 429 handling
`call()` doesn't back off or retry on HTTP 429. At scale (large `digest`, or an
agent looping) this hard-exits instead of retrying. Add retry-with-backoff on
429 if heavy use materializes.

### Typeahead eventual consistency
`search` lagged behind both creates and deletes during smoke testing — an agent
that searches right after a write can get stale results. Reads by gid are
consistent; search is not. Callers should key off gids from write responses,
not re-search.

### No automated real-API check
58 unit tests all mock the API, so they can't catch Asana contract drift — the
custom-field-attach constraint was invisible to every test and dry-run; only the
live smoke found it. The smoke is a manual script. Consider a real-API smoke
against a throwaway task (self-cleaning) wired into a make target or CI.

### Token re-resolution per invocation
Each CLI run re-resolves the PAT via `$ASANA_PAT_CMD` (strongbox/op). Fine
interactively; an agent shelling out hundreds of times pays a secret-manager
call per invocation. Only relevant at high call volume.

### `--goal` resolves workspace/org fields only
Project-local goal fields aren't found by name (documented). Use
`aslan fields <project>` + `--field <gid>:<value>` for those. See also
[custom-field-attach.md](custom-field-attach.md) for the attach constraint.
