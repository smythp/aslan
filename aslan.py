#!/usr/bin/env python3
"""aslan — agent-first CLI for Asana via a Personal Access Token.

Auth: an Asana PAT, resolved once at runtime, in order:
  1. $ASANA_PAT  (populate it securely, e.g. via `op run`)
  2. $ASANA_PAT_CMD — a command that prints the token to stdout
     (e.g. `op read op://Private/Asana/token`)

Scope: set $ASANA_WORKSPACE to your workspace gid (required for commands
that list or search across a workspace). "me" is the token owner
(override: $ASANA_USER).

Output is plain text, one item per line ("<name>  <gid>"), stable and easy
for an agent to parse. Pass --json on read commands for JSON output.
"""
import argparse
import datetime
import json
import os
import shlex
import socket
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "https://app.asana.com/api/1.0"
DEFAULT_WORKSPACE = os.environ.get("ASANA_WORKSPACE")  # required for my-tasks / search
ME = os.environ.get("ASANA_USER", "me")
GOAL_FIELD_HINT = os.environ.get("ASANA_GOAL_FIELD", "")  # set to a field name to surface it inline

_TOKEN = None


def token():
    global _TOKEN
    if _TOKEN:
        return _TOKEN
    tok = os.environ.get("ASANA_PAT")
    if not tok:
        cmd = os.environ.get("ASANA_PAT_CMD")
        if not cmd or not cmd.strip():
            sys.exit(
                "error: no token. Provide an Asana PAT from a secret manager — "
                "set $ASANA_PAT_CMD to a command that prints it "
                "(e.g. 'op read op://Private/Asana/token'), or populate "
                "$ASANA_PAT at runtime (e.g. `op run`)."
            )
        try:
            argv = shlex.split(cmd)
        except ValueError as e:
            sys.exit(f"error: $ASANA_PAT_CMD is not a valid command line: {e}")
        if not argv:
            sys.exit("error: $ASANA_PAT_CMD parsed to an empty command.")
        try:
            r = subprocess.run(
                argv, capture_output=True, text=True, check=True,
            )
            tok = r.stdout
        except FileNotFoundError:
            # Show only the program, never the full command (may embed secrets).
            sys.exit(f"error: $ASANA_PAT_CMD program not found: {argv[0]!r}")
        except subprocess.CalledProcessError as e:
            sys.exit("error: $ASANA_PAT_CMD failed:\n"
                     + (e.stderr or "").strip())
    _TOKEN = tok.strip()
    if not _TOKEN:
        sys.exit("error: resolved an empty token.")
    return _TOKEN


def call(method, path, params=None, body=None, soft=False):
    # soft=True: return None on any HTTP/network error instead of exiting, so
    # per-item loops (e.g. digest) can skip a bad item and keep going.
    url = API + path
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    data = json.dumps({"data": body}).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token())
    req.add_header("Accept", "application/json")
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        if soft:
            return None
        body = e.read().decode(errors="replace")
        sys.exit(f"error: HTTP {e.code} on {method} {path}\n{body}")
    except (urllib.error.URLError, TimeoutError, socket.timeout) as e:
        if soft:
            return None
        reason = getattr(e, "reason", e)
        sys.exit(f"error: network failure: {reason}")
    except ValueError as e:
        # non-JSON / empty body on an HTTP 200
        if soft:
            return None
        sys.exit(f"error: bad response on {method} {path}: {e}")


def _paged(path, params, soft=False):
    # Follow Asana's next_page cursor so listings don't silently cap at 100.
    # soft=True propagates call()'s soft mode: returns None if the first page
    # fails, else the pages collected so far. The seen-offset guard stops a
    # misbehaving cursor from looping forever.
    params = dict(params)
    params.setdefault("limit", 100)
    out, seen = [], set()
    while True:
        resp = call("GET", path, params, soft=soft)
        if resp is None:
            return out or None
        out.extend(resp.get("data") or [])
        off = (resp.get("next_page") or {}).get("offset")
        if not off or off in seen:
            return out
        seen.add(off)
        params["offset"] = off


def require_workspace(a):
    if not a.workspace:
        sys.exit("error: no workspace — set $ASANA_WORKSPACE, or pass "
                 "--workspace <gid> before the subcommand.")


def _parse_date(s):
    # strptime is strict: rejects 20260701, ISO week-dates, etc.
    try:
        return datetime.datetime.strptime(s, "%Y-%m-%d").date().isoformat()
    except ValueError:
        sys.exit("error: date must be YYYY-MM-DD")


def _custom_fields(pairs):
    # Parse repeated --field <gid>:<value> into Asana's {gid: value} map.
    # partition on the FIRST colon so text values may themselves contain colons.
    # For enum fields the value must be the enum-option gid, not its label.
    out = {}
    for p in pairs or []:
        gid, sep, val = p.partition(":")
        if not sep or not gid.strip():
            sys.exit(f"error: --field must be <field_gid>:<value>, got {p!r}")
        out[gid.strip()] = val
    return out


def goal_of(task):
    for cf in task.get("custom_fields") or []:
        if GOAL_FIELD_HINT and GOAL_FIELD_HINT.lower() in (cf.get("name") or "").lower():
            return cf.get("display_value") or ""
    return ""


def cmd_whoami(a):
    d = call("GET", "/users/me", {"opt_fields": "name,email"})["data"]
    if a.json:
        print(json.dumps(d, indent=2))
        return
    print(f"{d.get('name','?')}  {d['gid']}  {d.get('email','')}")


def cmd_my_tasks(a):
    require_workspace(a)
    params = {
        "assignee": ME,
        "workspace": a.workspace,
        "opt_fields": "name,completed,due_on,custom_fields.name,custom_fields.display_value",
        "limit": 100,
    }
    if a.open:
        params["completed_since"] = "now"
    data = _paged("/tasks", params)
    if a.json:
        print(json.dumps(data, indent=2))
        return
    if not data:
        print("(no tasks)")
        return
    for t in data:
        mark = "[x]" if t.get("completed") else "[ ]"
        goal = goal_of(t)
        due = f"  due {t['due_on']}" if t.get("due_on") else ""
        tail = f"  ({goal})" if goal else ""
        print(f"{mark} {t.get('name','')}  {t['gid']}{due}{tail}")


def cmd_task(a):
    fields = ("name,completed,due_on,notes,assignee.name,"
              "custom_fields.name,custom_fields.display_value,permalink_url")
    d = call("GET", f"/tasks/{a.gid}", {"opt_fields": fields})["data"]
    if a.json:
        print(json.dumps(d, indent=2))
        return
    print(f"name:      {d.get('name','')}")
    print(f"gid:       {d['gid']}")
    print(f"completed: {d.get('completed')}")
    print(f"due:       {d.get('due_on') or '-'}")
    print(f"assignee:  {(d.get('assignee') or {}).get('name','-')}")
    print(f"goal:      {goal_of(d) or '-'}")
    print(f"url:       {d.get('permalink_url','')}")
    if d.get("notes"):
        print("notes:")
        print("  " + d["notes"].replace("\n", "\n  "))


def _name(gid):
    return call("GET", f"/tasks/{gid}", {"opt_fields": "name,completed"})["data"]


def cmd_done(a):
    before = _name(a.gid)
    print(f"before: [{'x' if before.get('completed') else ' '}] {before.get('name','')}  {a.gid}")
    call("PUT", f"/tasks/{a.gid}", body={"completed": True})
    print(f"after:  [x] {before.get('name','')}  {a.gid}  (completed)")


def cmd_reopen(a):
    before = _name(a.gid)
    print(f"before: [{'x' if before.get('completed') else ' '}] {before.get('name','')}  {a.gid}")
    call("PUT", f"/tasks/{a.gid}", body={"completed": False})
    print(f"after:  [ ] {before.get('name','')}  {a.gid}  (reopened)")


def cmd_comment(a):
    t = _name(a.gid)
    print(f"task: {t.get('name','')}  {a.gid}")
    s = call("POST", f"/tasks/{a.gid}/stories", body={"text": a.text})["data"]
    print(f"posted comment  {s.get('gid','')}")


def cmd_due(a):
    iso = _parse_date(a.date)
    before = call("GET", f"/tasks/{a.gid}", {"opt_fields": "name,due_on"})["data"]
    print(f"before: {before.get('name','')}  {a.gid}  due {before.get('due_on') or '-'}")
    call("PUT", f"/tasks/{a.gid}", body={"due_on": iso})
    print(f"after:  {before.get('name','')}  {a.gid}  due {iso}")


def _base_body(a):
    # Fields common to a new task and a new subtask. Anything the user didn't
    # set is dropped so we never send a field Asana should treat as absent.
    body = {"name": a.name}
    if a.notes:
        body["notes"] = a.notes
    if a.assignee:
        # Route "me" through ME so $ASANA_USER can retarget it, matching
        # my-tasks/digest; any other value is a user gid passed through.
        body["assignee"] = ME if a.assignee == "me" else a.assignee
    if a.due:
        body["due_on"] = _parse_date(a.due)
    cf = _custom_fields(a.field)
    if cf:
        body["custom_fields"] = cf
    return body


def _clean_parent(raw):
    # Shared by `create --parent` and `subtask` so both reject an empty/blank
    # gid with the same clear local error instead of POSTing to /tasks//subtasks
    # and surfacing an opaque Asana 404.
    parent = (raw or "").strip()
    if not parent:
        sys.exit("error: parent needs a task gid (got an empty value).")
    return parent


def _emit_created(a, path, body):
    if a.dry_run:
        # Keep stdout pure JSON when --json is set so a client can parse the
        # preview; otherwise show a human-friendly commented, indented body.
        if a.json:
            print(json.dumps({"data": body}))
        else:
            print(f"# dry-run: POST {path}")
            print(json.dumps({"data": body}, indent=2))
        return
    d = call("POST", path,
             params={"opt_fields": "name,permalink_url,parent.name"},
             body=body)["data"]
    if a.json:
        print(json.dumps(d, indent=2))
        return
    parent = (d.get("parent") or {}).get("name")
    tail = f"  (subtask of {parent})" if parent else ""
    print(f"created  {d.get('name','')}  {d['gid']}  "
          f"{d.get('permalink_url','')}{tail}")


def cmd_create(a):
    body = _base_body(a)
    if a.parent is not None:
        parent = _clean_parent(a.parent)
        # A subtask inherits its parent's workspace, so --workspace isn't
        # required here; projects can't be set through the subtasks endpoint.
        if a.project:
            sys.exit("error: --parent and --project are mutually exclusive "
                     "(a subtask inherits its parent's project context).")
        _emit_created(a, f"/tasks/{parent}/subtasks", body)
        return
    require_workspace(a)
    body["workspace"] = a.workspace
    if a.project:
        body["projects"] = a.project
    _emit_created(a, "/tasks", body)


def cmd_subtask(a):
    parent = _clean_parent(a.parent)
    _emit_created(a, f"/tasks/{parent}/subtasks", _base_body(a))


def cmd_search(a):
    require_workspace(a)
    params = {"resource_type": "task", "query": a.query,
              "opt_fields": "name", "count": 20}
    data = call("GET", f"/workspaces/{a.workspace}/typeahead", params)["data"]
    if a.json:
        print(json.dumps(data, indent=2))
        return
    if not data:
        print("(no matches)")
        return
    for t in data:
        print(f"{t.get('name','')}  {t['gid']}")


def _cutoff_iso(days):
    dt = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _is_comment(s):
    # Accept both the legacy `type` and the modern `resource_subtype` so the
    # filter survives Asana dropping/renaming either field.
    return s.get("type") == "comment" or s.get("resource_subtype") == "comment_added"


def _story_line(s):
    txt = (s.get("text") or "").replace("\n", " ").strip()
    if len(txt) > 80:
        txt = txt[:77] + "..."
    return txt or (s.get("resource_subtype") or s.get("type") or "")


def cmd_digest(a):
    require_workspace(a)
    # Aggregates the activity feed (/stories) of each task assigned to you.
    # NOT the Asana Inbox: no followed-but-unassigned tasks, no @mentions on
    # tasks you're not assigned, no project messages, no read/unread state.
    # Costs one API call per task, so it's scoped to open tasks + a window.
    params = {"assignee": ME, "workspace": a.workspace, "opt_fields": "name"}
    if not a.all:
        params["completed_since"] = "now"
    tasks = _paged("/tasks", params)
    cutoff = _cutoff_iso(a.days)[:19]  # compare on second precision (ms/Z-safe)
    events, failed = [], 0
    for t in tasks:
        stories = _paged(f"/tasks/{t['gid']}/stories",
                         {"opt_fields": "created_at,created_by.name,type,"
                                        "resource_subtype,text"}, soft=True)
        if stories is None:
            failed += 1
            continue
        for s in stories:
            if (s.get("created_at") or "")[:19] < cutoff:
                continue
            if a.comments_only and not _is_comment(s):
                continue
            events.append((s, t))
    events.sort(key=lambda e: e[0].get("created_at", ""), reverse=True)
    if failed:
        print(f"# warning: {failed} task(s) skipped — /stories fetch failed "
              "(deleted, no access, or rate-limited)", file=sys.stderr)
    if a.json:
        print(json.dumps(
            [{**s, "task": {"gid": t["gid"], "name": t.get("name", "")}}
             for s, t in events], indent=2))
        return
    print(f"# digest: activity on tasks assigned to you (last {a.days}d) — "
          "a SUBSET of your Asana Inbox, not a replacement (no followed tasks, "
          "@mentions elsewhere, or read/unread state)")
    if not events:
        print("(no activity in window)")
        return
    for s, t in events:
        who = (s.get("created_by") or {}).get("name", "?")
        ts = (s.get("created_at") or "")[:16].replace("T", " ")
        print(f"{ts}  {who}  {t.get('name', '')}  {_story_line(s)}  {t['gid']}")


def build_parser():
    p = argparse.ArgumentParser(
        prog="aslan",
        description="Agent-first Asana CLI. "
                    "Reads print '<name>  <gid>', one per line.")
    p.add_argument("--workspace", default=DEFAULT_WORKSPACE,
                   help="workspace gid (env ASANA_WORKSPACE; required for my-tasks/search/digest)")
    sub = p.add_subparsers(dest="cmd", required=True)

    w = sub.add_parser("whoami", help="show the token owner")
    w.add_argument("--json", action="store_true")
    w.set_defaults(fn=cmd_whoami)

    mt = sub.add_parser("my-tasks", help="tasks assigned to me")
    mt.add_argument("--open", action="store_true", help="incomplete tasks only")
    mt.add_argument("--json", action="store_true")
    mt.set_defaults(fn=cmd_my_tasks)

    t = sub.add_parser("task", help="show one task")
    t.add_argument("gid")
    t.add_argument("--json", action="store_true")
    t.set_defaults(fn=cmd_task)

    d = sub.add_parser("done", help="mark a task completed")
    d.add_argument("gid")
    d.set_defaults(fn=cmd_done)

    r = sub.add_parser("reopen", help="mark a task not completed")
    r.add_argument("gid")
    r.set_defaults(fn=cmd_reopen)

    c = sub.add_parser("comment", help="add a comment (story) to a task")
    c.add_argument("gid")
    c.add_argument("text")
    c.set_defaults(fn=cmd_comment)

    du = sub.add_parser("due", help="set a task's due date (YYYY-MM-DD)")
    du.add_argument("gid")
    du.add_argument("date", help="due date, YYYY-MM-DD")
    du.set_defaults(fn=cmd_due)

    cr = sub.add_parser(
        "create",
        help="create a task (top-level, or a subtask with --parent)")
    cr.add_argument("name")
    cr.add_argument("--notes", help="task description/notes")
    cr.add_argument("--assignee",
                    help="assignee gid or 'me' (default: unassigned)")
    cr.add_argument("--due", metavar="YYYY-MM-DD", help="due date")
    cr.add_argument("--project", action="append", metavar="GID",
                    help="add to a project (repeatable); top-level tasks only")
    cr.add_argument("--parent", metavar="GID",
                    help="create as a subtask of this parent task gid")
    cr.add_argument("--field", action="append", metavar="GID:VALUE",
                    help="set a custom field, <field_gid>:<value> (repeatable); "
                         "VALUE is sent as a string (best for text/enum fields; "
                         "for enum fields it's the enum-option gid)")
    cr.add_argument("--dry-run", action="store_true",
                    help="print the request body instead of sending it")
    cr.add_argument("--json", action="store_true")
    cr.set_defaults(fn=cmd_create)

    st = sub.add_parser("subtask", help="create a subtask under a parent task")
    st.add_argument("parent", help="parent task gid")
    st.add_argument("name")
    st.add_argument("--notes", help="task description/notes")
    st.add_argument("--assignee",
                    help="assignee gid or 'me' (default: unassigned)")
    st.add_argument("--due", metavar="YYYY-MM-DD", help="due date")
    st.add_argument("--field", action="append", metavar="GID:VALUE",
                    help="set a custom field, <field_gid>:<value> (repeatable); "
                         "VALUE is sent as a string (best for text/enum fields; "
                         "for enum fields it's the enum-option gid)")
    st.add_argument("--dry-run", action="store_true",
                    help="print the request body instead of sending it")
    st.add_argument("--json", action="store_true")
    st.set_defaults(fn=cmd_subtask)

    s = sub.add_parser("search", help="typeahead task search in the workspace")
    s.add_argument("query")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_search)

    dg = sub.add_parser(
        "digest",
        help="recent activity on tasks assigned to you — a SUBSET of your Asana "
             "Inbox, not a replacement (misses followed tasks, @mentions on "
             "tasks you're not assigned, and read/unread state)")
    dg.add_argument("--days", type=int, default=7,
                    help="look-back window in days (default 7)")
    dg.add_argument("--all", action="store_true",
                    help="include completed tasks too (default: open only)")
    dg.add_argument("--comments-only", action="store_true",
                    help="only human comments, skip system events")
    dg.add_argument("--json", action="store_true")
    dg.set_defaults(fn=cmd_digest)
    return p


def main():
    args = build_parser().parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
