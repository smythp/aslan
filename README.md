# aslan 🦁

Agent-first CLI for Asana. Single-file entry point (`aslan.py`, Python 3
stdlib only), run as `aslan` once symlinked onto your PATH. Output is plain
text — one item per line (`<name>  <gid>`), stable and trivial for an agent to
parse; read commands take `--json` for JSON output.

## Auth — providing the token

aslan authenticates with an Asana **Personal Access Token (PAT)**. Create one
in Asana: **Settings → Apps → Developer console → Personal access tokens →
Create new token** (direct link: <https://app.asana.com/0/my-apps>).

Don't paste the raw token into a dotfile or `export` — resolve it from a
secret manager at runtime instead. Two supported ways:

**Command hook (recommended, manager-agnostic).** Point `$ASANA_PAT_CMD` at
any command that prints the token to stdout; aslan runs it fresh each call:

```sh
export ASANA_PAT_CMD="op read op://Private/Asana/token"        # 1Password
export ASANA_PAT_CMD="pass show asana/pat"                     # pass
export ASANA_PAT_CMD="vault kv get -field=token secret/asana"  # Vault
```

**Injected env var.** Let your manager populate `$ASANA_PAT` at exec time —
e.g. with 1Password, keep a *reference* (not the secret) in an env file and
run under `op run`:

```sh
# asana.env — holds a secret reference, not the token
ASANA_PAT=op://Private/Asana/token
```
```sh
op run --env-file=asana.env -- aslan whoami
```

Resolution order: `$ASANA_PAT` first, then `$ASANA_PAT_CMD`. The token is
never written to disk by aslan.

Remember that plain-text tokens on the filesystem are bad for your health.

## Install

```sh
ln -sfn "$(pwd)/aslan.py" ~/.local/bin/aslan
aslan whoami
```

## Configure

Set your workspace once in your shell (required for `my-tasks`, `search`,
`digest`, workspace-wide `tags`, and resolving a tag name). It's a global flag
too — `--workspace <gid>` before the subcommand:

```sh
export ASANA_WORKSPACE=<your-workspace-gid>
```

| Var                | Default | Meaning                                                        |
|--------------------|---------|----------------------------------------------------------------|
| `ASANA_PAT`        | (unset) | token; populate securely at runtime (see Auth)                 |
| `ASANA_PAT_CMD`    | (unset) | command that prints the token to stdout, used if `ASANA_PAT` is unset |
| `ASANA_WORKSPACE`  | (unset) | workspace gid; required for `my-tasks` / `search` / `digest` / workspace tags |
| `ASANA_USER`       | `me`    | task owner for `my-tasks` / `digest`                           |
| `ASANA_GOAL_FIELD` | (unset) | custom-field name surfaced inline by `my-tasks` / `task`; off if unset |

## Usage

```sh
aslan whoami                      # token owner (name, gid, email)
aslan my-tasks                    # tasks assigned to me
aslan my-tasks --open             # incomplete only
aslan task <gid>                  # one task's detail (+ collaborators)
aslan create "name"               # create a top-level task (unassigned)
aslan create "name" --assignee me --due 2026-07-15   # assign + due date
aslan create "name" --parent <gid>                   # create as a subtask
aslan subtask <parent-gid> "name" # create a subtask under a parent
aslan create "name" --dry-run     # print the request body, send nothing
aslan create "name" --notes "<body><h2>Hi</h2></body>"  # rich-text description
aslan create "name" --field <field-gid>:<value>      # set a custom field
aslan create "name" --goal "Lead the Category"       # set the goal field by name
aslan subtasks <gid>              # list a task's subtasks
aslan set <gid> --name "new" --assignee me --due 2026-07-20   # edit an existing task
aslan set <gid> --assignee ""     # clear a field ("" unassigns; --due "" clears due)
aslan set <gid> --goal "Campaigns"                   # set the goal field on a task
aslan delete <gid> --yes          # delete a task (--yes required; --dry-run to preview)
aslan add-project <gid> <proj>    # add a task to a project
aslan remove-project <gid> <proj> # remove a task from a project
aslan tag <gid> <tag>              # add an existing tag by gid or name
aslan tag <gid> "new tag" --create # create a missing workspace tag, then add it
aslan untag <gid> <tag>            # remove a tag by gid or name
aslan add-collaborator <gid> me "Dana Scully"      # add collaborators (followers)
aslan remove-collaborator <gid> <user> [<user>...] # remove collaborators
aslan done <gid>                  # mark completed (echoes before/after)
aslan reopen <gid>                # mark not completed
aslan comment <gid> "text"        # add a comment (story)
aslan comments <gid>              # read a task's comments (--all for system events)
aslan due <gid> 2026-07-01        # set due date (YYYY-MM-DD)
aslan search "query"              # typeahead task search

# Resolve names to gids (creates need gids for --project/--assignee/--field):
aslan projects                    # list projects (name -> gid); "query" to filter
aslan tags                        # list workspace tags; "query" uses typeahead
aslan tags --task <gid>           # list one task's tags (no workspace needed)
aslan users "patrick"             # find users (name -> gid, email)
aslan fields                      # workspace custom fields + enum options (+ gids)
aslan fields <project-gid>        # custom fields attached to a project

aslan digest                      # recent activity on your assigned tasks (Inbox subset)
aslan digest --days 2             # tighter look-back window
aslan digest --comments-only      # human comments only, skip system events
aslan digest --all                # include completed tasks too
```

These write commands (`create`, `subtask`, `set`, `delete`, `add-project`,
`remove-project`, `tag`, `untag`, `add-collaborator`, `remove-collaborator`)
take `--dry-run` to print what they would send without touching Asana.
`--dry-run` is fully offline (no network) except when it has to resolve a name
to a gid — `--goal` reads the field definitions, and a user or tag name costs
resolution reads. Those are reads; a dry-run never writes. Normally the preview
is the exact final request. The exception is `tag NAME --create --dry-run` when
the name is missing: Asana has not allocated a gid yet, so the preview shows the
exact tag-creation request followed by a dependent `addTag` request whose tag is
`<gid returned by operation 1>`.

## Tests

Stdlib `unittest`, no network or token needed:

```sh
python3 -m unittest discover -s tests
```

## Notes

- Asana tasks carry no built-in status field beyond the `completed` checkbox,
  so intermediate status (e.g. "in progress") is usually tracked in comments.
- `create` makes a top-level task in `$ASANA_WORKSPACE` (or the subtask
  endpoint when `--parent` is given); `subtask` is the ergonomic front door for
  the same subtask path. Both default to **unassigned** — pass `--assignee me`
  (or a user gid) to assign. `--dry-run` prints the request body and sends
  nothing, so an agent can preview a write before committing to it.
- `--field <field-gid>:<value>` sets a custom field by raw gid. For **enum**
  fields the value must be the enum-option gid, not the visible label — run
  `aslan fields` to list fields and their option gids.
- `--goal "value"` is the friendly path for the field named by
  `$ASANA_GOAL_FIELD`: it resolves the field by name (exact match wins over
  substring) and, for enum/`multi_enum` fields, matches your value to an option
  **name** (exact, then case-insensitive substring), erroring with the list of
  valid options if there's no unique match. `date` and `number` goal fields get
  the right JSON shape; `text` fields take the raw string; an empty value is an
  error. Works on `create`, `subtask`, and `set`, and needs a workspace.
  It resolves **workspace/org-shared** custom fields only — a project-local goal
  field won't be found by name; use `aslan fields <project>` to get its gid and
  set it with `--field <gid>:<value>`.
- **Attaching vs. updating a custom field:** Asana lets you *update* a custom
  field a task already carries, but the API won't *attach* a workspace field to
  a task that lacks it. So `--goal`/`--field` work when the task already has the
  field (e.g. mirroring status on tasks the sheet already tagged), but setting a
  goal on a brand-new bare task returns HTTP 400 ("is not on given object");
  aslan turns that into a hint. Attach the field once in the Asana UI (or via a
  project that includes it), then aslan can set it. `create`/`subtask` succeed
  regardless — only the custom-field write is subject to this.
- `set` edits an existing task in one PUT. It uses presence, not truthiness, so
  you can explicitly clear: `--assignee ""` unassigns, `--due ""` clears the due
  date, `--notes ""` empties the description. `--name` can't be empty.
- `--notes` takes one value in either shape, so a caller never has to pick a
  flag. Plain text is escaped and sent as rich text — it lands byte-identical
  (only CRLF collapses to LF). A value wrapped in a single `<body>...</body>`
  element is treated as markup you own, so links, lists, and emphasis render.
  Works on `create`, `subtask`, and `set`; `--notes ""` still empties it.
- Asana's rich-text subset is small, and it rejects everything else with a bare
  "XML is invalid" that never names the tag — so aslan checks locally and does,
  before anything is sent. Supported: `<h1>`–`<h3>`, `<strong>`/`<b>`,
  `<em>`/`<i>`, `<u>`, `<s>`, `<code>`, `<pre>`, `<blockquote>`,
  `<ul>`/`<ol>`/`<li>`, `<a>`, `<hr>`, `<span>`, `<table>`/`<tr>`/`<td>`.
  Mis-nested, unclosed, and orphaned tags are caught too, since Asana answers
  those with the same opaque error.
- aslan validates markup but never rewrites it — what you pass is what Asana
  gets, byte for byte, including whitespace, entities and void-tag spelling.
  Anything it can't pass through safely is an error naming the fix, never a
  silent edit: comments, CDATA, processing instructions, `<!DOCTYPE>`,
  duplicate or valueless attributes, and a bare `<` in text are all rejected,
  because Asana rejects them too. A bare `&` is fine — Asana escapes it itself.
- The check is a fast local filter for the mistakes callers actually make, not
  a full XML validator. It's built on stdlib `HTMLParser`, which quietly repairs
  some malformed syntax (`</b bogus>`, unquoted attribute values), so a few
  exotic shapes still reach Asana and come back with its own error. Matching XML
  exactly would mean writing a parser, which is more than a task CLI should own.
- In particular `<p>` and `<br>` are rejected, not converted: Asana has no
  paragraph tag (a paragraph is a literal blank line), and it inserts its own
  breaks around headings, lists and quotes — and not uniformly, a list is
  indented with no break before it while a heading breaks on both sides. So
  converting `<p>` correctly would mean modelling Asana's renderer. That's a
  document converter, not an Asana client.
- `task --json` returns `html_notes` alongside `notes`, so a description can be
  read back in the shape `--notes` writes it.
- `--html-notes` still works as a deprecated alias for `--notes` so existing
  scripts keep running. It's kept off `--help` — a caller reading the help
  should see one way to write a description — and passing both flags is an
  error rather than a silent pick. It warns on stderr, leaving stdout clean for
  `--json`.
- `delete` refuses to run without `--yes` (the task moves to Asana's trash).
- `add-collaborator` / `remove-collaborator` manage a task's collaborators —
  what the API calls **followers** (`POST /tasks/{gid}/addFollowers`, and
  `removeFollowers`). Take one or more users per call, each a gid, `me`, or a
  name resolved the same way `--assignee` is (exact match wins over substring;
  ambiguous names error with the candidates). Resolution happens before the
  request, so `--dry-run` shows the exact gids that would be sent. A blank user
  is refused locally rather than sent as an empty lookup. `task <gid>` lists a
  task's collaborators, so the round trip is `add-collaborator` then `task`.
- Tags are workspace-wide shared metadata. `tags` lists them, accepts a name
  query through Asana typeahead, or lists a task's tags with `--task`. `tag` and
  `untag` accept a numeric gid without lookup; names resolve case-insensitively,
  with an exact match preferred over a lone fuzzy result. Multiple candidates
  are an error with their names and gids. Names that differ only by case are
  deliberately ambiguous, so pass a gid to choose between them.
- Creating a tag is explicit: `tag TASK NAME --create`. Automatic creation would
  be surprising because the new label is visible across the workspace. On a
  typeahead miss, aslan exhaustively lists workspace tags before creating, so a
  non-exhaustive typeahead result does not cause a duplicate. Asana offers no
  atomic resolve-or-create operation, so two concurrent creators can still race
  and produce duplicate tags. aslan checks task access before it creates shared
  metadata, then attaches the returned gid with `addTag`.
- `task` keeps its original seven summary lines, then shows collaborators,
  direct project memberships paired with their sections, tags, and finally
  notes. Its JSON form passes through the raw `projects`, `memberships`, and
  `tags` arrays. The expanded task read needs `tasks:read`; tag reads need
  `tags:read`; complete project/section topology also needs `projects:read` and
  `project_sections:read`. Tag creation needs `tags:write`, while `tag`/`untag`
  task mutations need `tasks:write`. aslan does not infer membership from a
  permalink or fall back to incomplete topology when those scopes are absent.
- `projects`, `tags`, `users`, and `fields` exist so an agent can resolve human
  names to the gids that writes need for projects, tags, assignees, and fields.
- `my-tasks` surfaces the custom field named by `ASANA_GOAL_FIELD` inline when
  the task has one.
- `digest` aggregates the activity feed of each task assigned to you into one
  recent-activity view. It is deliberately **not** the Asana Inbox — Asana's
  API exposes no notifications/Inbox endpoint, so `digest` can't see tasks you
  only *follow*, @mentions on tasks you aren't assigned, project messages, or
  read/unread state. It makes one API call per task, so it's scoped to open
  tasks and a look-back window (`--days`, default 7).
