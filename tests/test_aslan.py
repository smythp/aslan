#!/usr/bin/env python3
"""Unit tests for aslan — stdlib unittest, no network.

Pure helpers are called directly; command functions run with `aslan.call` (and,
for goal resolution, `aslan._paged`) monkeypatched, so nothing here touches the
Asana API or needs a token. Run with:

    python3 -m unittest discover -s tests
    python3 tests/test_aslan.py
"""
import argparse
import io
import json
import os
import sys
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import aslan  # noqa: E402


def make_args(**over):
    """A namespace with every attribute the command functions may read."""
    base = dict(name=None, notes=None, html_notes=None, assignee=None, due=None,
                field=None, goal=None, parent=None, project=None, user=None,
                workspace="WS", gid="TASK", dry_run=False, json=False,
                yes=False, query=None, tag=None, create=False,
                all=False)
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


class NotesHtml(unittest.TestCase):
    """Every description goes out as html_notes; these pin both shapes.

    The expectations below were checked against the live Asana API, so a
    failure here means aslan drifted, not that Asana did.
    """

    def test_plain_text_is_escaped_and_wrapped(self):
        self.assertEqual(aslan._notes_html("A && B, a<b, 5>4"),
                         "<body>A &amp;&amp; B, a&lt;b, 5&gt;4</body>")

    def test_plain_text_keeps_quotes_and_newlines(self):
        # Escaping quotes would leak &#x27; into the description: Asana decodes
        # named entities but not numeric ones.
        self.assertEqual(aslan._notes_html("it's \"fine\"\n\ntwo"),
                         "<body>it's \"fine\"\n\ntwo</body>")

    def test_empty_notes_clears(self):
        self.assertEqual(aslan._notes_html(""), "<body></body>")

    def test_wrapped_markup_passes_through(self):
        m = '<body><h2>Recap</h2><a href="http://x">link</a></body>'
        self.assertEqual(aslan._notes_html(m), m)

    def test_p_and_br_are_rejected_with_the_fix(self):
        # aslan deliberately doesn't rewrite these. Asana inserts its own breaks
        # around headings, lists and quotes, so converting <p> correctly means
        # modelling its renderer — a document converter, not an Asana client.
        # Both spellings of <br> must behave the same.
        for markup, advice in (("<body><p>x</p></body>", "blank line"),
                               ("<body>a<br>b</body>", "literal newline"),
                               ("<body>a<br/>b</body>", "literal newline")):
            with self.assertRaises(SystemExit) as cm:
                aslan._notes_html(markup)
            self.assertIn(advice, str(cm.exception))

    def test_unsupported_tags_get_specific_advice(self):
        # The allowlist alone tells a caller what's legal, not what to do.
        for markup, advice in (("<body><div>x</div></body>", "literal newlines"),
                               ("<body><img src='x'/></body>", "attach it"),
                               ("<body><h4>x</h4></body>", "stop at <h3>"),
                               ("<body><del>x</del></body>", "<s>")):
            with self.assertRaises(SystemExit) as cm:
                aslan._notes_html(markup)
            self.assertIn(advice, str(cm.exception))

    def test_markup_is_passed_through_byte_for_byte(self):
        # The contract: markup in, markup out. Nothing is normalised — not
        # void-tag spelling, not entities, not whitespace — because normalising
        # is how the earlier version came to drop content silently.
        for markup in ("<body><h2>T</h2>Body text.</body>",
                       "<body><ul><li>a</li><li>b</li></ul></body>",
                       "<body><blockquote>quoted</blockquote>after</body>",
                       '<body><a href="https://x.com">b</a></body>',
                       "<body>a<hr>b</body>",
                       "<body>a<hr/>b</body>",
                       "<body>&#x27;q&#x27;</body>",
                       '<body><a href="https://x.com?a=1&amp;b=2">l</a></body>',
                       "<body><h2>T</h2>\n<ul><li>a</li></ul></body>"):
            self.assertEqual(aslan._notes_html(markup), markup)

    def test_unsupported_tag_names_itself(self):
        for bad, tag in (("<body><img src='x'/></body>", "<img>"),
                         ("<body><div>x</div></body>", "<div>"),
                         ("<body><del>x</del></body>", "<del>")):
            with self.assertRaises(SystemExit) as cm:
                aslan._notes_html(bad)
            self.assertIn(tag, str(cm.exception))

    def test_mis_nested_tags_are_named(self):
        # Asana answers mis-nesting with the same opaque parse error it gives an
        # unsupported tag, so the local check has to catch structure too.
        with self.assertRaises(SystemExit) as cm:
            aslan._notes_html("<body><strong><em>x</strong></em></body>")
        self.assertIn("nest", str(cm.exception))

    def test_unclosed_tag_is_named(self):
        with self.assertRaises(SystemExit) as cm:
            aslan._notes_html("<body><strong>x</body>")
        self.assertIn("strong", str(cm.exception))

    def test_bare_li_outside_a_list_is_rejected(self):
        # Verified against the live API: Asana rejects a list item with no list.
        with self.assertRaises(SystemExit) as cm:
            aslan._notes_html("<body><li>x</li></body>")
        self.assertIn("<li>", str(cm.exception))
        # ...but the same tag inside a list is fine.
        self.assertEqual(aslan._notes_html("<body><ul><li>x</li></ul></body>"),
                         "<body><ul><li>x</li></ul></body>")

    def test_markup_with_a_prolog_is_rejected_not_escaped(self):
        # A comment/<!DOCTYPE>/PI before the wrapper is still markup. Escaping
        # it into literal text would silently change what the caller meant, and
        # Asana rejects it anyway (html_lacks_body).
        for markup in ("<!--c--><body>x</body>",
                       "<!DOCTYPE x><body>x</body>",
                       "<?pi x?><body>x</body>"):
            with self.assertRaises(SystemExit) as cm:
                aslan._notes_html(markup)
            self.assertIn("<body> element alone", str(cm.exception))

    def test_non_lowercase_closing_wrapper_says_so(self):
        with self.assertRaises(SystemExit) as cm:
            aslan._notes_html("<body>x</BODY>")
        self.assertIn("lowercase </body>", str(cm.exception))

    def test_uppercase_tags_are_left_to_asana(self):
        # Measured: Asana accepts <STRONG>x</STRONG> and even <STRONG>x</strong>,
        # normalising both to lowercase. Rejecting them locally would refuse
        # markup the API takes — a false rejection is worse than a missed catch.
        for markup in ("<body><STRONG>x</STRONG></body>",
                       "<body><STRONG>x</strong></body>"):
            self.assertEqual(aslan._notes_html(markup), markup)

    def test_content_after_body_is_named_accurately(self):
        # The body does close here; saying it doesn't sends the caller after the
        # wrong problem.
        with self.assertRaises(SystemExit) as cm:
            aslan._notes_html("<body>x</body>tail")
        self.assertIn("after </body>", str(cm.exception))

    def test_more_than_one_body_is_rejected(self):
        for markup in ("<body>x</body><body>y</body>",
                       "<body><body>x</body></body>"):
            with self.assertRaises(SystemExit) as cm:
                aslan._notes_html(markup)
            self.assertIn("single <body>", str(cm.exception))

    def test_stray_closing_tag_is_reported(self):
        with self.assertRaises(SystemExit) as cm:
            aslan._notes_html("<body>x</div></body>")
        self.assertIn("div", str(cm.exception).lower())

    def test_whitespace_between_tags_is_preserved_verbatim(self):
        # Pretty-printed converter output must survive untouched now that
        # nothing rewrites spacing.
        markup = "<body><h2>T</h2>\n<ul><li>a</li></ul></body>"
        self.assertEqual(aslan._notes_html(markup), markup)

    def test_constructs_asana_rejects_are_named_not_dropped(self):
        # Each is rejected by the live API, and each arrives on a different
        # HTMLParser callback. Miss a callback and the construct reaches Asana
        # unchecked, producing exactly the opaque parse error this validator
        # exists to pre-empt — so all four are covered, not just CDATA.
        for markup, expected in (
                ("<body>a<!--c-->b</body>", "comment"),
                ("<body><?pi x?>b</body>", "processing instruction"),
                ("<body><!DOCTYPE x>b</body>", "DOCTYPE"),
                ("<body><![CDATA[x]]></body>", "CDATA"),
                ('<body><a href="x" href="y">z</a></body>', "duplicate href"),
                ("<body><a href>z</a></body>", 'href="..."')):
            with self.assertRaises(SystemExit) as cm:
                aslan._notes_html(markup)
            self.assertIn(expected, str(cm.exception))

    def test_non_bare_body_wrapper_is_an_error_not_silent_text(self):
        # Asana rejects <body >, <BODY> and <body class="x"> alike. Escaping
        # them into literal text would silently discard the caller's markup.
        for bad in ('<body >x</body>', '<BODY>x</BODY>', '<body id="a">x</body>'):
            with self.assertRaises(SystemExit) as cm:
                aslan._notes_html(bad)
            self.assertIn("bare lowercase", str(cm.exception))

    def test_unclosed_body_is_rejected(self):
        with self.assertRaises(SystemExit):
            aslan._notes_html("<body>unclosed")

    def test_bare_fragment_is_treated_as_text_not_markup(self):
        # No <body> wrapper means the caller meant text, so tags land literally
        # rather than silently becoming markup.
        self.assertEqual(aslan._notes_html("<h2>Hi</h2>"),
                         "<body>&lt;h2&gt;Hi&lt;/h2&gt;</body>")

    def test_bare_ampersand_in_markup_is_left_alone(self):
        # Measured: Asana accepts a bare & and escapes it itself, so touching
        # the caller's content here would be a rewrite that buys nothing.
        self.assertEqual(aslan._notes_html("<body><b>A & B</b></body>"),
                         "<body><b>A & B</b></body>")

    def test_bare_less_than_in_markup_is_rejected(self):
        # A bare < is the one Asana genuinely can't parse.
        with self.assertRaises(SystemExit) as cm:
            aslan._notes_html("<body>a < b</body>")
        self.assertIn("&lt;", str(cm.exception))

    def test_deliberate_entities_survive(self):
        self.assertEqual(aslan._notes_html("<body>a &amp; b</body>"),
                         "<body>a &amp; b</body>")


class BaseBody(unittest.TestCase):
    def test_me_routing(self):
        with mock.patch.object(aslan, "ME", "USERGID"):
            b = aslan._base_body(make_args(name="N", assignee="me"))
        self.assertEqual(b["assignee"], "USERGID")

    def test_assignee_passthrough(self):
        b = aslan._base_body(make_args(name="N", assignee="999"))
        self.assertEqual(b["assignee"], "999")

    def test_drops_unset_notes(self):
        b = aslan._base_body(make_args(name="N", notes=None, due=None,
                                       field=None))
        self.assertEqual(b, {"name": "N"})

    def test_empty_notes_is_sent_not_dropped(self):
        # Presence, not truthiness: --notes "" means an empty description on
        # create for the same reason it does on set.
        b = aslan._base_body(make_args(name="N", notes="", due=None,
                                       field=None))
        self.assertEqual(b, {"name": "N", "html_notes": "<body></body>"})

    def test_includes_set_fields(self):
        b = aslan._base_body(make_args(name="N", notes="hi", due="2026-01-02",
                                       field=["9:8"]))
        self.assertEqual(b, {"name": "N", "html_notes": "<body>hi</body>",
                             "due_on": "2026-01-02",
                             "custom_fields": {"9": "8"}})

    def test_notes_always_go_out_as_html(self):
        b = aslan._base_body(make_args(name="N", notes="plain"))
        self.assertEqual(b, {"name": "N", "html_notes": "<body>plain</body>"})
        self.assertNotIn("notes", b)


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
            self.assertEqual(aslan._resolve_user("WS", "me"), "MEGID")

    def test_resolve_user_gid_passthrough(self):
        self.assertEqual(aslan._resolve_user("WS", "999"), "999")

    def test_resolve_user_name(self):
        with mock.patch.object(aslan, "_typeahead",
                               lambda *a, **k: [{"gid": "U", "name": "Dana"}]):
            self.assertEqual(aslan._resolve_user("WS", "Dana"), "U")

    def test_resolve_user_name_needs_workspace(self):
        with self.assertRaises(SystemExit):
            aslan._resolve_user("", "Dana")

    def test_resolve_project_gid_passthrough(self):
        self.assertEqual(aslan._resolve_project("WS", "123"), "123")

    def test_resolve_project_name_needs_workspace(self):
        with self.assertRaises(SystemExit):
            aslan._resolve_project("", "Website")

    def test_resolve_tag_gid_passes_without_typeahead(self):
        with mock.patch.object(aslan, "_typeahead",
                               side_effect=AssertionError("lookup")):
            self.assertEqual(aslan._resolve_tag("WS", " 123 "),
                             {"gid": "123", "name": "123"})

    def test_resolve_tag_exact_wins_and_lone_fuzzy_resolves(self):
        candidates = [{"gid": "1", "name": "Icebox"},
                      {"gid": "2", "name": "Icebox later"}]
        with mock.patch.object(aslan, "_typeahead", return_value=candidates):
            self.assertEqual(aslan._resolve_tag("WS", "icebox")["gid"], "1")
        with mock.patch.object(aslan, "_typeahead",
                               return_value=[{"gid": "2", "name": "Icebox"}]):
            self.assertEqual(aslan._resolve_tag("WS", "ice")["gid"], "2")

    def test_resolve_tag_miss_and_ambiguity_error(self):
        calls = []

        def miss(method, path, params=None, body=None, soft=False):
            calls.append((method, path, params, body))
            return {"data": []}

        with mock.patch.object(aslan, "call", miss):
            with self.assertRaises(SystemExit):
                aslan._resolve_tag("WS", "missing")
        self.assertEqual(calls, [
            ("GET", "/workspaces/WS/typeahead",
             {"resource_type": "tag", "query": "missing",
              "opt_fields": "name", "count": 20}, None)])
        fuzzy = [{"gid": "1", "name": "Icebox one"},
                 {"gid": "2", "name": "Icebox two"}]
        with mock.patch.object(aslan, "_typeahead", return_value=fuzzy):
            with self.assertRaises(SystemExit):
                aslan._resolve_tag("WS", "Icebox")

    def test_resolve_tag_case_only_duplicates_are_ambiguous(self):
        matches = [{"gid": "1", "name": "Icebox"},
                   {"gid": "2", "name": "icebox"}]
        with mock.patch.object(aslan, "_typeahead", return_value=matches):
            with self.assertRaises(SystemExit) as cm:
                aslan._resolve_tag("WS", "Icebox")
        self.assertIn("Pass a gid", str(cm.exception))

    def test_resolve_tag_name_needs_workspace_and_blank_fails(self):
        with self.assertRaises(SystemExit):
            aslan._resolve_tag(None, "Icebox")
        with self.assertRaises(SystemExit):
            aslan._resolve_tag("WS", "   ")

    def test_resolve_tag_create_miss_scans_exhaustively(self):
        with mock.patch.multiple(aslan, _typeahead=lambda *a, **k: [],
                                 _paged=lambda *a, **k: []):
            self.assertIsNone(aslan._resolve_tag("WS", "Icebox", create=True))

    def test_resolve_tag_create_reuses_exhaustive_exact(self):
        with mock.patch.multiple(
                aslan, _typeahead=lambda *a, **k: [],
                _paged=lambda *a, **k: [{"gid": " T9 ", "name": "icebox"}]):
            self.assertEqual(aslan._resolve_tag("WS", "Icebox", create=True),
                             {"gid": "T9", "name": "icebox"})

    def test_resolve_tag_create_rejects_duplicate_exhaustive_exact(self):
        tags = [{"gid": "1", "name": "Icebox"},
                {"gid": "2", "name": "icebox"}]
        with mock.patch.multiple(aslan, _typeahead=lambda *a, **k: [],
                                 _paged=lambda *a, **k: tags):
            with self.assertRaises(SystemExit):
                aslan._resolve_tag("WS", "Icebox", create=True)

    def test_resolve_tag_rejects_blank_and_normalizes_padded_asana_gid(self):
        with mock.patch.object(aslan, "_typeahead",
                               return_value=[{"gid": " ", "name": "Icebox"}]):
            with self.assertRaises(SystemExit):
                aslan._resolve_tag("WS", "Icebox")
        with mock.patch.object(aslan, "_typeahead",
                               return_value=[{"gid": " T9 ", "name": "Icebox"}]):
            self.assertEqual(aslan._resolve_tag("WS", "Icebox")["gid"], "T9")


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

    def test_create_sends_html_notes(self):
        aslan.cmd_create(make_args(name="T", workspace="WS",
                                   notes="<body>hi</body>"))
        self.assertEqual(self.calls[-1][3]["html_notes"], "<body>hi</body>")
        self.assertNotIn("notes", self.calls[-1][3])

    def test_set_sends_html_notes(self):
        aslan.cmd_set(make_args(gid="G", notes="<body>hi</body>"))
        method, path, _params, body = self.calls[-1]
        self.assertEqual((method, path), ("PUT", "/tasks/G"))
        self.assertEqual(body, {"html_notes": "<body>hi</body>"})

    def test_task_json_passes_through_raw_followers(self):
        # The human view renders a collaborators block; --json must carry the
        # raw array, since that's what an agent reads back to edit.
        payload = {"gid": "G", "name": "T",
                   "followers": [{"gid": "U1", "name": "Dana"}]}

        def fake(method, path, params=None, body=None, soft=False):
            self.calls.append((method, path, params, body))
            return {"data": payload}

        buf = io.StringIO()
        with mock.patch.object(aslan, "call", fake), redirect_stdout(buf):
            aslan.cmd_task(make_args(gid="G", json=True))
        self.assertEqual(json.loads(buf.getvalue())["followers"],
                         [{"gid": "U1", "name": "Dana"}])

    def test_task_reads_back_html_notes(self):
        # The round trip this change exists to close: drop html_notes from
        # opt_fields and an agent editing a description silently loses markup.
        aslan.cmd_task(make_args(gid="G", json=True))
        _method, path, params, _body = self.calls[-1]
        self.assertEqual(path, "/tasks/G")
        self.assertIn("html_notes", params["opt_fields"])
        self.assertIn("notes", params["opt_fields"])

    def test_html_notes_alias_feeds_the_same_field(self):
        # Kept working so existing scripts don't break, but it writes exactly
        # what --notes would.
        err = io.StringIO()
        with redirect_stderr(err):
            aslan.cmd_create(make_args(name="T", workspace="WS",
                                       html_notes="<body>hi</body>"))
        self.assertEqual(self.calls[-1][3]["html_notes"], "<body>hi</body>")
        self.assertIn("deprecated", err.getvalue())

        err = io.StringIO()
        with redirect_stderr(err):
            aslan.cmd_set(make_args(gid="G", html_notes="plain text"))
        self.assertEqual(self.calls[-1][3],
                         {"html_notes": "<body>plain text</body>"})

    def test_notes_and_html_notes_together_is_an_error(self):
        # A caller passing both doesn't know which body it's sending.
        for fn, args in ((aslan.cmd_create,
                          make_args(name="N", workspace="WS", notes="a",
                                    html_notes="<body>b</body>")),
                         (aslan.cmd_set,
                          make_args(gid="G", notes="a",
                                    html_notes="<body>b</body>"))):
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    fn(args)
            self.assertIn("same field", str(cm.exception))
        self.assertEqual(self.calls, [])

    def test_set_empty_notes_clears_description(self):
        aslan.cmd_set(make_args(gid="G", notes=""))
        self.assertEqual(self.calls[-1][3], {"html_notes": "<body></body>"})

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

    def test_add_collaborator_endpoint_and_body(self):
        with mock.patch.object(aslan, "ME", "MEGID"):
            aslan.cmd_add_collaborator(make_args(gid="G", user=["me"]))
        # The task-name prefetch, then the write — same order as add-project.
        self.assertEqual(self.calls[0][:2], ("GET", "/tasks/G"))
        method, path, _params, body = self.calls[-1]
        self.assertEqual((method, path), ("POST", "/tasks/G/addFollowers"))
        self.assertEqual(body, {"followers": ["MEGID"]})

    def test_remove_collaborator_endpoint_and_body(self):
        aslan.cmd_remove_collaborator(make_args(gid="G", user=["12345"]))
        method, path, _params, body = self.calls[-1]
        self.assertEqual((method, path), ("POST", "/tasks/G/removeFollowers"))
        self.assertEqual(body, {"followers": ["12345"]})

    def test_add_collaborator_resolves_names_preserving_order(self):
        seen = []

        def fake_typeahead(workspace, rtype, query, *a, **k):
            seen.append((rtype, query))
            return [{"gid": "U9", "name": "Dana"}]

        with mock.patch.multiple(aslan, ME="MEGID",
                                 _typeahead=fake_typeahead):
            aslan.cmd_add_collaborator(
                make_args(gid="G", user=["12345", " Dana ", "me"]))
        self.assertEqual(self.calls[-1][3],
                         {"followers": ["12345", "U9", "MEGID"]})
        # Only the name needed resolving: the gid and "me" short-circuit, and
        # the name is stripped before it's sent to typeahead.
        self.assertEqual(seen, [("user", "Dana")])

    def test_add_collaborator_gid_skips_typeahead(self):
        with mock.patch.object(aslan, "_typeahead", self._boom_typeahead):
            aslan.cmd_add_collaborator(make_args(gid="G", user=["12345"]))
        self.assertEqual(self.calls[-1][3], {"followers": ["12345"]})

    def test_collaborator_blank_user_makes_no_call(self):
        # An unset shell variable must be refused before any network, not sent
        # as an empty typeahead query.
        for bad in ([""], ["   "], ["12345", ""]):
            with self.assertRaises(SystemExit):
                aslan.cmd_add_collaborator(make_args(gid="G", user=bad))
            self.assertEqual(self.calls, [])

    def test_collaborator_blank_task_gid_makes_no_call(self):
        # An unset "$TASK" would otherwise build /tasks//addFollowers, which
        # under --dry-run printed a malformed preview and exited 0 as if fine.
        for fn in (aslan.cmd_add_collaborator, aslan.cmd_remove_collaborator):
            for bad in ("", "   "):
                with self.assertRaises(SystemExit):
                    fn(make_args(gid=bad, user=["111"]))
                with self.assertRaises(SystemExit):
                    fn(make_args(gid=bad, user=["111"], dry_run=True))
        self.assertEqual(self.calls, [])

    def test_project_membership_blank_task_gid_makes_no_call(self):
        # Same guard, same reason — the hole was repo-wide, not new here.
        for fn in (aslan.cmd_add_project, aslan.cmd_remove_project):
            with self.assertRaises(SystemExit):
                fn(make_args(gid="", project="123", dry_run=True))
        self.assertEqual(self.calls, [])

    def test_my_tasks_and_digest_also_refuse_a_blank_asana_user(self):
        # These read ME directly instead of going through _resolve_user, so an
        # earlier fix to the resolver alone left them sending an empty assignee.
        for fn in (aslan.cmd_my_tasks, aslan.cmd_digest):
            with mock.patch.object(aslan, "ME", "  "):
                with self.assertRaises(SystemExit) as cm:
                    fn(make_args(workspace="WS", open=False, days=7,
                                 comments_only=False))
                self.assertIn("ASANA_USER", str(cm.exception))
        self.assertEqual(self.calls, [])

    def test_blank_asana_user_is_refused_not_sent(self):
        # $ASANA_USER never passes through argparse, so an exported-but-empty
        # override reached the wire as an empty user id.
        for bad in ("", "   "):
            with mock.patch.object(aslan, "ME", bad):
                with self.assertRaises(SystemExit) as cm:
                    aslan._resolve_user("WS", "me")
                self.assertIn("ASANA_USER", str(cm.exception))

    def test_goal_field_gid_from_asana_is_validated(self):
        # The third place a gid arrives from Asana rather than the caller. It
        # had the guard but no test: removing it here alone left the suite
        # green, which is exactly the gap mutation testing is supposed to close.
        blank = {"gid": "", "name": "Goal", "resource_subtype": "text"}
        with mock.patch.object(aslan, "_resolve_goal_field", lambda ws: blank):
            with self.assertRaises(SystemExit) as cm:
                aslan._goal_custom_field("WS", "Lead the Category")
            self.assertIn("no id", str(cm.exception))
        padded = {"gid": "  F9  ", "name": "Goal", "resource_subtype": "text"}
        with mock.patch.object(aslan, "_resolve_goal_field", lambda ws: padded):
            self.assertEqual(aslan._goal_custom_field("WS", "Lead"),
                             {"F9": "Lead"})

    def test_resolved_gid_refuses_empty_and_strips_padding(self):
        # A gid from Asana, not from the caller. An empty one is silently
        # destructive rather than merely wrong: assignee "" unassigns.
        with mock.patch.object(aslan, "_typeahead",
                               lambda *a, **k: [{"gid": "", "name": "Dana"}]):
            with self.assertRaises(SystemExit) as cm:
                aslan._resolve_user("WS", "Dana")
            self.assertIn("no id", str(cm.exception))
        with mock.patch.object(aslan, "_typeahead",
                               lambda *a, **k: [{"gid": " U9 ", "name": "Dana"}]):
            self.assertEqual(aslan._resolve_user("WS", "Dana"), "U9")

    def test_resolved_gid_guard_covers_the_lone_match_branch(self):
        # _pick_one returns a gid from two places. The one above is the exact
        # name match; this is the sole-candidate fallback, where the query does
        # NOT equal the name — so an assertion using a matching name misses it.
        with mock.patch.object(aslan, "_typeahead",
                               lambda *a, **k: [{"gid": "", "name": "Dana S"}]):
            with self.assertRaises(SystemExit) as cm:
                aslan._resolve_user("WS", "Dan")
            self.assertIn("no id", str(cm.exception))
        with mock.patch.object(aslan, "_typeahead",
                               lambda *a, **k: [{"gid": " U9 ", "name": "Dana S"}]):
            self.assertEqual(aslan._resolve_user("WS", "Dan"), "U9")

    def test_custom_field_gid_is_stripped(self):
        # --field GID:VALUE hides an identifier inside a composite argument, so
        # parser introspection can't see it; it needs its own assertion.
        self.assertEqual(aslan._custom_fields(["  F9  :VALUE"]),
                         {"F9": "VALUE"})
        self.assertEqual(aslan._custom_fields(["F9:  spaced value  "]),
                         {"F9": "  spaced value  "})
        for bad in ("   :V", ":V"):
            with self.assertRaises(SystemExit):
                aslan._custom_fields([bad])

    def test_resolve_user_strips_before_deciding_gid_or_name(self):
        # A padded gid used to miss the gid check and get sent to typeahead as
        # a name; --assignee can't use the parser boundary because "" clears.
        self.assertEqual(aslan._resolve_user("WS", "  456  "), "456")
        with mock.patch.object(aslan, "ME", "789"):
            self.assertEqual(aslan._resolve_user("WS", "  me  "), "789")
        with self.assertRaises(SystemExit):
            aslan._resolve_user("WS", "   ")

    def test_resolve_project_strips_and_refuses_blank(self):
        self.assertEqual(aslan._resolve_project("WS", "  456  "), "456")
        with self.assertRaises(SystemExit):
            aslan._resolve_project("WS", "   ")

    def test_padded_asana_user_is_stripped(self):
        with mock.patch.object(aslan, "ME", "  456  "):
            self.assertEqual(aslan._resolve_user("WS", "me"), "456")

    def test_padded_task_gid_is_cleaned_everywhere_not_just_the_write(self):
        # The cleaned gid used to reach only the write, so a padded value sent
        # a malformed preflight GET /tasks/ 123 / before a correct POST.
        for fn, extra in ((aslan.cmd_add_collaborator, {"user": ["456"]}),
                          (aslan.cmd_remove_collaborator, {"user": ["456"]}),
                          (aslan.cmd_add_project, {"project": "789"}),
                          (aslan.cmd_remove_project, {"project": "789"})):
            self.calls.clear()
            run(fn, make_args(gid="  123  ", **extra))
            for _method, path, _params, _body in self.calls:
                self.assertNotIn(" ", path, f"{fn.__name__} sent {path!r}")

    def test_add_collaborator_human_output_one_per_line(self):
        with mock.patch.object(aslan, "call",
                               lambda *a, **k: {"data": {"gid": "G",
                                                         "name": "Ship it"}}):
            out = run(aslan.cmd_add_collaborator,
                      make_args(gid="G", user=["111", "222"]))
        self.assertEqual(out.splitlines(),
                         ["task: Ship it  G",
                          "added collaborator  111  G",
                          "added collaborator  222  G"])

    def test_remove_collaborator_human_output_says_removed(self):
        with mock.patch.object(aslan, "call",
                               lambda *a, **k: {"data": {"gid": "G",
                                                         "name": "Ship it"}}):
            out = run(aslan.cmd_remove_collaborator,
                      make_args(gid="G", user=["111"]))
        self.assertIn("removed collaborator  111  G", out)

    def test_add_collaborator_json_envelope(self):
        import json
        with mock.patch.multiple(
                aslan, ME="MEGID",
                call=lambda *a, **k: {"data": {"gid": "G", "name": "Ship it"}}):
            out = run(aslan.cmd_add_collaborator,
                      make_args(gid="G", user=["me", "222"], json=True))
        self.assertEqual(json.loads(out),
                         {"gid": "G", "added_collaborators": ["MEGID", "222"],
                          "name": "Ship it"})

    def test_remove_collaborator_json_envelope(self):
        import json
        with mock.patch.object(
                aslan, "call",
                lambda *a, **k: {"data": {"gid": "G", "name": "Ship it"}}):
            out = run(aslan.cmd_remove_collaborator,
                      make_args(gid="G", user=["222"], json=True))
        self.assertEqual(json.loads(out),
                         {"gid": "G", "removed_collaborators": ["222"],
                          "name": "Ship it"})

    def _tag_calls(self, fn, tag="123", task_tags=None, **kwargs):
        self.calls.clear()

        def fake(method, path, params=None, body=None, soft=False):
            self.calls.append((method, path, params, body))
            if method == "GET" and path == "/tasks/G":
                return {"data": {"gid": "G", "name": "Ship it",
                                 "tags": task_tags or []}}
            return {"data": {}}

        with mock.patch.object(aslan, "call", fake):
            return run(fn, make_args(gid="G", tag=tag, **kwargs))

    def test_tag_absent_to_present_endpoint_body_order_and_output(self):
        out = self._tag_calls(aslan.cmd_tag)
        self.assertEqual(self.calls, [
            ("GET", "/tasks/G", {"opt_fields": "name,tags.name"}, None),
            ("POST", "/tasks/G/addTag", None, {"tag": "123"})])
        self.assertEqual(out.splitlines(), [
            "before: [ ] 123  123  on Ship it  G",
            "after:  [x] 123  123  on Ship it  G"])

    def test_untag_present_to_absent_endpoint_body_order_and_output(self):
        out = self._tag_calls(
            aslan.cmd_untag, task_tags=[{"gid": "123", "name": "icebox"}])
        self.assertEqual(self.calls[-1],
                         ("POST", "/tasks/G/removeTag", None, {"tag": "123"}))
        self.assertEqual(out.splitlines(), [
            "before: [x] icebox  123  on Ship it  G",
            "after:  [ ] icebox  123  on Ship it  G"])

    def test_tag_and_untag_noops_do_not_mutate(self):
        out = self._tag_calls(
            aslan.cmd_tag, task_tags=[{"gid": "123", "name": "icebox"}])
        self.assertEqual([c[0] for c in self.calls], ["GET"])
        self.assertTrue(out.rstrip().endswith("(unchanged)"))
        out = self._tag_calls(aslan.cmd_untag, task_tags=[])
        self.assertEqual([c[0] for c in self.calls], ["GET"])
        self.assertIn("before: [ ]", out)
        self.assertIn("after:  [ ]", out)
        self.assertTrue(out.rstrip().endswith("(unchanged)"))

    def test_tag_json_envelopes_changed_and_unchanged(self):
        out = self._tag_calls(aslan.cmd_tag, json=True)
        self.assertEqual(json.loads(out), {
            "gid": "G", "name": "Ship it",
            "tag": {"gid": "123", "name": "123"},
            "before": False, "after": True, "changed": True,
            "created_tag": False})
        out = self._tag_calls(aslan.cmd_untag, json=True)
        self.assertFalse(json.loads(out)["changed"])

    def test_tag_name_resolution_succeeds_and_gid_skips_typeahead(self):
        with mock.patch.object(
                aslan, "_typeahead",
                return_value=[{"gid": "T9", "name": "Icebox"}]):
            self._tag_calls(aslan.cmd_tag, tag="icebox")
        self.assertEqual(self.calls[-1][3], {"tag": "T9"})
        with mock.patch.object(aslan, "_typeahead",
                               side_effect=AssertionError("lookup")):
            self._tag_calls(aslan.cmd_tag, tag="123")

    def test_tag_create_happens_after_preflight_then_adds_returned_gid(self):
        self.calls.clear()

        def fake(method, path, params=None, body=None, soft=False):
            self.calls.append((method, path, params, body))
            if path == "/tasks/G":
                return {"data": {"gid": "G", "name": "Ship it", "tags": []}}
            if path == "/tags":
                return {"data": {"gid": " NEW ", "name": "Icebox"}}
            return {"data": {}}

        with mock.patch.multiple(aslan, call=fake,
                                 _typeahead=lambda *a, **k: [],
                                 _paged=lambda *a, **k: []):
            out = run(aslan.cmd_tag,
                      make_args(gid="G", tag=" Icebox ", create=True))
        self.assertEqual(self.calls, [
            ("GET", "/tasks/G", {"opt_fields": "name,tags.name"}, None),
            ("POST", "/tags", {"opt_fields": "name"},
             {"name": "Icebox", "workspace": "WS"}),
            ("POST", "/tasks/G/addTag", None, {"tag": "NEW"})])
        self.assertEqual(out.splitlines()[0], "created tag  Icebox  NEW")

    def test_tag_create_json_reports_created_tag(self):
        def fake(method, path, params=None, body=None, soft=False):
            if path == "/tasks/G":
                return {"data": {"name": "Ship it", "tags": []}}
            if path == "/tags":
                return {"data": {"gid": "NEW", "name": "Icebox"}}
            return {"data": {}}

        with mock.patch.multiple(aslan, call=fake,
                                 _typeahead=lambda *a, **k: [],
                                 _paged=lambda *a, **k: []):
            payload = json.loads(run(
                aslan.cmd_tag,
                make_args(gid="G", tag="Icebox", create=True, json=True)))
        self.assertEqual(payload, {
            "gid": "G", "name": "Ship it",
            "tag": {"gid": "NEW", "name": "Icebox"},
            "before": False, "after": True, "changed": True,
            "created_tag": True})

    def test_tag_create_rejects_blank_returned_gid_before_add(self):
        def fake(method, path, params=None, body=None, soft=False):
            self.calls.append((method, path, params, body))
            if path == "/tasks/G":
                return {"data": {"name": "Ship it", "tags": []}}
            return {"data": {"gid": " ", "name": "Icebox"}}

        with mock.patch.multiple(aslan, call=fake,
                                 _typeahead=lambda *a, **k: [],
                                 _paged=lambda *a, **k: []):
            with self.assertRaises(SystemExit):
                aslan.cmd_tag(make_args(gid="G", tag="Icebox", create=True))
        self.assertNotIn("/tasks/G/addTag", [c[1] for c in self.calls])

    def test_tag_preflight_failure_cannot_create(self):
        self.calls.clear()

        def fail_preflight(method, path, params=None, body=None, soft=False):
            self.calls.append((method, path, params, body))
            if method == "GET" and path == "/tasks/G":
                raise SystemExit("no access")
            return {"data": []}

        with mock.patch.object(aslan, "call", fail_preflight):
            with self.assertRaises(SystemExit):
                aslan.cmd_tag(make_args(gid="G", tag="Icebox", create=True))
        self.assertEqual(self.calls, [
            ("GET", "/workspaces/WS/typeahead",
             {"resource_type": "tag", "query": "Icebox",
              "opt_fields": "name", "count": 20}, None),
            ("GET", "/tags",
             {"workspace": "WS", "opt_fields": "name", "limit": 100},
             None),
            ("GET", "/tasks/G", {"opt_fields": "name,tags.name"}, None)])

    def test_tag_create_reuses_exhaustive_hit_without_creating(self):
        with mock.patch.multiple(
                aslan, _typeahead=lambda *a, **k: [],
                _paged=lambda *a, **k: [{"gid": "T9", "name": "icebox"}]):
            self._tag_calls(aslan.cmd_tag, tag="Icebox", create=True)
        self.assertEqual([c[1] for c in self.calls],
                         ["/tasks/G", "/tasks/G/addTag"])
        self.assertEqual(self.calls[-1][3], {"tag": "T9"})

    def test_tag_create_exhaustive_ambiguity_fails_before_task_or_write(self):
        tags = [{"gid": "1", "name": "Icebox"},
                {"gid": "2", "name": "icebox"}]
        with mock.patch.multiple(aslan, _typeahead=lambda *a, **k: [],
                                 _paged=lambda *a, **k: tags):
            with self.assertRaises(SystemExit):
                aslan.cmd_tag(make_args(gid="G", tag="Icebox", create=True))
        self.assertEqual(self.calls, [])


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

    def test_addcollaborator_dry_run_no_network(self):
        with mock.patch.object(aslan, "call", self._boom):
            out = run(aslan.cmd_add_collaborator,
                      make_args(gid="G", user=["111", "222"], dry_run=True))
        self.assertEqual(
            out.strip(),
            "# dry-run: POST /tasks/G/addFollowers  followers=111,222")

    def test_removecollaborator_dry_run_no_network(self):
        with mock.patch.object(aslan, "call", self._boom):
            out = run(aslan.cmd_remove_collaborator,
                      make_args(gid="G", user=["111"], dry_run=True))
        self.assertIn("removeFollowers", out)

    def test_addcollaborator_dry_run_json_is_parseable(self):
        import json
        with mock.patch.object(aslan, "call", self._boom):
            out = run(aslan.cmd_add_collaborator,
                      make_args(gid="G", user=["111", "222"], dry_run=True,
                                json=True))
        self.assertEqual(json.loads(out),
                         {"dry_run": True, "method": "POST",
                          "path": "/tasks/G/addFollowers",
                          "body": {"followers": ["111", "222"]}})

    def test_addcollaborator_dry_run_resolves_name_but_no_write(self):
        # Same documented exception as --assignee: a name costs one read to
        # resolve, so the preview shows the gid that would be sent.
        import json
        with mock.patch.multiple(
                aslan,
                _typeahead=lambda *a, **k: [{"gid": "U9", "name": "Dana"}],
                call=self._boom):
            out = run(aslan.cmd_add_collaborator,
                      make_args(gid="G", user=["Dana"], dry_run=True,
                                json=True))
        self.assertEqual(json.loads(out)["body"], {"followers": ["U9"]})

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

    def test_tag_gid_dry_runs_are_offline_and_json_parses(self):
        for fn, op in ((aslan.cmd_tag, "addTag"),
                       (aslan.cmd_untag, "removeTag")):
            calls = []
            with mock.patch.object(
                    aslan, "call",
                    lambda method, path, params=None, body=None, soft=False:
                    calls.append((method, path, params, body))):
                out = run(fn, make_args(gid="G", tag="123", dry_run=True))
            self.assertEqual(calls, [])
            self.assertEqual(out.strip(),
                             f"# dry-run: POST /tasks/G/{op}  tag=123")
            calls = []
            with mock.patch.object(
                    aslan, "call",
                    lambda method, path, params=None, body=None, soft=False:
                    calls.append((method, path, params, body))):
                payload = json.loads(run(
                    fn, make_args(gid="G", tag="123", dry_run=True, json=True)))
            self.assertEqual(calls, [])
            self.assertEqual(payload["body"], {"tag": "123"})

    def test_tag_name_dry_run_only_resolves(self):
        calls = []

        def fake(method, path, params=None, body=None, soft=False):
            calls.append((method, path, params, body))
            return {"data": [{"gid": "T9", "name": "Icebox"}]}

        with mock.patch.object(aslan, "call", fake):
            out = run(aslan.cmd_tag,
                      make_args(gid="G", tag="Icebox", dry_run=True))
        self.assertEqual(calls, [
            ("GET", "/workspaces/WS/typeahead",
             {"resource_type": "tag", "query": "Icebox",
              "opt_fields": "name", "count": 20}, None)])
        self.assertIn("tag=T9", out)

    def test_tag_create_dry_run_emits_dependent_operations_without_posting(self):
        expected_calls = [
            ("GET", "/workspaces/WS/typeahead",
             {"resource_type": "tag", "query": "Icebox",
              "opt_fields": "name", "count": 20}, None),
            ("GET", "/tags",
             {"workspace": "WS", "opt_fields": "name", "limit": 100},
             None),
        ]

        def run_dry(args):
            calls = []

            def fake(method, path, params=None, body=None, soft=False):
                calls.append((method, path, params, body))
                return {"data": []}

            with mock.patch.object(aslan, "call", fake):
                output = run(aslan.cmd_tag, args)
            self.assertEqual(calls, expected_calls)
            return output

        out = run_dry(
            make_args(gid="G", tag=" Icebox ", create=True, dry_run=True))
        self.assertIn("operation 1: POST /tags", out)
        self.assertIn('"name": "Icebox"', out)
        self.assertIn("<gid returned by operation 1>", out)
        payload = json.loads(run_dry(
            make_args(gid="G", tag="Icebox", create=True,
                      dry_run=True, json=True)))
        self.assertEqual(len(payload["operations"]), 2)
        self.assertEqual(payload["operations"][1]["depends_on"], 1)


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

    def test_whoami_lists_workspaces_after_the_owner_line(self):
        # A new user has to find their workspace gid somewhere, and the Asana
        # UI never shows it; whoami is where the quick start sends them.
        seen = []

        def fake_call(method, path, params=None, **kw):
            seen.append((method, path, params))
            return {"data": {"gid": "U1", "name": "Dana Scully",
                             "email": "dana@example.com",
                             "workspaces": [{"gid": "WS", "name": "Example"}]}}
        with mock.patch.object(aslan, "call", fake_call):
            out = run(aslan.cmd_whoami, make_args())
        self.assertEqual(seen, [("GET", "/users/me",
                                 {"opt_fields": "name,email,workspaces.name"})])
        self.assertEqual(out.splitlines(),
                         ["Dana Scully  U1  dana@example.com",
                          "workspaces:", "  Example  WS"])

    def test_whoami_without_workspaces_is_just_the_owner_line(self):
        def fake_call(method, path, params=None, **kw):
            return {"data": {"gid": "U1", "name": "Dana Scully",
                             "email": "dana@example.com"}}
        with mock.patch.object(aslan, "call", fake_call):
            out = run(aslan.cmd_whoami, make_args())
        self.assertEqual(out.splitlines(), ["Dana Scully  U1  dana@example.com"])

    def test_tags_workspace_list_is_paginated_with_expected_params(self):
        seen = []
        with mock.patch.object(
                aslan, "_paged",
                lambda path, params: seen.append((path, params)) or
                [{"gid": "T", "name": "icebox"}]):
            out = run(aslan.cmd_tags, make_args(gid=None, query=None))
        self.assertEqual(seen, [("/tags", {"workspace": "WS",
                                           "opt_fields": "name"})])
        self.assertEqual(out.strip(), "icebox  T")

    def test_tags_workspace_modes_require_workspace(self):
        for query in (None, "ice"):
            with self.assertRaises(SystemExit):
                aslan.cmd_tags(make_args(workspace=None, gid=None, query=query))

    def test_tags_query_uses_tag_typeahead(self):
        seen = []
        with mock.patch.object(
                aslan, "_typeahead",
                lambda ws, kind, query: seen.append((ws, kind, query)) or []):
            out = run(aslan.cmd_tags, make_args(gid=None, query="ice"))
        self.assertEqual(seen, [("WS", "tag", "ice")])
        self.assertEqual(out.strip(), "(no tags)")

    def test_tags_task_needs_no_workspace_and_pages_task_endpoint(self):
        seen = []
        with mock.patch.object(
                aslan, "_paged",
                lambda path, params: seen.append((path, params)) or []):
            out = run(aslan.cmd_tags,
                      make_args(workspace=None, query=None, gid="TASK"))
        self.assertEqual(seen, [("/tasks/TASK/tags", {"opt_fields": "name"})])
        self.assertEqual(out.strip(), "(no tags)")

    def test_tags_json_is_raw_array_in_every_mode(self):
        tags = [{"gid": "T", "name": "icebox"}]
        for args in (make_args(gid=None, query=None, json=True),
                     make_args(gid=None, query="ice", json=True),
                     make_args(workspace=None, query=None, gid="G", json=True)):
            with mock.patch.multiple(aslan, _paged=lambda *a, **k: tags,
                                     _typeahead=lambda *a, **k: tags):
                self.assertEqual(json.loads(run(aslan.cmd_tags, args)), tags)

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

    def _task_out(self, task, args=None):
        """Run `task` against one canned record; returns (out, opt_params)."""
        seen = {}

        def fake(method, path, params=None, body=None, soft=False):
            seen.update(params or {})
            return {"data": task}

        with mock.patch.object(aslan, "call", fake):
            out = run(aslan.cmd_task, args or make_args(gid="G"))
        return out, seen

    def test_task_requests_followers_field(self):
        _out, params = self._task_out({"gid": "G"})
        self.assertIn("followers.name", params["opt_fields"])

    def test_task_requests_project_membership_and_tag_fields(self):
        _out, params = self._task_out({"gid": "G"})
        fields = params["opt_fields"]
        for selector in ("projects.name", "memberships.project.name",
                         "memberships.section.name", "tags.name"):
            self.assertIn(selector, fields)

    def test_task_lists_collaborators_one_per_line(self):
        out, _ = self._task_out({"gid": "G", "name": "Ship it", "followers": [
            {"gid": "U1", "name": "Dana Scully"},
            {"gid": "U2", "name": "Fox Mulder"}]})
        lines = out.splitlines()
        self.assertIn("collaborators:", lines)
        self.assertIn("  Dana Scully  U1", lines)
        self.assertIn("  Fox Mulder  U2", lines)

    def test_task_collaborators_appended_after_url_before_notes(self):
        # Additive only: the seven aligned field lines keep their order and
        # shape, and notes stays last, so an existing caller isn't disturbed.
        out, _ = self._task_out(
            {"gid": "G", "name": "Ship it", "notes": "body text",
             "followers": [{"gid": "U1", "name": "Dana Scully"}]})
        lines = out.splitlines()
        self.assertEqual([l.split(":")[0] for l in lines[:7]],
                         ["name", "gid", "completed", "due", "assignee",
                          "goal", "url"])
        self.assertEqual(lines[7], "collaborators:")
        self.assertEqual(lines[9:], ["notes:", "  body text"])

    def test_task_without_followers_prints_no_collaborator_block(self):
        task = {"gid": "G", "name": "Ship it", "followers": [],
                "projects": [], "memberships": [], "tags": []}
        out, _ = self._task_out(task)
        self.assertNotIn("collaborators", out)
        self.assertEqual(len(out.splitlines()), 7)

    def test_task_json_keeps_empty_context_arrays(self):
        task = {"gid": "G", "name": "Ship it", "projects": [],
                "memberships": [], "tags": []}
        out, _ = self._task_out(task, make_args(gid="G", json=True))
        payload = json.loads(out)
        self.assertEqual(payload["projects"], [])
        self.assertEqual(payload["memberships"], [])
        self.assertEqual(payload["tags"], [])

    def test_task_renders_projects_sections_and_tags_in_order(self):
        task = {
            "gid": "G", "name": "Ship it", "notes": "last line",
            "followers": [{"gid": "U1", "name": "Dana"}],
            "projects": [{"gid": "P1", "name": "Product backlog"},
                         {"gid": "P2", "name": "Operations"}],
            "memberships": [
                {"project": {"gid": "P1", "name": "Product backlog"},
                 "section": {"gid": "S1", "name": "Icebox"}},
                {"project": {"gid": "P2", "name": "Operations"},
                 "section": None}],
            "tags": [{"gid": "T1", "name": "icebox"},
                     {"gid": "T2", "name": "blocked"}],
        }
        out, _ = self._task_out(task)
        lines = out.splitlines()
        self.assertEqual(lines[7:9], ["collaborators:", "  Dana  U1"])
        self.assertEqual(lines[9:12], [
            "projects:",
            "  Product backlog  P1  section Icebox  S1",
            "  Operations  P2  section -"])
        self.assertEqual(lines[12:15], [
            "tags:", "  icebox  T1", "  blocked  T2"])
        self.assertEqual(lines[15:], ["notes:", "  last line"])

    def test_task_json_passes_context_arrays_through_unchanged(self):
        task = {
            "gid": "G",
            "projects": [{"gid": "P", "name": "Product"}],
            "memberships": [{"project": {"gid": "P", "name": "Product"},
                             "section": None}],
            "tags": [{"gid": "T", "name": "icebox"}],
        }
        out, _ = self._task_out(task, make_args(gid="G", json=True))
        payload = json.loads(out)
        for key in ("projects", "memberships", "tags"):
            self.assertEqual(payload[key], task[key])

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

    def test_notes_is_the_only_description_flag(self):
        p = aslan.build_parser()
        for cmd in (["create", "N"], ["subtask", "P", "N"], ["set", "G"]):
            ns = p.parse_args(cmd + ["--notes", "<body>b</body>"])
            self.assertEqual(ns.notes, "<body>b</body>")
            self.assertIsNone(ns.html_notes)

    def test_html_notes_parses_to_its_own_dest(self):
        p = aslan.build_parser()
        ns = p.parse_args(["create", "N", "--html-notes", "<body>b</body>"])
        self.assertEqual(ns.html_notes, "<body>b</body>")
        self.assertIsNone(ns.notes)

    # Identifier-shaped destinations. Anything named like an id must be
    # normalised at the boundary; "workspace" is normalised to None instead of
    # rejected, and the clearing flags are excluded on purpose.
    ID_DESTS = {"gid", "parent", "project", "user", "tag"}
    NOT_IDS = {"assignee", "notes", "due", "name", "query", "text", "date",
               "field", "goal", "workspace"}

    def _id_actions(self):
        # Derived from the parser, not hard-coded: a hand-written list is what
        # let --project, fields' project and --workspace slip through before.
        p = aslan.build_parser()
        subs = [a for a in p._actions if isinstance(a, argparse._SubParsersAction)]
        out = []
        for name, sp in subs[0].choices.items():
            for act in sp._actions:
                if act.dest in self.ID_DESTS:
                    out.append((name, sp, act))
        return out

    def test_every_identifier_destination_is_covered(self):
        # Guards against a new command adding an unvalidated identifier.
        found = {act.dest for _n, _sp, act in self._id_actions()}
        self.assertTrue(self.ID_DESTS.issubset(found), found)
        for name, _sp, act in self._id_actions():
            self.assertIs(act.type, aslan._ident,
                          f"{name}: {act.dest} bypasses the boundary check")

    def test_no_identifier_destination_was_misclassified(self):
        # Every value-taking argument must be knowingly an id or knowingly not.
        # Booleans and counts are skipped structurally rather than by name, so
        # a new flag doesn't need this test edited.
        p = aslan.build_parser()
        subs = [a for a in p._actions if isinstance(a, argparse._SubParsersAction)]
        known = self.ID_DESTS | self.NOT_IDS | {"html_notes"}
        for name, sp in subs[0].choices.items():
            for act in sp._actions:
                if act.dest in ("help", "cmd", "fn") or act.nargs == 0:
                    continue          # --help, defaults, and store_true flags
                if act.type is int:
                    continue          # --days / --limit
                self.assertIn(act.dest, known,
                              f"{name}: unclassified argument {act.dest!r} — "
                              f"decide whether it is an identifier")

    def test_every_identifier_argument_rejects_a_blank_value(self):
        # An unset "$TASK" used to build /tasks//subtasks and, under --dry-run,
        # print a malformed preview and exit 0. Validated once at the boundary
        # rather than at each call site.
        for _name, _sp, act in self._id_actions():
            for blank in ("", "   "):
                with self.assertRaises(argparse.ArgumentTypeError):
                    act.type(blank)

    def test_workspace_is_normalised_rather_than_rejected(self):
        # Most commands don't need a workspace, so a blank one must not fail
        # every command — it becomes None and fails where it's required.
        p = aslan.build_parser()
        self.assertEqual(p.parse_args(["--workspace", " WS ", "projects"])
                         .workspace, "WS")
        self.assertIsNone(p.parse_args(["--workspace", "  ", "projects"])
                          .workspace)

    def test_identifier_arguments_are_stripped(self):
        p = aslan.build_parser()
        ns = p.parse_args(["task", "  123  "])
        self.assertEqual(ns.gid, "123")
        ns = p.parse_args(["add-collaborator", " 1 ", " 2 ", " 3 "])
        self.assertEqual((ns.gid, ns.user), ("1", ["2", "3"]))

    def test_clearing_flags_still_accept_empty(self):
        # --assignee "" unassigns and --notes "" empties: the boundary check
        # must not be applied where "" is a meaningful value.
        p = aslan.build_parser()
        ns = p.parse_args(["set", "G", "--assignee", "", "--notes", ""])
        self.assertEqual((ns.assignee, ns.notes), ("", ""))

    def test_help_output_stays_readable_width(self):
        # argparse inlines every subcommand name into usage unless given a
        # metavar, which grew to 207 columns — unreadable in a terminal and
        # worse through a screen reader. Every new command made it longer.
        buf = io.StringIO()
        with redirect_stdout(buf):
            with self.assertRaises(SystemExit):
                aslan.build_parser().parse_args(["--help"])
        text = buf.getvalue()
        longest = max(len(ln) for ln in text.splitlines())
        self.assertLess(longest, 100, f"widest help line is {longest} cols")
        # ...and the commands are still discoverable, one per line.
        for name in ("whoami", "add-collaborator", "set", "digest"):
            self.assertIn(name, text)
        # whoami is where the quick start sends a new user to find their
        # workspace gid, so --help has to say so too, and --workspace has to
        # point there.
        flat = " ".join(text.split())  # argparse wraps help at its own width
        self.assertIn("show the token owner and their workspaces", flat)
        self.assertIn("`aslan whoami` lists yours", flat)
    def test_html_notes_is_absent_from_help(self):
        # It still works, but a caller reading --help must see one way to write
        # a description, not two.
        p = aslan.build_parser()
        subs = [a for a in p._actions
                if isinstance(a, argparse._SubParsersAction)][0]
        for name in ("create", "subtask", "set"):
            buf = io.StringIO()
            with redirect_stdout(buf):
                subs.choices[name].print_help()
            self.assertNotIn("--html-notes", buf.getvalue(), name)

    def test_all_subcommands_parse(self):
        p = aslan.build_parser()
        argvs = [
            ["whoami"], ["my-tasks", "--open"], ["task", "G"],
            ["done", "G"], ["reopen", "G"], ["comment", "G", "hi"],
            ["due", "G", "2026-01-01"],
            ["create", "N", "--assignee", "me", "--goal", "X"],
            ["subtask", "P", "N"], ["search", "q"],
            ["projects"], ["projects", "q", "--all"], ["users", "q"],
            ["tags"], ["tags", "q"], ["tags", "--task", "G"],
            ["fields"], ["fields", "PROJ"], ["subtasks", "G"],
            ["comments", "G", "--all"], ["delete", "G", "--yes"],
            ["set", "G", "--name", "x"], ["add-project", "G", "P"],
            ["remove-project", "G", "P"], ["digest", "--days", "2"],
            ["add-collaborator", "G", "U1"],
            ["remove-collaborator", "G", "U1", "U2"],
            ["tag", "G", "T"], ["tag", "G", "icebox", "--create"],
            ["untag", "G", "T"],
        ]
        for argv in argvs:
            ns = p.parse_args(argv)
            self.assertTrue(hasattr(ns, "fn"), argv)

    def test_tags_routes_modes_and_rejects_query_with_task(self):
        p = aslan.build_parser()
        listed = p.parse_args(["tags"])
        self.assertEqual((listed.query, listed.gid, listed.json),
                         (None, None, False))
        task = p.parse_args(["tags", "--task", " G ", "--json"])
        self.assertEqual((task.gid, task.json), ("G", True))
        self.assertIs(task.fn, aslan.cmd_tags)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            p.parse_args(["tags", "ice", "--task", "G"])

    def test_tag_and_untag_routing_flags_and_destinations(self):
        p = aslan.build_parser()
        tagged = p.parse_args(["tag", " TASK ", " Icebox "])
        self.assertEqual((tagged.gid, tagged.tag, tagged.create,
                          tagged.dry_run, tagged.json),
                         ("TASK", "Icebox", False, False, False))
        self.assertIs(tagged.fn, aslan.cmd_tag)
        enabled = p.parse_args(
            ["tag", "TASK", "Icebox", "--create", "--dry-run", "--json"])
        self.assertEqual((enabled.create, enabled.dry_run, enabled.json),
                         (True, True, True))
        untagged = p.parse_args(["untag", "TASK", "Icebox"])
        self.assertEqual((untagged.gid, untagged.tag,
                          untagged.dry_run, untagged.json),
                         ("TASK", "Icebox", False, False))
        self.assertIs(untagged.fn, aslan.cmd_untag)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            p.parse_args(["untag", "TASK", "Icebox", "--create"])

    def test_collaborator_takes_many_users_and_routes(self):
        p = aslan.build_parser()
        ns = p.parse_args(["add-collaborator", "G", "U1", "Dana Scully", "me"])
        self.assertEqual((ns.gid, ns.user), ("G", ["U1", "Dana Scully", "me"]))
        self.assertIs(ns.fn, aslan.cmd_add_collaborator)
        ns2 = p.parse_args(["remove-collaborator", "G", "U1"])
        self.assertIs(ns2.fn, aslan.cmd_remove_collaborator)

    def test_collaborator_requires_at_least_one_user(self):
        # Both verbs: asserting only `add` left `remove` free to become
        # nargs="*" and send {"followers": []} — a request that changes
        # nothing while reporting success.
        p = aslan.build_parser()
        for cmd in ("add-collaborator", "remove-collaborator"):
            # redirect_stderr keeps argparse's usage dump out of the report.
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                p.parse_args([cmd, "G"])  # nargs="+" needs one

    def test_collaborator_flag_defaults_and_presence(self):
        # Asserting only that a flag can be SET leaves its default free to
        # flip. A --dry-run defaulting to True would turn every collaborator
        # command into a preview that reports success and writes nothing.
        p = aslan.build_parser()
        for cmd in ("add-collaborator", "remove-collaborator"):
            off = p.parse_args([cmd, "G", "U1"])
            self.assertEqual((off.dry_run, off.json), (False, False), cmd)
            on = p.parse_args([cmd, "G", "U1", "--dry-run", "--json"])
            self.assertEqual((on.dry_run, on.json), (True, True), cmd)

    def test_a_subcommand_is_required(self):
        # Inherited gap: without this, required=False would make a bare `aslan`
        # dispatch on a missing fn instead of printing usage.
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            aslan.build_parser().parse_args([])

    def test_collaborator_flags_after_users(self):
        ns = aslan.build_parser().parse_args(
            ["add-collaborator", "G", "U1", "U2", "--dry-run", "--json"])
        self.assertEqual((ns.user, ns.dry_run, ns.json),
                         (["U1", "U2"], True, True))


if __name__ == "__main__":
    unittest.main()
