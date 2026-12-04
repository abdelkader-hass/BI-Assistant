# Changelog

One entry per run of `/newdashboard` or `/update`, newest first. Written by the `pbi-docs` agent.

Entry format:

```
## YYYY-MM-DD HH:MM - /command "request in the user's words"
- Backup: <path, or "none">
- Model: <measures and tables added or changed, or "no change">
- Report: <pages and visuals added or changed, or "no change">
- Verifier: PASS (<n> warnings)
- Desktop check: pending
- Notes: <limits, choices, anything the next run should know>
```

Change `Desktop check: pending` to `ok` or to the error text once the project has been opened in Power BI Desktop.

---

TODO(onboard): replace this line with the first entry: `## <date> - /onboard`, saying that the project was analysed and documented for the first time, with the counts of tables, measures and pages, the number of issues recorded as known, and that no model or report file was changed.
