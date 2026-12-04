# Layout of report pages

> TODO(onboard): fill the project-specific sections (which pages follow the grid, standard slicers, slicer widths,
> known layout warnings) from `py tools/pbi_query.py "<project>" summary` and `page "<name>"`, then delete this line.

How a page built by the agents is organised. The analyst places every visual in a named slot; `pbi_write.py`
turns slots into pixels with the grid of `docs/pbi_project.json` (`py tools/pbi_query.py "<project>" slots` prints it).

## Which pages follow this grid

- **Legacy pages** (folder not starting with `a<digit>c0new0`): hand-made layouts. Never restyled or moved; only
  fields, measures and titles change when a request asks for it.
  TODO(onboard): list them.
- **Structured pages** (`a<n>c0new0...`, visuals `d<n>_...`): built by the agents on the grid below.
  TODO(onboard): list them, and say which older ones (if any) keep their own layout and must not be re-gridded.

## The grid

Page: 1280 x 720 (`displayOption` `FitToPage`), or the size of `pbi_project.json`. Positions are whole pixels.

| Slot | x | y | width | height |
|---|---|---|---|---|
| `slicer:n` (slicer row) | from 8, next x = previous x + previous width + 6 | 6 | per slicer (see widths) | 62 |
| `card:1`..`card:5` (5 cards) | 20 / 268 / 516 / 764 / 1012 | 76 | 240 / 240 / 240 / 240 / 248 | 84 |
| `card:1`..`card:4` (4 cards or fewer) | 20 / 328 / 636 / 944 | 76 | 300 / 300 / 300 / 316 | 84 |
| `main-left` | 20 | 176 | 740 (1240 when there is no `main-right`) | 300 |
| `main-right` | 768 | 176 | 492 | 300 |
| `bottom` | 20 | 484 | 1240 | 212 |
| `table-full` | 20 | 176 | 1240 | 520 |

Rules:

- At most 5 KPI cards, 2 main visuals and 1 bottom visual, or one `table-full` instead of main + bottom.
- The slicer row ends before x = 1272. Fewer than 5 cards: the 4-card positions from the left.
- A page with a single main chart widens `main-left` to the full width. No empty hole in the middle of the page.
- Left edge of content at x=20, right edge at x=1260, 8 px between visuals.
- Reading order: slicers, then key figures, then the main chart(s), then the detail table.

## Slicer widths

| Slicer | Width |
|---|---|
| a year or a short code | 108 |
| two- to four-value switch | 160 |
| long list or search | 240 |

Slicers use `visualType` `slicer`, mode `Basic`. Never a custom visual on a new page.

## Standard slicers

TODO(onboard): which slicer set goes with which measures (field, singleSelect, default value, title), as seen on the
existing structured pages. A slicer on a fact column filters only that fact table: say which figures it does not reach.

## Visual types

| Need | visualType |
|---|---|
| KPI | `card` |
| trend by month or year | `lineChart` |
| comparison by month or year | `clusteredColumnChart` |
| ranking / gaps | `clusteredBarChart` |
| share | `donutChart` |
| detail rows | `tableEx` |
| rows with hierarchy | `pivotTable` |
| slicer | `slicer` |

## Titles and text

- Every visual has a title in the `title_language` of `pbi_project.json`, bold: cards and charts 11 pt, slicers 10 pt.
- Say what is shown and whether it is real or forecast. Two fields in one visual never share a display name: set
  `displayName`.
- Page display name: `<n> · <Title>`, where `<n>` is the number given by `py tools/new_ids.py page` and the separator is
  a middle dot with spaces (` · `).
- Colours, fonts and backgrounds stay on the theme unless the request asks.

## Layer and tab order

`z` equals `tabOrder`. Bands: slicers 9000+, cards 6000+, charts and tables 2000+. Inside a band, number left to right
then top to bottom. `pbi_write.py apply-layout "<page>"` renumbers a structured page.

## Known layout warnings

TODO(onboard): the `GRID` / `Z_ORDER` / `VISUAL_OVERLAP` / `TITLE` warnings that existed before the agents, so that
nobody tries to fix them (`py tools/check_pbip.py "<project>" --codes GRID,Z_ORDER,VISUAL_OVERLAP,TITLE`).
