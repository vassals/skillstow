---
name: meeting-brief
description: Turn raw meeting notes into a brief with decisions, owners, and open questions. Use after a project meeting or handoff.
compatibility: Python 3.10 or later for the optional asset check.
---

# Meeting brief

1. Read the supplied meeting notes and the [editing guide](references/editing.md).
2. Fill in the [brief template](assets/brief.md). Keep decisions separate from proposals and leave unknown owners or dates marked as open.
3. If you have saved the brief to a local Markdown file, run the [structure check](scripts/check_brief.py): `python scripts/check_brief.py path/to/brief.md` from this skill directory. Fix missing headings and read the finished brief once against the original notes.
