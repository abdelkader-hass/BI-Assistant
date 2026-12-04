---
description: Create a new Power BI report page (and the measures it needs) from a plain-language request - backup, analyst, builder, check, docs
argument-hint: <what the page must show> [| <page title>]
---
Create a new dashboard page in the Power BI project PROJECT. Request: `$ARGUMENTS` (format: `<what the page must
show> [| <page title>]`). The user may have no Power BI experience: speak plainly, in the language of the request,
and never ask a technical question. Follow "Steps common to every command" in CLAUDE.md; use the agents for the
work and do not do their work yourself.

1. **Gate** (CLAUDE.md step 0). If `$ARGUMENTS` is empty, ask what the page must show and stop.
2. **Backup** (step 1) and **onboarded?** (step 2).
3. **pbi-analyst**: PROJECT, MODE `create`, the request and the title. Show its short explanation to the user.
   - `feasible` false: stop; nothing was changed.
   - `unavailable` not empty: tell the user what will be left out, and continue.
   Save the json to SPEC (step 3).
4. **pbi-builder**: PROJECT, SPEC, BACKUP. Keep the page folder of its RESULT as FOLDER.
5. **Check** (yourself, once): `py tools/check_pbip.py "PROJECT" --page FOLDER --errors-only --no-known --spec "SPEC"
   --diff "BACKUP"` (drop `--diff` when BACKUP is `none`). On errors or missing spec items: give the printed lines to
   **pbi-builder** once more (PROJECT, SPEC, BACKUP, the errors), then run the check again. Still failing: stop,
   explain in plain words, and give the restore instruction of CLAUDE.md step 4. Keep the `DIFF` lines as DIFF.
6. **pbi-docs**: PROJECT, the command and request, SPEC, DIFF, BACKUP.
7. **Final message** (step 4): the page title and what it shows, the new measures in plain words, `unavailable` and
   `notes`, the backup, the Power BI Desktop step.

Never change anything outside PROJECT, and nothing inside it before the backup step is done.
