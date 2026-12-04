# TMDL rules for this model

> TODO(onboard): replace the placeholders in angle brackets with this project's names (model folder, measure table,
> property order observed, helper folder), then delete this line.

The model is `<Model name>.SemanticModel/definition/`, one file per table under `tables/`, plus `model.tmdl`,
`relationships.tmdl`, `expressions.tmdl`, `database.tmdl` and `cultures/`. Power BI Desktop rejects the whole model
if one file is malformed, so these rules are strict. `py tools/pbi_write.py` applies them when it writes a measure.

## File format (checked by `check_pbip.py`)

- UTF-8 **without** BOM. Line endings **CRLF**. A final newline. `py tools/check_pbip.py "<project>" --fix-eol`
  repairs line endings and BOM.
- Indentation with **TAB characters only**. Spaces are allowed only after the tabs, inside DAX or M.
- Edit in place: change only the lines that must change; never reformat or rewrite a file.

## Measures (`tables/<measure table>.tmdl`)

```
	/// One English sentence: what the number means, which slicers it follows or ignores.
	measure 'Name With Spaces' =
			<DAX line 1>
			<DAX line 2>
		formatString: #,0
		displayFolder: 02 Subject
		lineageTag: <fresh GUID>

		annotation PBI_FormatHint = {"isGeneralNumber":true}

```

- Levels: 1 tab for `///` and `measure`, 2 tabs for properties and annotations, 3 tabs for each line of a multi-line
  expression. A one-line expression stays on the `measure` line.
- Property order: `formatString`, `isHidden`, `displayFolder`, `lineageTag`; then an empty line, then
  `annotation PBI_FormatHint = {"isGeneralNumber":true}` (numeric results only; none on `%`, dates, text).
- Helpers: `isHidden` and `displayFolder: <helper folder>`.
- Names: single quotes when the name has spaces or symbols; unquoted single words. Inside DAX, a measure is
  `[Name]`, a column `'Table Name'[Column]`.
- `formatString` values are written without quotes (`#,0`, `0.0%`, `Short Date`).
- `lineageTag` must be unique in the model: `py tools/new_ids.py guid <n>` (`pbi_write.py` does it).
- Place: after the last measure of the table, before its first `column` / `partition` line.
- No `description:` property: descriptions are the `///` line above the object.
- DAX comments use `--`. Text constants use double quotes. Balanced parentheses; every `VAR` block ends with `RETURN`.

## Columns (for reference; agents rarely add columns)

Order observed in this model: `///` description, `column Name`, then `dataType`, `formatString`, `isHidden`,
`lineageTag`, `summarizeBy`, `sourceColumn`, an empty line, `annotation SummarizationSetBy = Automatic` (or `User`),
then `annotation PBI_FormatHint` for numbers and `annotation UnderlyingDateTimeDataType = Date` for dates.
Calculated-table columns have no `dataType` and carry `isNameInferred` and `sourceColumn: [Name]`.

## Adding a table

Four places, all required:

1. `tables/<Table Name>.tmdl`: the table, with a `///` description, its columns and one partition. File name =
   table name.
2. `model.tmdl`: a `ref table '<Table Name>'` line, next to the other `ref table` lines.
3. `model.tmdl`: for a Power Query table, the name added to the JSON list of `annotation PBI_QueryOrder`.
4. `relationships.tmdl`: one block per relationship, in the existing shape:

```
relationship '<Fact> to <Dim>'
	fromColumn: '<Fact Table>'.<Key>
	toColumn: '<Dim Table>'.<Key>
```

Power Query sources reuse the parameters of `expressions.tmdl`. Never change the parameter values.

## Never touch

`cultures/`, `database.tmdl`, the parameters in `expressions.tmdl`, `.pbi/`, `definition.pbism`, and the partitions of
existing tables unless the request is about their data.
