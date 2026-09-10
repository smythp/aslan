# Rich-text descriptions: how `--notes` works and why

Asana's task description is a rich-text field. It takes a `<body>`-wrapped
subset of HTML and derives the plain `notes` from it. aslan's `--notes` (on
`create`, `subtask`, and `set`) writes that field. This doc holds the full
rules and the reasoning; the README carries the short version.

## One flag, two shapes

`--notes` takes one value in either shape, so a caller never has to pick a
flag. Plain text is escaped and sent as rich text — it lands byte-identical
(only CRLF collapses to LF). A value wrapped in a single `<body>...</body>`
element is treated as markup you own, so links, lists, and emphasis render.
`--notes ""` empties the description.

## Asana's subset, checked locally

Asana's rich-text subset is small, and it rejects everything else with a bare
"XML is invalid" that never names the tag — so aslan checks locally and does,
before anything is sent. Supported: `<h1>`–`<h3>`, `<strong>`/`<b>`,
`<em>`/`<i>`, `<u>`, `<s>`, `<code>`, `<pre>`, `<blockquote>`,
`<ul>`/`<ol>`/`<li>`, `<a>`, `<hr>`, `<span>`, `<table>`/`<tr>`/`<td>`.
Mis-nested, unclosed, and orphaned tags are caught too, since Asana answers
those with the same opaque error. The subset was measured against the live API
(2026-08-10), not taken from the docs.

## Validate, never rewrite

aslan validates markup but never rewrites it — what you pass is what Asana
gets, byte for byte, including whitespace, entities and void-tag spelling.
Anything it can't pass through safely is an error naming the fix, never a
silent edit: comments, CDATA, processing instructions, `<!DOCTYPE>`, duplicate
or valueless attributes, and a bare `<` in text are all rejected, because Asana
rejects them too. A bare `&` is fine — Asana escapes it itself.

## A filter, not a parser

The check is a fast local filter for the mistakes callers actually make, not a
full XML validator. It's built on stdlib `HTMLParser`, which quietly repairs
some malformed syntax (`</b bogus>`, unquoted attribute values), so a few
exotic shapes still reach Asana and come back with its own error. Matching XML
exactly would mean writing a parser, which is more than a task CLI should own.

## Why `<p>` and `<br>` are rejected, not converted

Asana has no paragraph tag (a paragraph is a literal blank line), and it
inserts its own breaks around headings, lists and quotes — and not uniformly:
a list is indented with no break before it while a heading breaks on both
sides. So converting `<p>` correctly would mean modelling Asana's renderer.
That's a document converter, not an Asana client. Saying what to write instead
is the part worth owning, so the error names the fix.

## Reading it back

`task --json` returns `html_notes` alongside `notes`, so a description can be
read back in the shape `--notes` writes it. Without that, an agent editing a
rich-text description would fetch the flattened plain text and re-post it,
silently dropping the markup.

## The deprecated alias

`--html-notes` still works as a deprecated alias for `--notes` so existing
scripts keep running. It's kept off `--help` — a caller reading the help should
see one way to write a description — and passing both flags is an error rather
than a silent pick. It warns on stderr, leaving stdout clean for `--json`.
