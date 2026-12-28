# Historical telemetry index

The Telemetry API reads the bundled 2022–2025 calendar, session availability
and driver rosters from [telemetry_index.json](../backend/static/telemetry_index.json).
Requests for other seasons, unknown or ambiguous GP names and missing rosters
use FastF1. Loading lap times and telemetry still requires FastF1 session data.

The index uses session-specific results, including substitute drivers in
practice. The driver payload retains the FastF1 lap abbreviation in both
`code` and `name`. The session list for 2023 sprint weekends remains
`FP1`, `Q`, `S` and `R`. A direct roster request can use `SS` or
`Sprint Shootout` for that session. For 2022, `SQ` is an alias of `S` at
sprint events.

## Source and changes

The index adapts [F1DB v2026.23.0](https://github.com/f1db/f1db/releases/tag/v2026.23.0)
by F1DB and its contributors, licensed under
[Creative Commons Attribution 4.0 International](https://creativecommons.org/licenses/by/4.0/).

The build selects Grand Prix and session results for 2022–2025, joins the
driver abbreviations and sorts each roster by code. It adds Telemetry GP
aliases and uses FastF1 display names and session identifiers. The race
lists exclude Lance Stroll at Singapore 2023, Carlos Sainz at Qatar 2023,
Alexander Albon at São Paulo 2024 and Lance Stroll at Spain 2025. These
four F1DB entries are absent from the local FastF1 race laps. Partial
rosters and zero-lap results use FastF1 where local observations could
establish neither the complete roster nor whether a driver has a lap record.

Run the generator with the pinned F1DB CSV archive from the Telemetry root.
The script checks its SHA-256 and writes deterministic UTF-8 JSON. It uses
the Python standard library and runs offline.

```bash
python backend/scripts/build_telemetry_index.py path/to/f1db-csv.zip
```
