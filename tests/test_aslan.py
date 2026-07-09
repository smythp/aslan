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
    base = dict(name=None, notes=None, assignee=None, due=None, field=None,
                goal=None, parent=None, project=None, workspace="WS",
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


class DryRunOffline(unittest.TestCase):
    """Dry-run must never hit the network (except --goal, which must resolve)."""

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


class ParserWiring(unittest.TestCase):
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
