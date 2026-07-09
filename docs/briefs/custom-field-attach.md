# Brief: attach a workspace custom field to a bare task

**SKEIN:** brief-20260709-2baq
**Status:** deferred (captured 2026-07-09). No work planned yet.
**Area:** aslan `--goal` / `--field` on `create`, `subtask`, `set`.

## Problem

Asana won't let the API set a workspace custom field on a task that doesn't
already carry that field. Setting it at create time or via PUT both return:

```
HTTP 400: Custom field with ID <gid> is not on given object
```

This means `--goal`/`--field`:

- **work** when the task already has the field (updating a value — e.g.
  mirroring status onto tasks the marketing sheet already tagged), and
- **fail** on a brand-new bare task that doesn't carry the field yet.

aslan currently maps that opaque 400 to an actionable hint (`_error_hint` in
`aslan.py`) and documents the limitation in the README, but does not attempt to
attach the field. That's the deferred work.

## What we proved (2026-07-09, live against the Chainguard workspace)

Field: "Marketing Goal FY27" (`1214261183571520`), a `multi_enum`.

1. `GET /custom_fields/1214261183571520` → `is_global_to_workspace: True`.
   So the field is workspace-global, yet the constraint still applies.
2. Created a bare task (assignee=me, no project) → OK. Then
   `PUT /tasks/<gid>` with `{custom_fields: {…}}` → 400 "is not on given object".
3. `PUT` of the SAME value onto a real task that already has the field
   (`1215257383745142`) → OK. So **update-when-present works; attach-when-absent
   does not.**
4. Sampled ~6 marketing projects' `custom_field_settings` — none include the
   goal field. So Patrick's bare tasks got the field via the Asana UI (My Tasks),
   not via a project.

Net: this is an Asana platform behavior, not an aslan bug. His existing tasks
carry the field because the UI attached it.

## Directions to investigate

- Find the actual mechanism the Asana UI uses to attach a global custom field to
  a project-less task. Check the web app's network calls, and the API docs /
  changelog for any task-level "add custom field" path (tasks have no
  `addCustomFieldSetting` — that's projects/portfolios only).
- Test whether `create --project <p>` + `--goal` works when the project DOES
  include the field (couldn't find a qualifying project in the sample; confirm
  the project path is sound, then document it as the supported create-with-goal
  route).
- Consider whether `is_global_to_workspace` fields behave differently by account
  tier, or need an explicit enable step.

## Acceptance criteria (if/when picked up)

- Either: aslan can attach + set the goal field on a fresh bare task in one flow,
  OR we conclude the platform makes that impossible and the hint/docs are the
  final answer.
- If a project-scoped route works, `create --project --goal` is verified live
  and documented as the way to create a task with a goal.

## Pointers

- Error translation: `_error_hint()` in `aslan.py`; wired into `call()`.
- Goal resolution: `_resolve_goal_field`, `_goal_custom_field` in `aslan.py`.
- README: the "Attaching vs. updating a custom field" note.
- Commit that added the hint: `7321822`.
