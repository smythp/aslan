# aslan 🦁

Agent-first CLI for Asana. One Python file (`aslan.py`, stdlib only, Python 3.9
or newer), run as `aslan` once it's on your PATH. Output is plain text, one item
per line (`<name>  <gid>`), stable and trivial for an agent or a human to read;
read commands take `--json` for JSON output.

## Quick start

**1. Install.** Clone the repo and symlink the script onto your PATH. On a Mac
that has never run `git` or `python3`, the first command pops a dialog offering
to install the command line developer tools; accept it (or run
`xcode-select --install` first). That also provides the Python aslan needs.

```sh
git clone https://github.com/smythp/aslan.git
cd aslan
mkdir -p ~/.local/bin
ln -sfn "$(pwd)/aslan.py" ~/.local/bin/aslan
```

If `aslan --help` says "command not found", `~/.local/bin` isn't on your PATH
yet. Add this line to `~/.zshrc` (the macOS default shell) or `~/.bashrc`, then
open a new terminal:

```sh
export PATH="$HOME/.local/bin:$PATH"
```

**2. Get a token.** Create an Asana **Personal Access Token (PAT)** at
<https://app.asana.com/0/my-apps>: under Personal access tokens, choose Create
new token. Copy it now; Asana shows it once.

**3. Store the token in your OS keychain** and point aslan at it. Reads don't
prompt while you're logged in, so agents running in your session can call aslan
without anyone at the keyboard. (1Password and other managers work too; see
[Auth](#auth--providing-the-token).)

macOS, using the Keychain through the built-in `security` command:

```sh
security add-generic-password -a "$USER" -s asana-pat -U -w   # prompts for the token
export ASANA_PAT_CMD="security find-generic-password -s asana-pat -w"
```

Linux, using GNOME Keyring or KDE Wallet through `secret-tool` (install it
first: `sudo apt install libsecret-tools` on Debian/Ubuntu, `sudo dnf install
libsecret` on Fedora):

```sh
secret-tool store --label="Asana PAT" service asana-pat        # prompts for the token
export ASANA_PAT_CMD="secret-tool lookup service asana-pat"
```

**4. Check it works, and find your workspace gid:**

```sh
aslan whoami
# Dana Scully  1200000000000001  dana@example.com
# workspaces:
#   Example Inc  1200000000000000
```

**5. Set the workspace and go:**

```sh
export ASANA_WORKSPACE=1200000000000000
aslan my-tasks --open
```

Put the two `export` lines in your shell rc file so they stick.

## Auth — providing the token

aslan authenticates with a PAT and resolves it fresh on every run: `$ASANA_PAT`
first, then the command in `$ASANA_PAT_CMD`. The token is never written to
disk by aslan. Don't paste it into a dotfile or `export` it raw; resolve it from
a secret store instead. Any command that prints the token to stdout will do:

- **OS keychain (recommended).** The macOS `security` and Linux `secret-tool`
  recipes in the quick start. Reads don't prompt while your login keychain is
  unlocked, which it is for the whole of a normal logged-in session, so agents
  running in that session can call aslan without anyone at the keyboard. A cron
  job or a bare SSH session has no unlocked keychain and will prompt or fail.
- **1Password CLI.** Install `op` (`brew install 1password-cli` on macOS, or
  see 1Password's docs), then in the 1Password app turn on **Settings →
  Developer → Integrate with 1Password CLI**. Save the PAT in an item (say
  vault `Private`, item `Asana`, field `token`) and point aslan at it:

  ```sh
  export ASANA_PAT_CMD="op read op://Private/Asana/token"
  ```

  The first `op read` in each terminal window or tab asks you to approve it in
  the 1Password app (Touch ID or your password). On macOS and Linux that
  approval covers every process started from that window, so an agent running
  aslan from a terminal you're sitting at works after one approval. It expires
  after 10 minutes of inactivity, after 12 hours regardless, and whenever the
  1Password app locks. A headless process with nobody there to approve stalls,
  so prefer the keychain route for agents.
- **Other managers.** `pass show asana/pat`,
  `vault kv get -field=token secret/asana`, and so on.
- **Injected env var.** Let your manager populate `$ASANA_PAT` at exec time,
  e.g. with 1Password keep a *reference* (not the secret) in an env file and
  run under `op run`:

  ```sh
  # asana.env — holds a secret reference, not the token
  ASANA_PAT=op://Private/Asana/token
  ```
  ```sh
  op run --env-file=asana.env -- aslan whoami
  ```

`$ASANA_PAT_CMD` is split like a shell command line but run without a shell,
so aslan expands no `$VARS` or globs inside it. Write literal values.

Remember that plain-text tokens on the filesystem are bad for your health.

## Configure

Set your workspace once in your shell. Most commands need it: anything that
lists or searches across the workspace (`my-tasks`, `search`, `digest`,
`projects`, `users`, `tags`, `fields`), creating a top-level task, creating a
tag, and resolving any name to a gid. Only reads and writes on a task you
already have the gid for work without it. `aslan whoami` lists your workspaces.
It's a global flag too: `--workspace <gid>` before the subcommand.

```sh
export ASANA_WORKSPACE=<your-workspace-gid>
```

Environment variables:

- `ASANA_PAT` — the token; populate it securely at runtime (see Auth).
- `ASANA_PAT_CMD` — command that prints the token to stdout; used if
  `ASANA_PAT` is unset.
- `ASANA_WORKSPACE` — workspace gid; see above for which commands need it.
- `ASANA_USER` — what `me` means everywhere (`my-tasks`, `digest`,
  `--assignee me`, `add-collaborator me`); default `me`, the token owner.
- `ASANA_GOAL_FIELD` — name of one custom field to treat as your "goal" field
  (a team OKR or quarter-goal field, say): shown inline by `my-tasks` and
  `task`, and set by option name with `--goal`. Off if unset.

## Usage

```sh
aslan whoami                      # token owner (name, gid, email) + your workspaces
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
aslan create "name" --goal "Q3 launch"               # set the goal field by name
aslan subtasks <gid>              # list a task's subtasks
aslan set <gid> --name "new" --assignee me --due 2026-07-20   # edit an existing task
aslan set <gid> --assignee ""     # clear a field ("" unassigns; --due "" clears due)
aslan set <gid> --goal "Campaigns"                   # set the goal field on a task
aslan delete <gid> --yes          # delete a task (--yes required; --dry-run to preview)
aslan add-project <gid> <project-gid>     # add a task to a project
aslan remove-project <gid> <project-gid>  # remove a task from a project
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

# Resolve names to gids. --assignee, --project, tags, and collaborators accept
# names; --field, --parent, add-project, and remove-project take gids only:
aslan projects                    # list projects (name -> gid); "query" to filter
aslan tags                        # list workspace tags; "query" uses typeahead
aslan tags --task <gid>           # list one task's tags (no workspace needed)
aslan users "dana"                # find users (name -> gid, email)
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
to a gid — `--goal` reads the field definitions, and a user, project, or tag
name costs resolution reads. Those are reads; a dry-run never writes. Normally the preview
is the exact final request. The exception is `tag NAME --create --dry-run` when
the name is missing: Asana has not allocated a gid yet, so the preview shows the
exact tag-creation request followed by a dependent `addTag` request whose tag is
`<gid returned by operation 1>`.

## Tests

Stdlib `unittest`, no network or token needed:

```sh
python3 -m unittest discover -s tests
```

## License

Apache-2.0. See [LICENSE](LICENSE).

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
  field (e.g. updating the goal on a task created in the Asana UI), but setting a
  goal on a brand-new bare task returns HTTP 400 ("is not on given object");
  aslan turns that into a hint. Attach the field once in the Asana UI (or via a
  project that includes it), then aslan can set it. `create`/`subtask` succeed
  regardless — only the custom-field write is subject to this.
- `set` edits an existing task in one PUT. It uses presence, not truthiness, so
  you can explicitly clear: `--assignee ""` unassigns, `--due ""` clears the due
  date, `--notes ""` empties the description. `--name` can't be empty.
- `--notes` sets the description on `create`, `subtask`, and `set`. Plain text
  is sent as-is (aslan escapes it). A value wrapped in a single
  `<body>...</body>` is treated as Asana rich text, so links, lists, and
  emphasis render. aslan checks the markup locally before sending and names the
  offending tag, where Asana itself only answers "XML is invalid". Supported:
  `<h1>`–`<h3>`, `<strong>`/`<b>`, `<em>`/`<i>`, `<u>`, `<s>`, `<code>`,
  `<pre>`, `<blockquote>`, `<ul>`/`<ol>`/`<li>`, `<a>`, `<hr>`, `<span>`,
  `<table>`/`<tr>`/`<td>`. `<p>` and `<br>` are rejected, not converted, and
  the error names the fix (a blank line between paragraphs, a literal newline
  for a break). `task --json` returns `html_notes` so a description
  reads back in the shape it was written; `--html-notes` is a hidden,
  deprecated alias. Full rules and the reasoning behind them:
  [docs/rich-text-notes.md](docs/rich-text-notes.md).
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
- `task` prints seven summary lines, then shows collaborators,
  direct project memberships paired with their sections, tags, and finally
  notes. Its JSON form passes through the raw `projects`, `memberships`, and
  `tags` arrays. A PAT carries your full Asana permissions; if you swap in a
  scoped OAuth token instead, the expanded task read needs `tasks:read`,
  `tags:read`, `projects:read`, and `project_sections:read`, and tag creation
  needs `tags:write`.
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
