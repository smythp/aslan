#!/usr/bin/env python3
"""Unit tests for aslan — stdlib unittest, no network.

Pure helpers are called directly; command functions run with `aslan.call` (and,
for goal resolution, `aslan._paged`) monkeypatched, so nothing here touches the
Asana API or needs a token. Run with:

    python3 -m unittest discover -s tests
    python3 tests/test_aslan.py
"""
import io
import os
import sys
import types
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import aslan  # noqa: E402


def make_args(**over):
    """A namespace with every attribute the command functions may read."""
    base = dict(name=None, notes=None, html_notes=None, assignee=None, due=None,
                field=None, goal=None, parent=None, project=None, workspace="WS",
                gid="TASK", dry_run=False, json=False, yes=False,
                query=None, all=False)
    base.update(over)
    return types.SimpleNamespace(**base)


def run(fn, args):
    """Run a command function, swallowing stdout; returns captured text."""
    buf = io.StringIO()
    with redirect_stdout(buf):
        fn(args)
    return buf.getvalue()


class PureHelpers(unittest.TestCase):
    def test_parse_date_ok(self):
        self.assertEqual(aslan._parse_date("2026-07-15"), "2026-07-15")

    def test_parse_date_bad(self):
        for bad in ("07/15/2026", "20260715", "2026-13-01", "nope", ""):
            with self.assertRaises(SystemExit):
                aslan._parse_date(bad)

    def test_custom_fields_ok(self):
        self.assertEqual(aslan._custom_fields(["1:2", "3:a:b"]),
                         {"1": "2", "3": "a:b"})
        self.assertEqual(aslan._custom_fields(None), {})

    def test_custom_fields_bad(self):
        for bad in (["nocolon"], [":2"], ["  :2"]):
            with self.assertRaises(SystemExit):
                aslan._custom_fields(bad)

    def test_clean_parent_ok(self):
        self.assertEqual(aslan._clean_parent("  123 "), "123")

    def test_clean_parent_bad(self):
        for bad in (None, "", "   "):
            with self.assertRaises(SystemExit):
                aslan._clean_parent(bad)

    def test_html_notes_wrapped_passthrough(self):
        html = '<body><h2>Recap</h2><a href="http://x">link</a></body>'
        self.assertEqual(aslan._html_notes(html), html)

    def test_html_notes_bare_fragment_rejected(self):
        for bad in ("<h2>Hi</h2>", "plain text", "<body>unclosed",
                    "unopened</body>", ""):
            with self.assertRaises(SystemExit):
                aslan._html_notes(bad)


class BaseBody(unittest.TestCase):
    def test_me_routing(self):
        with mock.patch.object(aslan, "ME", "USERGID"):
            b = aslan._base_body(make_args(name="N", assignee="me"))
        self.assertEqual(b["assignee"], "USERGID")

    def test_assignee_passthrough(self):
        b = aslan._base_body(make_args(name="N", assignee="999"))
        self.assertEqual(b["assignee"], "999")

    def test_drops_unset_and_empty_notes(self):
        b = aslan._base_body(make_args(name="N", notes="", due=None, field=None))
        self.assertEqual(b, {"name": "N"})

    def test_includes_set_fields(self):
        b = aslan._base_body(make_args(name="N", notes="hi", due="2026-01-02",
                                       field=["9:8"]))
        self.assertEqual(b, {"name": "N", "notes": "hi", "due_on": "2026-01-02",
                             "custom_fields": {"9": "8"}})

    def test_html_notes_wins_over_notes(self):
        # Parser makes them mutually exclusive, but if both arrive html wins and
        # plain notes is never sent.
        b = aslan._base_body(make_args(name="N", html_notes="<body>x</body>",
                                       notes="ignored"))
        self.assertEqual(b, {"name": "N", "html_notes": "<body>x</body>"})


ENUM_FIELD = {"gid": "F", "name": "Marketing Goal FY27",
              "resource_subtype": "enum",
              "enum_options": [
                  {"gid": "O1", "name": "Lead the Category", "enabled": True},
                  {"gid": "O2", "name": "Prove it in Public", "enabled": True},
                  {"gid": "O3", "name": "Retired One", "enabled": False}]}
MULTI_FIELD = {**ENUM_FIELD, "resource_subtype": "multi_enum"}
TEXT_FIELD = {"gid": "T", "name": "Marketing Goal Note",
              "resource_subtype": "text"}


class GoalResolver(unittest.TestCase):
    def _patch(self, fields, hint="Marketing Goal"):
        return mock.patch.multiple(
            aslan,
            _paged=lambda path, params, soft=False: fields,
            GOAL_FIELD_HINT=hint)

    def test_enum_exact(self):
        with self._patch([ENUM_FIELD]):
            self.assertEqual(aslan._goal_custom_field("WS", "Lead the Category"),
                             {"F": "O1"})

    def test_enum_substring_ci(self):
        with self._patch([ENUM_FIELD]):
            self.assertEqual(aslan._goal_custom_field("WS", "prove"),
                             {"F": "O2"})

    def test_multi_enum_wraps_list(self):
        with self._patch([MULTI_FIELD]):
            self.assertEqual(aslan._goal_custom_field("WS", "Lead the Category"),
                             {"F": ["O1"]})

    def test_disabled_option_ignored(self):
        with self._patch([ENUM_FIELD]):
            with self.assertRaises(SystemExit):
                aslan._goal_custom_field("WS", "Retired One")

    def test_no_match_errors(self):
        with self._patch([ENUM_FIELD]):
            with self.assertRaises(SystemExit):
                aslan._goal_custom_field("WS", "nope")

    def test_ambiguous_option_errors(self):
        field = {"gid": "F", "name": "Marketing Goal", "resource_subtype": "enum",
                 "enum_options": [
                     {"gid": "A", "name": "Alpha the one", "enabled": True},
                     {"gid": "B", "name": "Beta the two", "enabled": True}]}
        with self._patch([field]):
            with self.assertRaises(SystemExit):
                aslan._goal_custom_field("WS", "the")

    def test_text_passthrough(self):
        with self._patch([TEXT_FIELD]):
            self.assertEqual(aslan._goal_custom_field("WS", "freeform"),
                             {"T": "freeform"})

    def test_missing_hint_errors(self):
        with self._patch([ENUM_FIELD], hint=""):
            with self.assertRaises(SystemExit):
                aslan._goal_custom_field("WS", "x")

    def test_field_not_found_errors(self):
        with self._patch([]):
            with self.assertRaises(SystemExit):
                aslan._goal_custom_field("WS", "x")

    def test_ambiguous_field_errors(self):
        with self._patch([ENUM_FIELD, {**ENUM_FIELD, "gid": "F2"}]):
            with self.assertRaises(SystemExit):
                aslan._goal_custom_field("WS", "Lead the Category")

    def test_field_exact_match_wins_over_substring(self):
        f_goal = {"gid": "G", "name": "Goal", "resource_subtype": "enum",
                  "enum_options": [{"gid": "O", "name": "X", "enabled": True}]}
        f_status = {"gid": "S", "name": "Goal Status", "resource_subtype": "enum",
                    "enum_options": [{"gid": "O", "name": "X", "enabled": True}]}
        with self._patch([f_goal, f_status], hint="Goal"):
            self.assertEqual(aslan._goal_custom_field("WS", "X"), {"G": "O"})

    def test_empty_value_rejected(self):
        with self._patch([ENUM_FIELD]):
            with self.assertRaises(SystemExit):
                aslan._goal_custom_field("WS", "  ")

    def test_date_field_shape(self):
        f = {"gid": "D", "name": "Marketing Goal Date",
             "resource_subtype": "date"}
        with self._patch([f]):
            self.assertEqual(aslan._goal_custom_field("WS", "2026-07-09"),
                             {"D": {"date": "2026-07-09"}})

    def test_number_field_shape(self):
        f = {"gid": "N", "name": "Marketing Goal Num",
             "resource_subtype": "number"}
        with self._patch([f]):
            self.assertEqual(aslan._goal_custom_field("WS", "42"), {"N": 42})
            self.assertEqual(aslan._goal_custom_field("WS", "1.5"), {"N": 1.5})

    def test_non_finite_number_rejected(self):
        f = {"gid": "N", "name": "Marketing Goal Num",
             "resource_subtype": "number"}
        with self._patch([f]):
            for bad in ("nan", "inf", "-inf", "1e400"):
                with self.assertRaises(SystemExit):
                    aslan._goal_custom_field("WS", bad)

    def test_whitespace_hint_rejected(self):
        with self._patch([ENUM_FIELD], hint="   "):
            with self.assertRaises(SystemExit):
                aslan._goal_custom_field("WS", "Lead the Category")


class ResolveNames(unittest.TestCase):
    def test_looks_like_gid(self):
        self.assertTrue(aslan._looks_like_gid("123"))
        for s in ("Dana", "12a", "", "me"):
            self.assertFalse(aslan._looks_like_gid(s))

    def test_looks_like_gid_ascii_only(self):
        # Fullwidth digits are str.isdigit() True but must NOT be taken as a gid.
        self.assertFalse(aslan._looks_like_gid("２０２６"))

    def test_pick_one_single_exact(self):
        self.assertEqual(
            aslan._pick_one([{"gid": "1", "name": "X"}], "x", "user"), "1")

    def test_pick_one_lone_fuzzy_candidate(self):
        # A single non-exact candidate is still taken.
        self.assertEqual(
            aslan._pick_one([{"gid": "1", "name": "Dana"}], "Dan", "user"), "1")

    def test_pick_one_ambiguous_truncates_with_marker(self):
        ms = [{"gid": str(i), "name": f"Dana {i}"} for i in range(12)]
        with self.assertRaises(SystemExit) as cm:
            aslan._pick_one(ms, "Dana", "user")
        msg = str(cm.exception)
        self.assertIn("(+2 more)", msg)      # 12 candidates, 10 shown
        self.assertEqual(msg.count("("), 11)  # 10 candidate gids + the marker

    def test_pick_one_exact_among_many(self):
        ms = [{"gid": "1", "name": "Dana"}, {"gid": "2", "name": "Dana Scully"}]
        self.assertEqual(aslan._pick_one(ms, "Dana", "user"), "1")

    def test_pick_one_none_errors(self):
        with self.assertRaises(SystemExit):
            aslan._pick_one([], "x", "user")

    def test_pick_one_ambiguous_errors(self):
        ms = [{"gid": "1", "name": "Dana A"}, {"gid": "2", "name": "Dana B"}]
        with self.assertRaises(SystemExit):
            aslan._pick_one(ms, "Dana", "user")

    def test_resolve_user_me(self):
        with mock.patch.object(aslan, "ME", "MEGID"):
            self.assertEqual(aslan._resolve_user(make_args(workspace="WS"), "me"),
                             "MEGID")

    def test_resolve_user_gid_passthrough(self):
        self.assertEqual(aslan._resolve_user(make_args(workspace="WS"), "999"),
                         "999")

    def test_resolve_user_name(self):
        with mock.patch.object(aslan, "_typeahead",
                               lambda *a, **k: [{"gid": "U", "name": "Dana"}]):
            self.assertEqual(
                aslan._resolve_user(make_args(workspace="WS"), "Dana"), "U")

    def test_resolve_user_name_auto_selects_sole_workspace(self):
        # No workspace set + exactly one workspace -> auto-select and resolve.
        with mock.patch.object(aslan, "_all_workspaces",
                               lambda: [{"gid": "WS", "name": "Acme"}]), \
             mock.patch.object(aslan, "_typeahead",
                               lambda *a, **k: [{"gid": "U", "name": "Dana"}]):
            self.assertEqual(aslan._resolve_user(make_args(workspace=None),
                                                 "Dana"), "U")

    def test_resolve_user_name_ambiguous_workspace_errors(self):
        # No workspace set + several workspaces -> can't pick one, so error.
        with mock.patch.object(aslan, "_all_workspaces",
                               lambda: [{"gid": "1", "name": "A"},
                                        {"gid": "2", "name": "B"}]):
            with self.assertRaises(SystemExit):
                aslan._resolve_user(make_args(workspace=None), "Dana")

    def test_resolve_project_gid_passthrough(self):
        self.assertEqual(aslan._resolve_project(make_args(workspace="WS"), "123"),
                         "123")

    def test_resolve_project_name_ambiguous_workspace_errors(self):
        with mock.patch.object(aslan, "_all_workspaces",
                               lambda: [{"gid": "1", "name": "A"},
                                        {"gid": "2", "name": "B"}]):
            with self.assertRaises(SystemExit):
                aslan._resolve_project(make_args(workspace=None), "Website")


class WorkspaceResolution(unittest.TestCase):
    def setUp(self):
        # _all_workspaces() memoizes into a module global; reset it so each test
        # starts cold and its patched fetch is what actually runs.
        self._prev = aslan._WORKSPACES
        aslan._WORKSPACES = None

    def tearDown(self):
        aslan._WORKSPACES = self._prev

    def test_explicit_workspace_wins_without_fetch(self):
        # A set workspace short-circuits: no /workspaces lookup at all.
        with mock.patch.object(aslan, "_paged",
                               lambda *a, **k: (_ for _ in ()).throw(
                                   AssertionError("fetched workspaces"))):
            self.assertEqual(aslan._ensure_workspace(make_args(workspace="WS")),
                             "WS")

    def test_auto_selects_sole_workspace_and_caches(self):
        a = make_args(workspace=None)
        with mock.patch.object(aslan, "_paged",
                               lambda *a, **k: [{"gid": "ONLY", "name": "Acme"}]):
            self.assertEqual(aslan._ensure_workspace(a), "ONLY")
        self.assertEqual(a.workspace, "ONLY")  # cached back onto args

    def test_fetches_workspaces_only_once(self):
        calls = []

        def fake(path, params, soft=False):
            calls.append(path)
            return [{"gid": "ONLY", "name": "Acme"}]

        with mock.patch.object(aslan, "_paged", fake):
            aslan._all_workspaces()
            aslan._all_workspaces()
        self.assertEqual(calls, ["/workspaces"])

    def test_multiple_workspaces_errors(self):
        with mock.patch.object(aslan, "_paged",
                               lambda *a, **k: [{"gid": "1", "name": "A"},
                                                {"gid": "2", "name": "B"}]):
            with self.assertRaises(SystemExit):
                aslan._ensure_workspace(make_args(workspace=None))

    def test_no_workspaces_errors(self):
        with mock.patch.object(aslan, "_paged", lambda *a, **k: []):
            with self.assertRaises(SystemExit):
                aslan._ensure_workspace(make_args(workspace=None))

    def test_cmd_workspaces_lists_name_and_gid(self):
        with mock.patch.object(aslan, "_paged",
                               lambda *a, **k: [{"gid": "1", "name": "Acme"},
                                                {"gid": "2", "name": "Beta"}]):
            out = run(aslan.cmd_workspaces, make_args(json=False))
        self.assertIn("Acme  1", out)
        self.assertIn("Beta  2", out)


class ErrorHint(unittest.TestCase):
    def test_hint_on_custom_field_not_attached(self):
        body = '{"errors":[{"message":"Custom field with ID 1 is not on given object"}]}'
        self.assertIn("isn't attached", aslan._error_hint(body))

    def test_no_hint_on_other_errors(self):
        self.assertEqual(aslan._error_hint('{"errors":[{"message":"not found"}]}'), "")


class MatchByName(unittest.TestCase):
    def test_exact_wins_over_substring(self):
        items = [{"name": "Goal", "gid": "1"},
                 {"name": "Goal Status", "gid": "2"}]
        self.assertEqual([i["gid"] for i in aslan._match_by_name(items, "Goal")],
                         ["1"])

    def test_substring_fallback(self):
        items = [{"name": "Marketing Goal FY27", "gid": "1"}]
        self.assertEqual(
            [i["gid"] for i in aslan._match_by_name(items, "marketing goal")],
            ["1"])

    def test_empty_or_blank_hint_matches_nothing(self):
        items = [{"name": "X", "gid": "1"}]
        self.assertEqual(aslan._match_by_name(items, "   "), [])
        self.assertEqual(aslan._match_by_name(items, None), [])

    def test_goal_of_prefers_exact_field(self):
        task = {"custom_fields": [
            {"name": "Goal Status", "display_value": "wrong"},
            {"name": "Goal", "display_value": "right"}]}
        with mock.patch.object(aslan, "GOAL_FIELD_HINT", "Goal"):
            self.assertEqual(aslan.goal_of(task), "right")


class Requests(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def fake(method, path, params=None, body=None, soft=False):
            self.calls.append((method, path, params, body))
            return {"data": {"gid": "NEW", "name": (body or {}).get("name", ""),
                             "permalink_url": "http://x", "parent": None}}

        self._call = mock.patch.object(aslan, "call", fake)
        self._call.start()
        self._stdout, sys.stdout = sys.stdout, io.StringIO()

    def tearDown(self):
        sys.stdout = self._stdout
        self._call.stop()

    def test_create_top_level(self):
        aslan.cmd_create(make_args(name="T", assignee="me", workspace="WS"))
        method, path, _params, body = self.calls[-1]
        self.assertEqual((method, path), ("POST", "/tasks"))
        self.assertEqual(body["workspace"], "WS")
        self.assertEqual(body["name"], "T")

    def test_create_parent_routes_to_subtask(self):
        aslan.cmd_create(make_args(name="T", parent="P"))
        _method, path, _params, body = self.calls[-1]
        self.assertEqual(path, "/tasks/P/subtasks")
        self.assertNotIn("workspace", body)

    def test_create_parent_and_project_conflict(self):
        with self.assertRaises(SystemExit):
            aslan.cmd_create(make_args(name="T", parent="P", project=["X"]))

    def test_subtask_endpoint(self):
        aslan.cmd_subtask(make_args(name="S", parent="P"))
        self.assertEqual(self.calls[-1][1], "/tasks/P/subtasks")

    def test_set_builds_put_and_clears(self):
        aslan.cmd_set(make_args(gid="G", name="R", assignee="", due=""))
        method, path, _params, body = self.calls[-1]
        self.assertEqual((method, path), ("PUT", "/tasks/G"))
        self.assertEqual(body["name"], "R")
        self.assertIsNone(body["assignee"])
        self.assertIsNone(body["due_on"])

    def test_create_html_notes(self):
        aslan.cmd_create(make_args(name="T", workspace="WS",
                                   html_notes="<body>hi</body>"))
        self.assertEqual(self.calls[-1][3]["html_notes"], "<body>hi</body>")
        self.assertNotIn("notes", self.calls[-1][3])

    def test_set_html_notes(self):
        aslan.cmd_set(make_args(gid="G", html_notes="<body>hi</body>"))
        method, path, _params, body = self.calls[-1]
        self.assertEqual((method, path), ("PUT", "/tasks/G"))
        self.assertEqual(body, {"html_notes": "<body>hi</body>"})

    def test_set_nothing_errors(self):
        with self.assertRaises(SystemExit):
            aslan.cmd_set(make_args(gid="G"))

    def test_set_empty_name_errors(self):
        with self.assertRaises(SystemExit):
            aslan.cmd_set(make_args(gid="G", name="  "))

    def test_delete_requires_yes(self):
        with self.assertRaises(SystemExit):
            aslan.cmd_delete(make_args(gid="G", yes=False))

    def test_delete_with_yes_sends_delete(self):
        aslan.cmd_delete(make_args(gid="G", yes=True))
        self.assertIn("DELETE", [c[0] for c in self.calls])

    def test_add_project_endpoint(self):
        aslan.cmd_add_project(make_args(gid="G", project="P"))
        method, path, _params, body = self.calls[-1]
        self.assertEqual((method, path), ("POST", "/tasks/G/addProject"))
        self.assertEqual(body, {"project": "P"})

    def test_set_clear_only_body_survives_guard(self):
        # A clear-only edit ({"assignee": None}) must not trip "nothing to set".
        aslan.cmd_set(make_args(gid="G", assignee=""))
        method, path, _params, body = self.calls[-1]
        self.assertEqual((method, path), ("PUT", "/tasks/G"))
        self.assertEqual(body, {"assignee": None})

    def test_delete_without_yes_makes_no_call(self):
        with self.assertRaises(SystemExit):
            aslan.cmd_delete(make_args(gid="G", yes=False))
        self.assertEqual(self.calls, [])  # refused before any network

    def test_create_resolves_assignee_name(self):
        with mock.patch.object(aslan, "_typeahead",
                               lambda *a, **k: [{"gid": "U1", "name": "Dana"}]):
            aslan.cmd_create(make_args(name="T", assignee="Dana", workspace="WS"))
        self.assertEqual(self.calls[-1][3]["assignee"], "U1")

    def test_create_resolves_project_name(self):
        with mock.patch.object(aslan, "_typeahead",
                               lambda *a, **k: [{"gid": "P1", "name": "Website"}]):
            aslan.cmd_create(make_args(name="T", project=["Website"],
                                       workspace="WS"))
        self.assertEqual(self.calls[-1][3]["projects"], ["P1"])

    def test_create_assignee_gid_no_resolution(self):
        # A numeric assignee must NOT trigger a typeahead lookup.
        with mock.patch.object(aslan, "_typeahead", self._boom_typeahead):
            aslan.cmd_create(make_args(name="T", assignee="12345",
                                       workspace="WS"))
        self.assertEqual(self.calls[-1][3]["assignee"], "12345")

    @staticmethod
    def _boom_typeahead(*a, **k):
        raise AssertionError("typeahead called for a gid")


class DryRunOffline(unittest.TestCase):
    """Dry-run never WRITES. It stays offline too, except where it must resolve
    a name to a gid (--goal, or a name given to --assignee/--project) — those
    perform a read, never a write."""

    def _boom(self, *a, **k):
        raise AssertionError("network called during dry-run")

    def test_create_dry_run_no_network(self):
        with mock.patch.object(aslan, "call", self._boom):
            out = run(aslan.cmd_create,
                      make_args(name="T", workspace="WS", dry_run=True))
        self.assertIn('"name": "T"', out)

    def test_create_dry_run_json_is_parseable(self):
        import json
        with mock.patch.object(aslan, "call", self._boom):
            out = run(aslan.cmd_create,
                      make_args(name="T", workspace="WS", dry_run=True, json=True))
        self.assertEqual(json.loads(out)["data"]["name"], "T")

    def test_delete_dry_run_no_network(self):
        with mock.patch.object(aslan, "call", self._boom):
            out = run(aslan.cmd_delete, make_args(gid="G", dry_run=True))
        self.assertIn("DELETE /tasks/G", out)

    def test_set_dry_run_no_network(self):
        with mock.patch.object(aslan, "call", self._boom):
            out = run(aslan.cmd_set, make_args(gid="G", name="R", dry_run=True))
        self.assertIn("PUT /tasks/G", out)

    def test_addproject_dry_run_no_network(self):
        with mock.patch.object(aslan, "call", self._boom):
            out = run(aslan.cmd_add_project,
                      make_args(gid="G", project="P", dry_run=True))
        self.assertIn("addProject", out)

    def test_removeproject_dry_run_no_network(self):
        with mock.patch.object(aslan, "call", self._boom):
            out = run(aslan.cmd_remove_project,
                      make_args(gid="G", project="P", dry_run=True))
        self.assertIn("removeProject", out)

    def test_create_dry_run_goal_resolves_but_no_write(self):
        # The documented exception: --dry-run --goal READS field defs to resolve
        # (via _paged) but must not POST (call stays boom).
        import json
        with mock.patch.multiple(aslan,
                                 _paged=lambda *a, **k: [ENUM_FIELD],
                                 GOAL_FIELD_HINT="Marketing Goal",
                                 call=self._boom):
            out = run(aslan.cmd_create,
                      make_args(name="T", workspace="WS",
                                goal="Lead the Category", dry_run=True, json=True))
        self.assertEqual(json.loads(out)["data"]["custom_fields"], {"F": "O1"})

    def test_create_dry_run_assignee_name_resolves_but_no_write(self):
        # A name given to --assignee resolves via typeahead (read) during
        # dry-run, but must not POST.
        import json
        with mock.patch.multiple(
                aslan,
                _typeahead=lambda *a, **k: [{"gid": "U9", "name": "Dana"}],
                call=self._boom):
            out = run(aslan.cmd_create,
                      make_args(name="T", workspace="WS", assignee="Dana",
                                dry_run=True, json=True))
        self.assertEqual(json.loads(out)["data"]["assignee"], "U9")


class ReadCommands(unittest.TestCase):
    """Behavioral coverage for the resolver/read commands (list mode)."""

    def _run(self, fn, args, paged_return):
        with mock.patch.object(aslan, "_paged", lambda *a, **k: paged_return):
            return run(fn, args)

    def test_fields_lists_options_and_skips_disabled(self):
        out = self._run(aslan.cmd_fields, make_args(project=None), [ENUM_FIELD])
        self.assertIn("Lead the Category", out)
        self.assertIn("O1", out)
        self.assertNotIn("Retired One", out)  # enabled is False

    def test_projects_empty_sentinel(self):
        out = self._run(aslan.cmd_projects, make_args(query=None), [])
        self.assertIn("(no projects)", out)

    def test_users_email_optional(self):
        out = self._run(aslan.cmd_users, make_args(query=None),
                        [{"gid": "U", "name": "Dana"}])
        self.assertIn("Dana", out)
        self.assertIn("U", out)

    def test_subtasks_render(self):
        out = self._run(aslan.cmd_subtasks, make_args(gid="G"),
                        [{"gid": "S", "name": "Sub", "completed": False}])
        self.assertIn("[ ] Sub", out)
        self.assertIn("S", out)

    def test_comments_filters_system_events(self):
        stories = [
            {"resource_subtype": "comment_added", "text": "real comment",
             "created_by": {"name": "Dana"},
             "created_at": "2026-01-01T00:00:00.000Z"},
            {"resource_subtype": "due_date_changed", "text": "",
             "created_by": {"name": "Sysbot"},
             "created_at": "2026-01-01T00:00:00.000Z"},
        ]
        out = self._run(aslan.cmd_comments, make_args(gid="G", all=False), stories)
        self.assertIn("real comment", out)
        self.assertNotIn("Sysbot", out)


class ParserWiring(unittest.TestCase):
    def test_empty_string_assignee_delivered(self):
        # The set clear-semantics depend on argparse delivering "" vs None.
        ns = aslan.build_parser().parse_args(["set", "G", "--assignee", ""])
        self.assertEqual(ns.assignee, "")
        ns2 = aslan.build_parser().parse_args(["set", "G", "--name", "x"])
        self.assertIsNone(ns2.assignee)

    def test_notes_and_html_notes_mutually_exclusive(self):
        p = aslan.build_parser()
        for cmd in (["create", "N"], ["subtask", "P", "N"], ["set", "G"]):
            with self.assertRaises(SystemExit):
                p.parse_args(cmd + ["--notes", "a",
                                    "--html-notes", "<body>b</body>"])

    def test_html_notes_maps_to_dest(self):
        ns = aslan.build_parser().parse_args(
            ["create", "N", "--html-notes", "<body>b</body>"])
        self.assertEqual(ns.html_notes, "<body>b</body>")
        self.assertIsNone(ns.notes)

    def test_all_subcommands_parse(self):
        p = aslan.build_parser()
        argvs = [
            ["whoami"], ["my-tasks", "--open"], ["task", "G"],
            ["done", "G"], ["reopen", "G"], ["comment", "G", "hi"],
            ["due", "G", "2026-01-01"],
            ["create", "N", "--assignee", "me", "--goal", "X"],
            ["subtask", "P", "N"], ["search", "q"],
            ["projects"], ["projects", "q", "--all"], ["users", "q"],
            ["fields"], ["fields", "PROJ"], ["subtasks", "G"],
            ["comments", "G", "--all"], ["delete", "G", "--yes"],
            ["set", "G", "--name", "x"], ["add-project", "G", "P"],
            ["remove-project", "G", "P"], ["digest", "--days", "2"],
        ]
        for argv in argvs:
            ns = p.parse_args(argv)
            self.assertTrue(hasattr(ns, "fn"), argv)


if __name__ == "__main__":
    unittest.main()
