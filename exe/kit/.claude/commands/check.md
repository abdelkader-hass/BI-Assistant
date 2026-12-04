---
description: Run the offline checks of the Power BI project (model syntax, references, pages, layout) and say what they found - changes nothing
argument-hint: [backup folder to compare with]
---
Check the Power BI project PROJECT without changing anything. Optional argument: a backup folder to compare with
(`$ARGUMENTS`). Speak plainly, in the language of the user. No agent is needed.

1. **Gate** (CLAUDE.md step 0).
2. `py tools/check_pbip.py "PROJECT" --errors-only --no-known` (add `--diff "<backup folder>"` when one is given;
   it must be under `<parent of PROJECT>\backups_bi\`, otherwise refuse the comparison). Then
   `py tools/gen_docs.py "PROJECT" --check`.
3. **Answer**: whether the project passes; the errors, one line each in plain words with the file and the object;
   the warnings by code (the summary line prints them) and what they mean, without listing them; with a backup, the
   `DIFF` lines in plain words; whether the documentation is up to date (say that `/update` or `/newdashboard`
   regenerate it, and that a person can run `py tools/gen_docs.py` from the agents' folder). Say that the checks
   cannot run the formulas: Power BI Desktop with a Refresh is the real test.
