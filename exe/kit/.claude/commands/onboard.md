---
description: First-time analysis of the Power BI project - writes its documentation under docs/ (model, measures, pages, layout rules); changes no model or report file
argument-hint: (nothing)
---
Analyse the Power BI project PROJECT for the first time and document it under `PROJECT\docs\`. Speak plainly, in
the language of the project's titles when it is known, otherwise in the language of the user.

1. **Gate** (CLAUDE.md step 0).
2. `py tools/onboard_pbip.py "PROJECT" --status`. When `onboarded` is already true: say in two or three plain
   sentences that this project is already analysed (give the date from `docs\pbi_project.json` and the counts from
   `py tools/pbi_query.py "PROJECT" summary`), that nothing needs to be done, and propose what to do instead: ask a
   question about the data, build a page with **New dashboard**, change one with **Update dashboard**, or run
   **Check**. Mention that the analysis can only be redone by a person who deletes the `docs\` folder first. Then
   stop. When the report is in the older single-file format
   (`report_format` `legacy`), explain that pages
   cannot be read or built until it is saved in the PBIR format from Power BI Desktop; the model is documented anyway.
3. Tell the user a deep analysis runs (documentation only, a few minutes), then run **pbi-onboard** with PROJECT.
   If it ends `ONBOARD: incomplete`, run it once more with what it said is missing. Still incomplete: explain.
4. **Answer**: the agent's summary (what the report is about, the counts, what to know, the open questions for the
   business), and the files written.
