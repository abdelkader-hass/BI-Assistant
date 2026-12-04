---
description: Change an existing page, visual or measure of the Power BI project from a plain-language request - backup, analyst, builder, check, docs
argument-hint: <page, visual or measure> | <what to change>
---
Change something in the Power BI project PROJECT. Request: `$ARGUMENTS` (format: `<page, visual or measure> | <what
to change>`). The user may have no Power BI experience: speak plainly, in the language of the request, and never
ask a technical question. Follow "Steps common to every command" in CLAUDE.md; use the agents for the work and do
not do their work yourself.

1. **Gate** (CLAUDE.md step 0). If `$ARGUMENTS` is empty, ask what must change and stop.
2. **Backup** (step 1) and **onboarded?** (step 2).
3. **pbi-analyst**: PROJECT, MODE `update`, the request. Show its short explanation.
   - `feasible` false: stop; nothing was changed.
   - The target is unclear (the analyst names several pages or measures): ask the user which one, in plain words,
     and stop; the answer comes in the next message, then run the analyst again with it.
   - `page.legacy_page` is true, or `notes` says a changed measure is used on other pages: tell the user what else is
     affected and ask for a yes before changing anything; stop and wait. This is the only confirmation of the run.
   Save the json to SPEC (step 3).
4. **pbi-builder**: PROJECT, SPEC, BACKUP. Keep the page folder of its RESULT as FOLDER (may be empty for a
   measure-only change).
5. **Check** (yourself, once): `py tools/check_pbip.py "PROJECT" --page FOLDER --errors-only --no-known --spec "SPEC"
   --diff "BACKUP"` (drop `--page` without a page, `--diff` when BACKUP is `none`; add `--allow-page FOLDER` for a
   legacy page). On errors or missing spec items: give the printed lines to **pbi-builder** once more, then check
   again. Still failing: stop, explain, and give the restore instruction of CLAUDE.md step 4. Keep the `DIFF` lines.
6. **pbi-docs**: PROJECT, the command and request, SPEC, DIFF, BACKUP.
7. **Final message** (step 4): what changed, in plain words, with the pages affected; `unavailable` and `notes`; the
   backup; the Power BI Desktop step.

Never change anything outside PROJECT, and nothing inside it before the backup step is done.
