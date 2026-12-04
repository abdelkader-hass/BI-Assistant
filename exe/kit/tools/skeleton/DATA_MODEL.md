# Data model: what data exists and which field to use

Read this before deciding what a page can show. The catalogue at the bottom is regenerated from the model files by `py tools/gen_docs.py`. The sections above it are written by hand and hold the choices that the files do not tell.

## What this report is about

TODO(onboard): two or three sentences. The business subject, who uses the report, and where the data comes from (systems, databases, files), with what a PC needs to refresh it.

## Shape

TODO(onboard): the role of each kind of table and how to recognise it (naming prefix or list), a small text diagram of the relationships, and the facts that follow: which table filters which, which tables are related to nothing and why, relationships that filter in both directions, inactive relationships, whether auto date/time is on.

## Which field for which question

TODO(onboard): one row per word a user is likely to say. Cover every ambiguity found in the model: a notion that exists in several tables (customer, product, family, region, date), text columns that look like numbers or dates, keys that should not be shown. Say which column to use, and which look-alike not to use and why.

| The user says | Use | Not |
|---|---|---|
| | | |

TODO(onboard): the rules that follow from the table: which columns go on axes and slicers for which measures, what a slicer on a given table does and does not filter, which numeric columns must be used through a measure, the values of the status / type columns that measures filter on.

## Which measure for which question

TODO(onboard): one row per kind of figure a user asks for, with the measure that gives it. Then: look-alike measures and how they differ, and the figures that do not exist in the model.

| The user asks for | Measure |
|---|---|
| | |

## Known quirks (documented, not fixed)

TODO(onboard): what would surprise a newcomer or produce a wrong number: measures with questionable logic, missing descriptions, inconsistent naming, unused or duplicate tables, columns stored as text, hard-coded values, data-source requirements. For each: what to do about it when building a page. Do not fix them.

| Quirk | What to do |
|---|---|
| | |

## Open questions for the business

TODO(onboard): what the files cannot tell and a person must confirm (meaning of a column, a business rule, which of two definitions is right). Write "None" if there is nothing. Agents treat these as assumptions and say so in their answers.

## Adding data

TODO(onboard): the conventions a new table must follow in this project (naming, the column set of a fact table, which dimension keys to relate to), and that a new table is the last resort.

## Relationships (generated)

<!-- gen:relationships:begin -->
<!-- gen:relationships:end -->

## Tables and columns (generated)

<!-- gen:tables:begin -->
<!-- gen:tables:end -->
