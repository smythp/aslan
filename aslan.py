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
import html
import json
import math
import os
import shlex
import socket
import subprocess
import sys
from html.parser import HTMLParser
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


def _error_hint(body):
    # Turn Asana's opaque "is not on given object" 400 into actionable guidance.
    # It fires when you set a custom field on a task that doesn't carry it:
    # Asana updates a field a task already has, but the API won't attach a
    # workspace field to a task that lacks it — that association is made in the
    # UI (or via a project that includes the field), after which aslan can set it.
    if "is not on given object" in body:
        return ("\nhint: that custom field isn't attached to this task yet. "
                "Asana can update a field the task already has, but the API "
                "won't add a workspace field to a task that lacks it — attach it "
                "once in the Asana UI (or via a project that includes the "
                "field), then aslan can set it.")
    return ""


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
        sys.exit(f"error: HTTP {e.code} on {method} {path}\n{body}"
                 + _error_hint(body))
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


def _match_by_name(items, hint):
    # Shared name-matching: exact (case-insensitive, stripped) wins; fall back
    # to substring only when there's no exact hit. Used by the goal display
    # helper and the goal write-field resolver so both pick the same field.
    hint = (hint or "").strip().lower()
    if not hint:
        return []
    exact = [i for i in items if (i.get("name") or "").strip().lower() == hint]
    return exact or [i for i in items
                     if hint in (i.get("name") or "").strip().lower()]


def goal_of(task):
    matches = _match_by_name(task.get("custom_fields") or [], GOAL_FIELD_HINT)
    return (matches[0].get("display_value") or "") if matches else ""


def cmd_whoami(a):
    d = call("GET", "/users/me",
             {"opt_fields": "name,email,workspaces.name"})["data"]
    if a.json:
        print(json.dumps(d, indent=2))
        return
    print(f"{d.get('name','?')}  {d['gid']}  {d.get('email','')}")
    # The workspace gid is the one setup value the Asana UI never shows, and
    # $ASANA_WORKSPACE needs it. Appended as a block, in the same shape as
    # `task`'s collaborators/projects/tags, so the first line keeps its shape
    # for anything already parsing it.
    if d.get("workspaces"):
        print("workspaces:")
        for ws in d["workspaces"]:
            print(f"  {ws.get('name','')}  {ws['gid']}")


def cmd_my_tasks(a):
    require_workspace(a)
    params = {
        "assignee": me_user(),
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
    # html_notes rides along so a client can read a description back in the same
    # shape `--notes` writes it. Without it an agent editing a rich-text
    # description would fetch the flattened plain text and re-post it, silently
    # dropping the markup. The human view stays plain; --json carries both.
    fields = ("name,completed,due_on,notes,html_notes,assignee.name,"
              "followers.name,"
              "custom_fields.name,custom_fields.display_value,permalink_url,"
              "projects.name,memberships.project.name,"
              "memberships.section.name,tags.name")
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
    # Appended after the aligned single-line fields, and only when non-empty, so
    # the lines an existing caller already parses keep their order and shape.
    # A block (like notes) rather than a padded label: "collaborators:" is wider
    # than the 11-column label gutter the fields above share.
    if d.get("followers"):
        print("collaborators:")
        for f in d["followers"]:
            print(f"  {f.get('name','')}  {f['gid']}")
    if d.get("memberships"):
        print("projects:")
        for membership in d["memberships"]:
            project = membership["project"]
            section = membership.get("section")
            section_text = (f"{section.get('name','')}  {section['gid']}"
                            if section else "-")
            print(f"  {project.get('name','')}  {project['gid']}  "
                  f"section {section_text}")
    if d.get("tags"):
        print("tags:")
        for tag in d["tags"]:
            print(f"  {tag.get('name','')}  {tag['gid']}")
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


# Asana's description is a rich-text field: it takes a <body>-wrapped subset of
# HTML and derives the plain `notes` from it. The subset below was measured
# against the live API (2026-08-10), not taken from the docs. Anything outside
# it comes back as a bare "XML is invalid" that never names the offending tag,
# so aslan checks locally and says which tag it was.
ASANA_TAGS = {"body", "h1", "h2", "h3", "strong", "b", "em", "i", "u", "s",
              "code", "pre", "blockquote", "ul", "ol", "li", "a", "hr", "span",
              "table", "tr", "td"}

# Void in Asana's subset: never pushed on the open-element stack.
_VOID_TAGS = {"hr"}

# Asana rejects a list item outside a list, so the local check has to know the
# ancestry, not just the tag name.
_LIST_PARENTS = {"ul", "ol"}

# Tags callers reach for that Asana doesn't take, each with the specific fix.
# aslan deliberately does NOT rewrite these: <p> and <br> in particular look
# trivial to convert, but Asana inserts its own breaks around headings, lists
# and quotes, so getting the spacing right means modelling its renderer. That
# is a document converter, not an Asana client. Saying what to write instead is
# the part worth owning.
_TAG_ADVICE = {
    "p": "Asana has no <p> — separate paragraphs with a literal blank line",
    "br": "Asana has no <br> — use a literal newline",
    "div": "Asana has no <div> — use literal newlines between blocks",
    "img": "Asana descriptions can't inline an image — attach it to the task",
    "h4": "Asana headings stop at <h3>",
    "h5": "Asana headings stop at <h3>",
    "h6": "Asana headings stop at <h3>",
    "del": "use <s> for strikethrough",
    "strike": "use <s> for strikethrough",
}


class _AsanaRichText(HTMLParser):
    """Decide whether Asana will accept a caller's markup. Emits nothing.

    aslan hands the markup to Asana byte for byte, so this class only inspects.
    An earlier version re-emitted a normalised document, which meant quietly
    changing content the caller owns — and quietly dropping the constructs it
    had no handler for. Asana rejects everything outside its subset with a bare
    "XML is invalid" that never names the offender, so the check has to be local
    to be worth anything; it does not have to rewrite to be local.

    Deliberately a filter, not a full XML validator. HTMLParser is lenient where
    XML isn't — it repairs `</b bogus>` and unquoted attribute values — so some
    malformed input still reaches Asana and earns its error. Closing that gap
    means writing an XML parser, and xml.etree can't stand in: it is stricter
    than Asana, rejecting a bare <hr> and undefined entities that Asana accepts,
    which would turn missed catches into false rejections. A missed catch costs
    one opaque error; a false rejection makes valid markup unsendable.
    """

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.bad = []      # tags outside Asana's subset
        self.errors = []   # structural problems, already phrased for the user
        self.open = []     # open elements, innermost last
        self._dropped = []  # rejected opens, so their closes don't cascade
        self._bodies = 0    # Asana allows exactly one <body>

    def _misplaced(self, tag):
        # Say which close was expected, so the fix is obvious; if the tag was
        # never opened at all, say that instead of implying a nesting slip.
        if tag not in self.open:
            return f"</{tag}> with no matching <{tag}>"
        return (f"</{tag}> where </{self.open[-1]}> was expected "
                f"(tags must nest)")

    def _reject(self, tag, close):
        # Remember a rejected open tag so its matching close doesn't also report
        # a nesting error: one problem should produce one complaint.
        if not close and tag not in _VOID_TAGS:
            self._dropped.append(tag)

    def handle_starttag(self, tag, attrs, close=False):
        if tag not in ASANA_TAGS:
            self.bad.append(tag)
            self._reject(tag, close)
            return
        if tag == "li" and not _LIST_PARENTS.intersection(self.open):
            self.errors.append("<li> outside a <ul> or <ol>")
            self._reject(tag, close)
            return
        if tag == "body":
            self._bodies += 1
            if self._bodies > 1:
                self.errors.append("more than one <body> — Asana rich text is "
                                   "a single <body>...</body> element")
                self._reject(tag, close)
                return
        seen = set()
        for name, value in attrs:
            if value is None:
                self.errors.append(f'valueless attribute {name} on <{tag}> — '
                                   f'XML needs {name}="..."')
            if name in seen:
                self.errors.append(f"duplicate {name} attribute on <{tag}> — "
                                   f"keep only one")
            seen.add(name)
        if not close and tag not in _VOID_TAGS:
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs, close=True)

    def handle_endtag(self, tag):
        if tag in self._dropped:
            self._dropped.remove(tag)  # its open was already reported
            return
        if tag in _VOID_TAGS:
            return
        if tag not in ASANA_TAGS:
            # Only reachable when the closing tag has no opening tag; an opened
            # one is recorded in _dropped above.
            self.bad.append(tag)
            return
        if not self.open or self.open[-1] != tag:
            self.errors.append(self._misplaced(tag))
            return
        self.open.pop()

    def handle_data(self, data):
        # A bare < is invalid XML to Asana and comes back as an opaque parse
        # error. A bare & is fine — Asana escapes it itself — so don't complain
        # about one. HTMLParser hands us a lone "<" as its own data chunk.
        if "<" in data:
            self.errors.append("a bare < in the text — write &lt; instead")

    def _no_passthrough(self, kind, fix):
        self.errors.append(f"{kind} isn't valid in Asana rich text ({fix})")

    def handle_comment(self, data):
        # Asana rejects comments, PIs, declarations and CDATA alike, each with
        # an opaque parse error. They arrive on four separate callbacks, so all
        # four have to be answered or the construct reaches the API unchecked.
        self._no_passthrough("an HTML comment", "remove it")

    def handle_decl(self, decl):
        self._no_passthrough(f"a <!{decl.split()[0]}> declaration",
                             "send only the <body> element")

    def handle_pi(self, data):
        self._no_passthrough("a processing instruction", "remove it")

    def unknown_decl(self, data):
        kind = "a CDATA section" if data.startswith("CDATA[") else "a <![...]>"
        self._no_passthrough(kind, "escape the text as &lt; and &amp; instead")


def _xml_escape(text):
    return html.escape(text, quote=False)


def _legacy_notes(a):
    # --html-notes was the original name for the rich-text field before --notes
    # learned to take either shape. It still works so existing scripts keep
    # running, but it's off the help pages: a caller reading --help should see
    # one way to write a description, not two. Passing both is a caller that
    # doesn't know which body it's sending, so that's an error rather than a
    # silent pick.
    legacy = getattr(a, "html_notes", None)
    if legacy is None:
        return
    if a.notes is not None:
        sys.exit("error: --notes and --html-notes set the same field. Pass "
                 "just --notes, which takes plain text or Asana rich text.")
    print("note: --html-notes is a deprecated alias for --notes, which now "
          "takes plain text or Asana rich text.", file=sys.stderr)
    a.notes = legacy


def _notes_html(text):
    # One description input, two shapes. A <body>-wrapped value is markup the
    # caller owns; anything else is plain text, escaped and wrapped so it lands
    # unchanged (verified byte-identical against the live API, except that CRLF
    # is normalised to LF). Callers never have to pick a flag.
    stripped = text.strip()
    if not stripped.startswith("<body>"):
        # Asana wants a bare lowercase <body>; it rejects <body >, <BODY> and
        # <body class="x"> alike. Someone who wrote one of those meant markup,
        # so say what's wrong instead of silently escaping it into literal text.
        # Match only a real body TAG, so plain prose like "<bodyguard>" stays
        # plain text instead of being mistaken for a broken wrapper.
        if (stripped[:5].lower() == "<body"
                and (len(stripped) == 5 or stripped[5] in "> \t\r\n/")):
            sys.exit("error: --notes must open with a bare lowercase <body> — "
                     "Asana rejects attributes, spaces, or capitals in the "
                     "wrapper tag.")
        if stripped.lower().endswith("</body>"):
            # Markup with a prolog: a comment, <!DOCTYPE> or PI before the
            # wrapper. Escaping it into literal text would silently change what
            # the caller meant, and Asana rejects it anyway (html_lacks_body).
            sys.exit("error: --notes must be the <body> element alone — Asana "
                     "rejects anything before it, including comments, "
                     "<!DOCTYPE> and processing instructions.")
        return f"<body>{_xml_escape(text)}</body>"
    if not stripped.endswith("</body>"):
        if stripped.lower().endswith("</body>"):
            sys.exit("error: --notes must close with a lowercase </body>.")
        if "</body>" in stripped:
            sys.exit("error: --notes has content after </body>. Asana rich "
                     "text must be a single <body>...</body> element.")
        sys.exit("error: --notes opens with <body> but never closes it. Asana "
                 "rich text must be a single <body>...</body> element.")
    p = _AsanaRichText()
    p.feed(text)
    p.close()
    # Report the first structural problem only. The ones after it are almost
    # always consequences of the first, and a caller acting on a cascade fixes
    # the wrong thing.
    problems = p.errors[:1]
    if p.bad:
        # Lead with the specific fix for the tags callers actually reach for;
        # fall back to the allowlist for anything else.
        for tag in dict.fromkeys(p.bad):
            advice = _TAG_ADVICE.get(tag)
            problems.append(f"<{tag}> isn't supported ({advice})" if advice
                            else f"<{tag}> isn't supported")
        if any(t not in _TAG_ADVICE for t in p.bad):
            problems.append("supported tags: "
                            + ", ".join(f"<{t}>" for t
                                        in sorted(ASANA_TAGS - {"body"})))
    if problems:
        sys.exit("error: --notes isn't valid Asana rich text — "
                 + "; ".join(problems) + ".")
    # Verbatim: the caller's markup is the caller's, and normalising it here is
    # how the earlier version came to drop content it had no handler for.
    return text


def _base_body(a):
    # Fields common to a new task and a new subtask. Anything the user didn't
    # set is dropped so we never send a field Asana should treat as absent.
    # Notes use presence, not truthiness, so --notes "" means the same empty
    # description here as it does on `set`.
    _legacy_notes(a)
    body = {"name": a.name}
    if a.notes is not None:
        body["html_notes"] = _notes_html(a.notes)
    if a.assignee:
        # "me" (via ME/$ASANA_USER), a gid, or a name resolved by typeahead.
        body["assignee"] = _resolve_user(a.workspace, a.assignee)
    if a.due:
        body["due_on"] = _parse_date(a.due)
    cf = _custom_fields(a.field)
    if cf:
        body["custom_fields"] = cf
    return body


def _ident(raw):
    # argparse `type=` for every identifier the CLI takes. An unset shell
    # variable ("$TASK" expanding to nothing) otherwise builds paths like
    # /tasks//subtasks or sends a padded gid, which Asana answers with an
    # opaque 404 — or which --dry-run previews as if it were fine. Normalising
    # once at the boundary beats guarding each of the thirteen call sites.
    # Not applied to --assignee/--notes/--due, where "" deliberately clears.
    ident = (raw or "").strip()
    if not ident:
        raise argparse.ArgumentTypeError("expected an id, got an empty value")
    return ident


def _workspace_arg(raw):
    # Unlike the other identifiers, a missing workspace is legal — most commands
    # don't need one, and require_workspace() already gives a good error where
    # it matters. So normalise rather than reject: a padded value is stripped,
    # and a blank one (an exported but empty $ASANA_WORKSPACE) becomes None so
    # it fails at the command that needs it, not on every command.
    return (raw or "").strip() or None


def _clean_gid(raw, what):
    # An unset shell variable ("$TASK" with nothing in it) would otherwise build
    # a path like /tasks//addFollowers and surface an opaque Asana 404 — or,
    # under --dry-run, print a malformed preview and exit 0 as if it were fine.
    gid = (raw or "").strip()
    if not gid:
        sys.exit(f"error: {what} needs a task gid (got an empty value).")
    return gid


def _clean_parent(raw):
    return _clean_gid(raw, "parent")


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
    _apply_goal(a, body)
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
        body["projects"] = [_resolve_project(a.workspace, p) for p in a.project]
    _emit_created(a, "/tasks", body)


def cmd_subtask(a):
    parent = _clean_parent(a.parent)
    body = _base_body(a)
    _apply_goal(a, body)
    _emit_created(a, f"/tasks/{parent}/subtasks", body)


def _typeahead(workspace, rtype, query, count=20, opt_fields="name"):
    # Asana's typeahead resolver — the primitive behind name->gid lookups for
    # tasks (search), projects, and users.
    return call("GET", f"/workspaces/{workspace}/typeahead",
                {"resource_type": rtype, "query": query,
                 "opt_fields": opt_fields, "count": count})["data"]


def _looks_like_gid(s):
    # Asana gids are ASCII numeric strings; an all-ASCII-digit value is treated
    # as a gid and skips name resolution. The isascii() guard matters because
    # str.isdigit() is also true for non-ASCII digits (e.g. fullwidth forms),
    # which should be resolved as names, not sent as gids.
    return s.isascii() and s.isdigit()


def _resolved_gid(gid, kind, query):
    # A gid that came back from Asana rather than from the caller. Normally
    # beyond suspicion, but an empty one is silently destructive rather than
    # merely wrong: `set --assignee Dana` resolving to "" sends assignee:"",
    # which unassigns the task instead of failing. Cheap to refuse at the one
    # place resolution produces a gid.
    gid = (gid or "").strip()
    if not gid:
        sys.exit(f"error: Asana returned a {kind} with no id for {query!r}. "
                 f"Pass a gid directly.")
    return gid


def _pick_one(matches, query, kind):
    # Reduce typeahead candidates to a single gid: an exact (case-insensitive)
    # name match wins; else a lone candidate is taken; else it's ambiguous and
    # we ask the caller to pass a gid, listing the options.
    matches = matches or []
    if not matches:
        sys.exit(f"error: no {kind} matching {query!r} — run `aslan {kind}s` "
                 f"to find its gid.")
    exact = [m for m in matches
             if (m.get("name") or "").strip().lower() == query.strip().lower()]
    if len(exact) == 1:
        return _resolved_gid(exact[0].get("gid"), kind, query)
    if not exact and len(matches) == 1:
        return _resolved_gid(matches[0].get("gid"), kind, query)
    pool = exact or matches
    shown = pool[:10]
    opts = ", ".join(f"{(m.get('name') or '')} ({m['gid']})" for m in shown)
    more = f" (+{len(pool) - len(shown)} more)" if len(pool) > len(shown) else ""
    sys.exit(f"error: {query!r} is ambiguous for {kind} — matches {opts}{more}. "
             f"Pass a gid to disambiguate.")


def me_user():
    # $ASANA_USER never passes through argparse, so it's the one identifier the
    # parser boundary can't reach. Exported but blank, it used to be sent as an
    # empty assignee — accepted as a filter, rejected as a write, and opaque
    # either way. Every consumer of ME goes through here.
    me = (ME or "").strip()
    if not me:
        sys.exit("error: $ASANA_USER is set but blank, so 'me' has no value. "
                 "Unset it to use the token owner, or set it to a user gid.")
    return me


def _resolve_user(workspace, s):
    # "me" -> ME; a numeric gid passes through untouched; otherwise resolve a
    # display name via typeahead (which needs a workspace).
    s = (s or "").strip()
    if s == "me":
        return me_user()
    if not s:
        sys.exit("error: expected a user gid, 'me', or a name (got an empty "
                 "value).")
    if _looks_like_gid(s):
        return s
    if not workspace:
        sys.exit("error: resolving a user by name needs a workspace — "
                 "set $ASANA_WORKSPACE, or pass a user gid.")
    return _pick_one(_typeahead(workspace, "user", s), s, "user")


def _resolve_project(workspace, s):
    # A numeric gid passes through; otherwise resolve a project name.
    s = (s or "").strip()
    if not s:
        sys.exit("error: expected a project gid or name (got an empty value).")
    if _looks_like_gid(s):
        return s
    if not workspace:
        sys.exit("error: resolving a project by name needs a workspace — "
                 "set $ASANA_WORKSPACE, or pass a project gid.")
    return _pick_one(_typeahead(workspace, "project", s), s, "project")


def _tag_exact_matches(tags, name):
    wanted = name.strip().lower()
    return [tag for tag in (tags or [])
            if (tag.get("name") or "").strip().lower() == wanted]


def _resolved_tag(tag, query):
    return {**tag, "gid": _resolved_gid(tag.get("gid"), "tag", query)}


def _resolve_tag(workspace, raw, create=False):
    """Resolve a tag to its compact record; return None only for create misses."""
    name = (raw or "").strip()
    if not name:
        sys.exit("error: expected a tag gid or name (got an empty value).")
    if _looks_like_gid(name):
        # No tag read is needed for a caller-supplied gid. Until task preflight
        # supplies a name, the gid is also the only honest display label.
        return {"gid": name, "name": name}
    if not workspace:
        sys.exit("error: resolving a tag by name needs a workspace — "
                 "set $ASANA_WORKSPACE, or pass a tag gid.")
    matches = _typeahead(workspace, "tag", name)
    if matches:
        gid = _pick_one(matches, name, "tag")
        return _resolved_tag(next(t for t in matches
                                  if (t.get("gid") or "").strip() == gid), name)
    if not create:
        _pick_one([], name, "tag")
    tags = _paged("/tags", {"workspace": workspace,
                            "opt_fields": "name"}) or []
    exact = _tag_exact_matches(tags, name)
    if len(exact) > 1:
        _pick_one(exact, name, "tag")
    if exact:
        return _resolved_tag(exact[0], name)
    return None


def cmd_search(a):
    require_workspace(a)
    data = _typeahead(a.workspace, "task", a.query)
    if a.json:
        print(json.dumps(data, indent=2))
        return
    if not data:
        print("(no matches)")
        return
    for t in data:
        print(f"{t.get('name','')}  {t['gid']}")


# Custom-field definition fields we request when resolving/listing fields.
_CF_FIELDS = ("name", "resource_subtype", "type",
              "enum_options.name", "enum_options.gid", "enum_options.enabled")


def _ws_custom_fields(workspace):
    return _paged(f"/workspaces/{workspace}/custom_fields",
                  {"opt_fields": ",".join(_CF_FIELDS)}) or []


def _resolve_goal_field(workspace):
    # Find the workspace/org custom field whose name matches $ASANA_GOAL_FIELD.
    # Exact (case-insensitive) name wins; only if there's no exact match do we
    # fall back to substring, so "Goal" doesn't get shadowed by "Goal Status".
    # Note: this searches workspace-shared fields, not project-local ones.
    if not GOAL_FIELD_HINT.strip():  # unset or whitespace-only
        sys.exit("error: --goal needs $ASANA_GOAL_FIELD set to the goal "
                 "custom-field's name.")
    matches = _match_by_name(_ws_custom_fields(workspace), GOAL_FIELD_HINT)
    if not matches:
        sys.exit(f"error: no custom field matching $ASANA_GOAL_FIELD "
                 f"({GOAL_FIELD_HINT!r}) in this workspace.")
    if len(matches) > 1:
        names = ", ".join(f"{f.get('name','')} ({f['gid']})" for f in matches)
        sys.exit(f"error: $ASANA_GOAL_FIELD ({GOAL_FIELD_HINT!r}) is ambiguous — "
                 f"matches {names}. Set it to a more specific name.")
    return matches[0]


def _goal_custom_field(workspace, value):
    # Resolve a human goal VALUE to Asana's {field_gid: <value>} write shape,
    # branching on the field's type:
    #   enum       -> {gid: option_gid}       multi_enum -> {gid: [option_gid]}
    #   date       -> {gid: {"date": "..."}}  number     -> {gid: <number>}
    #   text       -> {gid: "..."}
    # For enum/multi_enum, VALUE is matched to an option NAME (exact, then
    # case-insensitive substring). An empty VALUE is always an error.
    if not value.strip():
        sys.exit("error: --goal value cannot be empty.")
    field = _resolve_goal_field(workspace)
    gid = _resolved_gid(field.get("gid"), "custom field", GOAL_FIELD_HINT)
    subtype = field.get("resource_subtype") or field.get("type")
    if subtype in ("enum", "multi_enum"):
        opts = [o for o in (field.get("enum_options") or [])
                if o.get("enabled") is not False]
        v = value.strip().lower()
        chosen = [o for o in opts if (o.get("name") or "").strip().lower() == v]
        if not chosen:
            chosen = [o for o in opts
                      if v in (o.get("name") or "").strip().lower()]
        if not chosen:
            avail = ", ".join(o.get("name", "") for o in opts) or "(none)"
            sys.exit(f"error: no option matching {value!r} on "
                     f"'{field.get('name','')}'. Available: {avail}")
        if len(chosen) > 1:
            names = ", ".join(o.get("name", "") for o in chosen)
            sys.exit(f"error: {value!r} matches multiple options on "
                     f"'{field.get('name','')}': {names}. Be more specific.")
        opt_gid = chosen[0]["gid"]
        return {gid: [opt_gid] if subtype == "multi_enum" else opt_gid}
    if subtype == "date":
        return {gid: {"date": _parse_date(value.strip())}}
    if subtype == "number":
        try:
            n = float(value)
        except ValueError:
            sys.exit(f"error: {value!r} is not a number for "
                     f"'{field.get('name','')}'.")
        if not math.isfinite(n):  # nan/inf would serialize to invalid JSON
            sys.exit(f"error: {value!r} is not a finite number for "
                     f"'{field.get('name','')}'.")
        return {gid: int(n) if n.is_integer() else n}
    return {gid: value}


def _apply_goal(a, body):
    # Merge a --goal value into body["custom_fields"], alongside any --field.
    if getattr(a, "goal", None) is None:
        return
    require_workspace(a)
    body.setdefault("custom_fields", {}).update(
        _goal_custom_field(a.workspace, a.goal))


def cmd_projects(a):
    require_workspace(a)
    if a.query:
        data = _typeahead(a.workspace, "project", a.query)
    else:
        params = {"opt_fields": "name"}
        if not a.all:
            params["archived"] = "false"
        data = _paged(f"/workspaces/{a.workspace}/projects", params) or []
    if a.json:
        print(json.dumps(data, indent=2))
        return
    if not data:
        print("(no projects)")
        return
    for p in data:
        print(f"{p.get('name','')}  {p['gid']}")


def cmd_tags(a):
    if a.gid:
        data = _paged(f"/tasks/{a.gid}/tags", {"opt_fields": "name"}) or []
    else:
        require_workspace(a)
        if a.query:
            data = _typeahead(a.workspace, "tag", a.query)
        else:
            data = _paged("/tags", {"workspace": a.workspace,
                                    "opt_fields": "name"}) or []
    if a.json:
        print(json.dumps(data, indent=2))
        return
    if not data:
        print("(no tags)")
        return
    for tag in data:
        print(f"{tag.get('name','')}  {tag['gid']}")


def cmd_users(a):
    require_workspace(a)
    if a.query:
        data = _typeahead(a.workspace, "user", a.query, opt_fields="name,email")
    else:
        data = _paged(f"/workspaces/{a.workspace}/users",
                      {"opt_fields": "name,email"}) or []
    if a.json:
        print(json.dumps(data, indent=2))
        return
    if not data:
        print("(no users)")
        return
    for u in data:
        email = u.get("email")
        print(f"{u.get('name','')}  {u['gid']}" + (f"  {email}" if email else ""))


def cmd_fields(a):
    if a.project:
        # A project's custom_field_settings need no workspace scope.
        of = ",".join("custom_field." + f for f in _CF_FIELDS)
        settings = _paged(f"/projects/{a.project}/custom_field_settings",
                          {"opt_fields": of}) or []
        fields = [s["custom_field"] for s in settings if s.get("custom_field")]
    else:
        require_workspace(a)
        fields = _ws_custom_fields(a.workspace)
    if a.json:
        print(json.dumps(fields, indent=2))
        return
    if not fields:
        print("(no custom fields)")
        return
    for f in fields:
        ftype = f.get("resource_subtype") or f.get("type") or "?"
        print(f"{f.get('name','')}  {f['gid']}  ({ftype})")
        for o in f.get("enum_options") or []:
            if o.get("enabled") is False:
                continue
            print(f"  {o.get('name','')}  {o['gid']}")


def cmd_subtasks(a):
    data = _paged(f"/tasks/{a.gid}/subtasks",
                  {"opt_fields": "name,completed,due_on,assignee.name"}) or []
    if a.json:
        print(json.dumps(data, indent=2))
        return
    if not data:
        print("(no subtasks)")
        return
    for t in data:
        mark = "[x]" if t.get("completed") else "[ ]"
        due = f"  due {t['due_on']}" if t.get("due_on") else ""
        who = (t.get("assignee") or {}).get("name")
        tail = f"  ({who})" if who else ""
        print(f"{mark} {t.get('name','')}  {t['gid']}{due}{tail}")


def cmd_comments(a):
    stories = _paged(f"/tasks/{a.gid}/stories",
                     {"opt_fields": "created_at,created_by.name,type,"
                                    "resource_subtype,text"}) or []
    if not a.all:
        stories = [s for s in stories if _is_comment(s)]
    if a.json:
        print(json.dumps(stories, indent=2))
        return
    if not stories:
        print("(no comments)")
        return
    for s in stories:
        who = (s.get("created_by") or {}).get("name", "?")
        ts = (s.get("created_at") or "")[:16].replace("T", " ")
        print(f"{ts}  {who}  {_story_line(s)}")


def cmd_delete(a):
    # dry-run and the --yes refusal both stay fully offline (no lookup),
    # so a client never triggers a network call it didn't consent to.
    if a.dry_run:
        if a.json:
            print(json.dumps({"dry_run": True, "method": "DELETE",
                              "path": f"/tasks/{a.gid}"}))
        else:
            print(f"# dry-run: DELETE /tasks/{a.gid}")
        return
    if not a.yes:
        sys.exit("refusing to delete without --yes. Re-run with --yes to "
                 "confirm (the task moves to Asana's trash).")
    t = _name(a.gid)
    call("DELETE", f"/tasks/{a.gid}")
    if a.json:
        print(json.dumps({"deleted": a.gid, "name": t.get("name", "")}))
        return
    print(f"task: {t.get('name','')}  {a.gid}")
    print(f"deleted  {t.get('name','')}  {a.gid}")


def cmd_set(a):
    # Update fields on an existing task with one PUT. Uses `is not None` (not
    # truthiness) so a client can explicitly CLEAR a field: --assignee "" or
    # --due "" send null; --notes "" sets empty notes.
    _legacy_notes(a)
    body = {}
    if a.name is not None:
        if not a.name.strip():
            sys.exit("error: --name cannot be empty.")
        body["name"] = a.name
    if a.assignee is not None:
        if a.assignee == "":
            body["assignee"] = None
        else:
            body["assignee"] = _resolve_user(a.workspace, a.assignee)
    if a.notes is not None:
        body["html_notes"] = _notes_html(a.notes)
    if a.due is not None:
        body["due_on"] = None if a.due == "" else _parse_date(a.due)
    cf = _custom_fields(a.field)
    if a.goal is not None:
        require_workspace(a)
        cf.update(_goal_custom_field(a.workspace, a.goal))
    if cf:
        body["custom_fields"] = cf
    if not body:
        sys.exit("error: nothing to set — pass at least one of "
                 "--name/--assignee/--notes/--due/--field/--goal.")
    if a.dry_run:
        if a.json:
            print(json.dumps({"data": body}))
        else:
            print(f"# dry-run: PUT /tasks/{a.gid}")
            print(json.dumps({"data": body}, indent=2))
        return
    d = call("PUT", f"/tasks/{a.gid}",
             params={"opt_fields": "name,permalink_url"}, body=body)["data"]
    if a.json:
        print(json.dumps(d, indent=2))
        return
    print(f"updated  {d.get('name','')}  {a.gid}  {d.get('permalink_url','')}")


def _project_membership(a, verb, path_op, past):
    gid = _clean_gid(a.gid, "project")
    body = {"project": a.project}
    path = f"/tasks/{gid}/{path_op}"
    if a.dry_run:
        if a.json:
            print(json.dumps({"dry_run": True, "method": "POST",
                              "path": path, "body": body}))
        else:
            print(f"# dry-run: POST {path}  project={a.project}")
        return
    t = _name(gid)
    call("POST", path, body=body)
    if a.json:
        print(json.dumps({"gid": gid, verb + "_project": a.project,
                          "name": t.get("name", "")}))
        return
    print(f"task: {t.get('name','')}  {gid}")
    print(f"{past} project  {a.project}  {gid}")


def cmd_add_project(a):
    _project_membership(a, "added", "addProject", "added to")


def cmd_remove_project(a):
    _project_membership(a, "removed", "removeProject", "removed from")


def _tag_dry_run(a, path, tag):
    body = {"tag": tag["gid"]}
    if a.json:
        print(json.dumps({"dry_run": True, "method": "POST",
                          "path": path, "body": body}))
    else:
        print(f"# dry-run: POST {path}  tag={tag['gid']}")


def _tag_create_dry_run(a, name):
    create_body = {"name": name, "workspace": a.workspace}
    add_path = f"/tasks/{a.gid}/addTag"
    placeholder = "<gid returned by operation 1>"
    if a.json:
        print(json.dumps({
            "dry_run": True,
            "operations": [
                {"method": "POST", "path": "/tags",
                 "params": {"opt_fields": "name"}, "body": create_body},
                {"method": "POST", "path": add_path,
                 "body": {"tag": placeholder}, "depends_on": 1},
            ],
        }))
    else:
        print("# dry-run: operation 1: POST /tags  opt_fields=name")
        print(json.dumps({"data": create_body}, indent=2))
        print(f"# dry-run: operation 2 (depends on operation 1): POST {add_path}  "
              f"tag={placeholder}")


def _tag_membership(a, desired):
    task_gid = _clean_gid(a.gid, "tag")
    raw_name = (a.tag or "").strip()
    tag = _resolve_tag(a.workspace, a.tag, create=desired and a.create)
    path_op = "addTag" if desired else "removeTag"
    path = f"/tasks/{task_gid}/{path_op}"
    if a.dry_run:
        if tag is None:
            _tag_create_dry_run(a, raw_name)
        else:
            _tag_dry_run(a, path, tag)
        return

    task = call("GET", f"/tasks/{task_gid}",
                {"opt_fields": "name,tags.name"})["data"]
    created = False
    if tag is None:
        created_data = call("POST", "/tags", params={"opt_fields": "name"},
                            body={"name": raw_name,
                                  "workspace": a.workspace})["data"]
        tag = {"gid": _resolved_gid(created_data.get("gid"), "tag", raw_name),
               "name": raw_name}
        created = True

    before = False
    for current in task.get("tags") or []:
        if (current.get("gid") or "").strip() == tag["gid"]:
            before = True
            tag = _resolved_tag(current, tag["name"])
            break
    changed = before != desired
    if changed:
        call("POST", path, body={"tag": tag["gid"]})
    envelope = {"gid": task_gid, "name": task.get("name", ""),
                "tag": {"gid": tag["gid"], "name": tag.get("name", "")},
                "before": before, "after": desired, "changed": changed,
                "created_tag": created}
    if a.json:
        print(json.dumps(envelope))
        return
    if created:
        print(f"created tag  {tag.get('name','')}  {tag['gid']}")
    before_mark = "x" if before else " "
    after_mark = "x" if desired else " "
    label = f"{tag.get('name','')}  {tag['gid']}  on "
    label += f"{task.get('name','')}  {task_gid}"
    print(f"before: [{before_mark}] {label}")
    suffix = "  (unchanged)" if not changed else ""
    print(f"after:  [{after_mark}] {label}{suffix}")


def cmd_tag(a):
    _tag_membership(a, True)


def cmd_untag(a):
    _tag_membership(a, False)


def _collaborators(a):
    # Resolve every positional user to a gid before anything is sent, so a
    # dry-run previews the exact wire body. Blank and padded values are handled
    # by _resolve_user, which every other caller also goes through — repeating
    # the check here only creates a second copy to keep in step.
    out = []
    for raw in a.user:
        out.append(_resolve_user(a.workspace, raw))
    return out


def _follower_membership(a, verb, path_op):
    # Asana calls these followers; the UI calls them collaborators. aslan's own
    # prose uses collaborator, while anything that mirrors the wire — the paths,
    # the request body, the dry-run preview — keeps Asana's word so a preview
    # can be checked against the API docs.
    gid = _clean_gid(a.gid, "collaborator")
    users = _collaborators(a)
    body = {"followers": users}
    path = f"/tasks/{gid}/{path_op}"
    if a.dry_run:
        if a.json:
            print(json.dumps({"dry_run": True, "method": "POST",
                              "path": path, "body": body}))
        else:
            print(f"# dry-run: POST {path}  followers={','.join(users)}")
        return
    t = _name(gid)
    call("POST", path, body=body)
    if a.json:
        print(json.dumps({"gid": gid, verb + "_collaborators": users,
                          "name": t.get("name", "")}))
        return
    print(f"task: {t.get('name','')}  {gid}")
    for u in users:
        print(f"{verb} collaborator  {u}  {gid}")


def cmd_add_collaborator(a):
    _follower_membership(a, "added", "addFollowers")


def cmd_remove_collaborator(a):
    _follower_membership(a, "removed", "removeFollowers")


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
    params = {"assignee": me_user(), "workspace": a.workspace,
              "opt_fields": "name"}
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


NOTES_HELP = (
    "task description. Plain text (escaped for you), or Asana rich text as a "
    "single <body>...</body> element for links, lists and emphasis. Supported "
    "inside <body>: h1-h3, strong/b, em/i, u, s, code, pre, blockquote, "
    "ul/ol/li, a, hr, span, table/tr/td. Asana has no <p> (use a literal "
    "blank line) and no <br> (use a literal newline). Unsupported or "
    "mis-nested markup fails locally before anything is sent")


def build_parser():
    p = argparse.ArgumentParser(
        prog="aslan",
        description="Agent-first Asana CLI. "
                    "Reads print '<name>  <gid>', one per line.")
    p.add_argument("--workspace", default=DEFAULT_WORKSPACE,
                   type=_workspace_arg,
                   help="workspace gid (env ASANA_WORKSPACE; `aslan whoami` "
                        "lists yours; required for my-tasks/search/digest, "
                        "and to resolve any name to a gid)")
    # Without a metavar argparse inlines all subcommand names into the usage
    # line and repeats them as the positional display — a 200-column wall that
    # grows with every command. The per-command list below is the readable
    # version, one name and summary per line.
    sub = p.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    w = sub.add_parser("whoami",
                       help="show the token owner and their workspaces")
    w.add_argument("--json", action="store_true")
    w.set_defaults(fn=cmd_whoami)

    mt = sub.add_parser("my-tasks", help="tasks assigned to me")
    mt.add_argument("--open", action="store_true", help="incomplete tasks only")
    mt.add_argument("--json", action="store_true")
    mt.set_defaults(fn=cmd_my_tasks)

    t = sub.add_parser("task", help="show one task")
    t.add_argument("gid", type=_ident)
    t.add_argument("--json", action="store_true")
    t.set_defaults(fn=cmd_task)

    d = sub.add_parser("done", help="mark a task completed")
    d.add_argument("gid", type=_ident)
    d.set_defaults(fn=cmd_done)

    r = sub.add_parser("reopen", help="mark a task not completed")
    r.add_argument("gid", type=_ident)
    r.set_defaults(fn=cmd_reopen)

    c = sub.add_parser("comment", help="add a comment (story) to a task")
    c.add_argument("gid", type=_ident)
    c.add_argument("text")
    c.set_defaults(fn=cmd_comment)

    du = sub.add_parser("due", help="set a task's due date (YYYY-MM-DD)")
    du.add_argument("gid", type=_ident)
    du.add_argument("date", help="due date, YYYY-MM-DD")
    du.set_defaults(fn=cmd_due)

    cr = sub.add_parser(
        "create",
        help="create a task (top-level, or a subtask with --parent)")
    cr.add_argument("name")
    cr.add_argument("--notes", help=NOTES_HELP)
    cr.add_argument("--html-notes", dest="html_notes",
                    help=argparse.SUPPRESS)
    cr.add_argument("--assignee",
                    help="assignee gid, 'me', or a user name to resolve "
                         "(default: unassigned)")
    cr.add_argument("--due", metavar="YYYY-MM-DD", help="due date")
    cr.add_argument("--project", action="append", type=_ident,
                    metavar="GID|NAME",
                    help="add to a project by gid or name (repeatable); "
                         "top-level tasks only")
    cr.add_argument("--parent", type=_ident, metavar="GID",
                    help="create as a subtask of this parent task gid")
    cr.add_argument("--field", action="append", metavar="GID:VALUE",
                    help="set a custom field, <field_gid>:<value> (repeatable); "
                         "VALUE is sent as a string (best for text/enum fields; "
                         "for enum fields it's the enum-option gid)")
    cr.add_argument("--goal", metavar="VALUE",
                    help="set the $ASANA_GOAL_FIELD custom field by option name "
                         "(resolved to its gid; needs a workspace)")
    cr.add_argument("--dry-run", action="store_true",
                    help="print the request body instead of sending it")
    cr.add_argument("--json", action="store_true")
    cr.set_defaults(fn=cmd_create)

    st = sub.add_parser("subtask", help="create a subtask under a parent task")
    st.add_argument("parent", type=_ident, help="parent task gid")
    st.add_argument("name")
    st.add_argument("--notes", help=NOTES_HELP)
    st.add_argument("--html-notes", dest="html_notes",
                    help=argparse.SUPPRESS)
    st.add_argument("--assignee",
                    help="assignee gid, 'me', or a user name to resolve "
                         "(default: unassigned)")
    st.add_argument("--due", metavar="YYYY-MM-DD", help="due date")
    st.add_argument("--field", action="append", metavar="GID:VALUE",
                    help="set a custom field, <field_gid>:<value> (repeatable); "
                         "VALUE is sent as a string (best for text/enum fields; "
                         "for enum fields it's the enum-option gid)")
    st.add_argument("--goal", metavar="VALUE",
                    help="set the $ASANA_GOAL_FIELD custom field by option name "
                         "(resolved to its gid; needs a workspace)")
    st.add_argument("--dry-run", action="store_true",
                    help="print the request body instead of sending it")
    st.add_argument("--json", action="store_true")
    st.set_defaults(fn=cmd_subtask)

    s = sub.add_parser("search", help="typeahead task search in the workspace")
    s.add_argument("query")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_search)

    pj = sub.add_parser("projects",
                        help="list/resolve projects (name -> gid)")
    pj.add_argument("query", nargs="?",
                    help="filter by name via typeahead (top 20); omit to list all")
    pj.add_argument("--all", action="store_true",
                    help="include archived projects (list mode only)")
    pj.add_argument("--json", action="store_true")
    pj.set_defaults(fn=cmd_projects)

    tg = sub.add_parser("tags", help="list/resolve tags (name -> gid)")
    tg_scope = tg.add_mutually_exclusive_group()
    tg_scope.add_argument(
        "query", nargs="?",
        help="filter by name via typeahead (top 20); omit to list all")
    tg_scope.add_argument("--task", dest="gid", type=_ident, metavar="GID",
                          help="list tags on this task (no workspace needed)")
    tg.add_argument("--json", action="store_true")
    tg.set_defaults(fn=cmd_tags)

    us = sub.add_parser("users", help="list/resolve workspace users (name -> gid)")
    us.add_argument("query", nargs="?",
                    help="filter by name via typeahead (top 20); omit to list all")
    us.add_argument("--json", action="store_true")
    us.set_defaults(fn=cmd_users)

    fl = sub.add_parser(
        "fields",
        help="list custom fields (+ enum options) in the workspace or a project")
    fl.add_argument("project", nargs="?", type=_ident,
                    help="project gid to scope to; omit for workspace fields")
    fl.add_argument("--json", action="store_true")
    fl.set_defaults(fn=cmd_fields)

    st2 = sub.add_parser("subtasks", help="list a task's subtasks")
    st2.add_argument("gid", type=_ident)
    st2.add_argument("--json", action="store_true")
    st2.set_defaults(fn=cmd_subtasks)

    cm = sub.add_parser("comments", help="read a task's comments (stories)")
    cm.add_argument("gid", type=_ident)
    cm.add_argument("--all", action="store_true",
                    help="include system events, not just human comments")
    cm.add_argument("--json", action="store_true")
    cm.set_defaults(fn=cmd_comments)

    dl = sub.add_parser("delete", help="delete a task (needs --yes to confirm)")
    dl.add_argument("gid", type=_ident)
    dl.add_argument("--yes", action="store_true",
                    help="confirm the deletion (required to actually delete)")
    dl.add_argument("--dry-run", action="store_true",
                    help="show what would be deleted, send nothing")
    dl.add_argument("--json", action="store_true")
    dl.set_defaults(fn=cmd_delete)

    se = sub.add_parser(
        "set",
        help="update fields on an existing task (name/assignee/notes/due/"
             "field/goal); \"\" clears assignee or due")
    se.add_argument("gid", type=_ident)
    se.add_argument("--name", help="rename the task (cannot be empty)")
    se.add_argument("--assignee",
                    help="assignee gid, 'me', or name; \"\" unassigns")
    se.add_argument("--notes",
                    help=NOTES_HELP + '; "" empties it')
    se.add_argument("--html-notes", dest="html_notes", help=argparse.SUPPRESS)
    se.add_argument("--due", metavar="YYYY-MM-DD", help="due date; \"\" clears it")
    se.add_argument("--field", action="append", metavar="GID:VALUE",
                    help="set a custom field, <field_gid>:<value> (repeatable)")
    se.add_argument("--goal", metavar="VALUE",
                    help="set the $ASANA_GOAL_FIELD custom field by option name")
    se.add_argument("--dry-run", action="store_true",
                    help="print the request body instead of sending it")
    se.add_argument("--json", action="store_true")
    se.set_defaults(fn=cmd_set)

    ap = sub.add_parser("add-project",
                        help="add a task to a project")
    ap.add_argument("gid", type=_ident, help="task gid")
    ap.add_argument("project", type=_ident, help="project gid")
    ap.add_argument("--dry-run", action="store_true",
                    help="show the call, send nothing")
    ap.add_argument("--json", action="store_true")
    ap.set_defaults(fn=cmd_add_project)

    rp = sub.add_parser("remove-project",
                        help="remove a task from a project")
    rp.add_argument("gid", type=_ident, help="task gid")
    rp.add_argument("project", type=_ident, help="project gid")
    rp.add_argument("--dry-run", action="store_true",
                    help="show the call, send nothing")
    rp.add_argument("--json", action="store_true")
    rp.set_defaults(fn=cmd_remove_project)

    at = sub.add_parser("tag", help="add one tag to a task")
    at.add_argument("gid", type=_ident, help="task gid")
    at.add_argument("tag", type=_ident, metavar="GID|NAME",
                    help="tag gid or name")
    at.add_argument("--create", action="store_true",
                    help="create the workspace tag if its name is missing")
    at.add_argument("--dry-run", action="store_true",
                    help="show the call(s), send nothing")
    at.add_argument("--json", action="store_true")
    at.set_defaults(fn=cmd_tag)

    rt = sub.add_parser("untag", help="remove one tag from a task")
    rt.add_argument("gid", type=_ident, help="task gid")
    rt.add_argument("tag", type=_ident, metavar="GID|NAME",
                    help="tag gid or name")
    rt.add_argument("--dry-run", action="store_true",
                    help="show the call, send nothing")
    rt.add_argument("--json", action="store_true")
    rt.set_defaults(fn=cmd_untag)

    ac = sub.add_parser(
        "add-collaborator",
        help="add collaborators (Asana's task 'followers') to a task")
    ac.add_argument("gid", type=_ident, help="task gid")
    ac.add_argument("user", nargs="+", type=_ident, metavar="GID|NAME|me",
                    help="one or more collaborators: user gid, 'me', or a "
                         "user name (a name needs $ASANA_WORKSPACE or "
                         "`aslan --workspace GID ...` before the subcommand, "
                         "and costs a lookup even under --dry-run; every name "
                         "resolves before any write, so one bad name fails the "
                         "whole call)")
    ac.add_argument("--dry-run", action="store_true",
                    help="show the call, send nothing")
    ac.add_argument("--json", action="store_true")
    ac.set_defaults(fn=cmd_add_collaborator)

    rc = sub.add_parser(
        "remove-collaborator",
        help="remove collaborators (Asana's task 'followers') from a task")
    rc.add_argument("gid", type=_ident, help="task gid")
    rc.add_argument("user", nargs="+", type=_ident, metavar="GID|NAME|me",
                    help="one or more collaborators: user gid, 'me', or a "
                         "user name (a name needs $ASANA_WORKSPACE or "
                         "`aslan --workspace GID ...` before the subcommand, "
                         "and costs a lookup even under --dry-run; every name "
                         "resolves before any write, so one bad name fails the "
                         "whole call)")
    rc.add_argument("--dry-run", action="store_true",
                    help="show the call, send nothing")
    rc.add_argument("--json", action="store_true")
    rc.set_defaults(fn=cmd_remove_collaborator)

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
