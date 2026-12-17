# Dashboards & widgets

A Harumi project renders **one dashboard per repo-committed spec**, each bound by dot-path keys to `output/output.json` — the file a run writes (see `[output]` in `harumi.toml`). There is no dedicated backend endpoint for this: a dashboard spec is just a file in the project's Gitea repo, edited in your clone and pushed with `git push harumi`, same as any other file.

## Where dashboards live

| Path | Role |
|---|---|
| `dashboard/<name>.toml` | One dashboard each. Any number of them; alphabetical by filename. |
| `dashboard.toml` (repo root) | The original single-dashboard layout. Still supported, and shown **last**. |

When a project has more than one spec, the platform shows a **dashboard picker** dropdown above the run picker on both the project page and the public share link; a project with exactly one spec shows no picker and looks exactly as it did before the folder existed. Nested files (`dashboard/archive/old.toml`) are ignored, so a subfolder is how you keep a draft out of the picker.

Each dashboard's picker label comes from an optional top-level `title`, falling back to a prettified filename (`dashboard/machine-schedule.toml` → `Machine schedule`):

```toml
title = "Machine schedule"

[[widgets]]
# ...
```

A project with **no** spec at all still renders — the platform falls back to a generic default dashboard. `harumi new` gets a starter root `dashboard.toml` seeded server-side; `harumi import` does **not** (it overwrites the scaffold), so a pushed project has no dashboard until one is committed.

To add a second dashboard to a project that has the root file, leave it alone and commit `dashboard/<name>.toml` — or move it (`git mv dashboard.toml dashboard/<name>.toml`) if you'd rather have every dashboard in one folder.

## The failure mode this exists to catch

The platform's parser (`parseDashboardConfig` in harumi-platform) is deliberately forgiving: a widget with an unknown `type`, a missing required key, or a renamed key (e.g. `valueKey` instead of `value_key`) is **silently dropped** — the dashboard renders everything else and the bad widget just doesn't appear, with no error surfaced to whoever edited the file. A widget whose dot-path doesn't resolve against a real run's `output.json` renders, but empty.

Always run `harumi dashboard validate` before committing (or before telling the user a dashboard edit is done) — it's the only place in the toolchain that fails loudly. Besides dropped entries it reports values the platform accepts but silently ignores (`ignored`): a color that isn't a Tailwind name like `red-600` or a `{ light, dark }` pair (hex is not accepted, so `color = "#ef4444"` falls back to the default color), a `map` with neither `points_key` nor `routes_key`, and a `tile_url` that isn't `https://`.

## The widget types

Get the live, in-code reference with `harumi dashboard widgets` (add `--type metric` to filter to one). Summary:

| type | required keys | optional keys |
|---|---|---|
| `metric` | `value_key` | `delta_key`, `good_direction` (`up`\|`down`), `description`, `description_key`, `format` (`number`\|`currency`\|`percent`), `unit` |
| `table` | `rows_key`, `columns` | — |
| `treemap` | `items_key`, `value_key`, `name_key` | `color_key`, `colors`, `capacity_key` |
| `heatmap` | `items_key` | `resource_key`, `bucket_key`, `value_key`, `unit` |
| `chart` | `variant` (`line`\|`bar`\|`area`\|`scatter`\|`pie`\|`donut`), `data_key`, `x_key`, `series` | `group_key`, `stack` (`none`\|`stacked`\|`percent`), `orientation` (`vertical`\|`horizontal`), `curve` (`smooth`\|`linear`\|`step`), `sort` (`none`\|`asc`\|`desc`), `format`, `unit`, `x_label`, `y_label`, `colors` (each `series` entry optionally: `label`, `color`, `mark`) |
| `gantt-chart` | `tasks_key` | `resource_key`, `label_key`, `start_key`, `end_key`, `duration_key`, `color_key`, `colors`, `time_unit` |
| `timeline` | `items_key` | `resource_key`, `label_key`, `start_key`, `end_key`, `duration_key`, `color_key`, `colors`, `id_key`, `regions_key`, `region_start_key`, `region_end_key`, `region_label_key`, `region_resource_key`, `time_unit` |
| `map` | `points_key` and/or `routes_key` (at least one) | `lat_key`, `lng_key`, `label_key`, `id_key`, `color_key`, `route_path_key`, `route_color_key`, `tile_url`, `attribution` |
| `custom` | `source` | `height`, `width` (`half` \| `full`), `chrome` (`none` \| `card`), `capabilities` (`["inputs", "run"]`), `props` |
| `input-slider` / `input-number` / `input-select` / `input-toggle` / `input-text` / `input-date` / `input-file` | `input` | — (label, bounds, options, accept, and default come from the matching `[[inputs]]` entry in `harumi.toml`) |
| `run-button` | — | `label`, `confirm` |

`gantt-chart` is deprecated in favor of `timeline`, and `line-chart`/`bar-chart` are retired aliases of `chart` (`variant = "line"` / `"bar"`) — all still render so a spec written before they were replaced keeps working; write new widgets against `chart`/`timeline` instead. `harumi dashboard validate` reads a `line-chart`/`bar-chart` as the `chart` it means, so it validates clean.

Every widget entry also needs `type`, `id` (unique), and `title`. `*_key` fields (except chart `x_key`/gantt's per-task field names) are **dot-paths into `output.json`**, e.g. `"totals.revenue"`.

### `metric` — the KPI card

One card per number: the `title`, the value large, and an optional line under it. Use it for every headline figure; there is no widget that groups several of them (the old `kpi-rail` is gone), so write several `metric` widgets and they sit side by side in one row.

```toml
[[widgets]]
type = "metric"
id = "delays"
title = "Delays in the yard"
value_key = "totals.delays"
description = "5 of 65 ops"
delta_key = "totals.delays_change"
good_direction = "down"
format = "number"
```

Matching `output.json`: `{"totals": {"delays": 5, "delays_change": -0.5}}`.

- `description` is a fixed line of context under the value. `description_key` is a dot-path to a string in `output.json` for text that comes from the run; it wins over `description` when the path resolves.
- `delta_key` is a dot-path to a number, drawn at the right of the description line as an arrow plus the signed change (`+50%`). With `format = "percent"` give a 0–1 fraction. The arrow follows the sign; its color follows `good_direction`: `up` (the default) makes a rise green and a fall red, `down` the opposite (use it for delays, cost, errors). A zero change stays gray.
- A per-entity breakdown (per machine, per shift) is not a KPI card: put it in a `table` or a `chart`.
- A spec that still says `type = "kpi-rail"` is reported as an unknown type: replace it with one `metric` per item.

### `table` — a sortable grid

```toml
[[widgets]]
type = "table"
id = "breakdown"
title = "Breakdown"
rows_key = "breakdown"
columns = [
  { key = "name", label = "Name" },
  { key = "value", label = "Value" },
]
```

Matching `output.json`: `{"breakdown": [{"name": "Item A", "value": 52400}]}`. `columns[].key` is a field **within each row object**, not a dot-path.

### `treemap` — proportional rectangles

```toml
[[widgets]]
type = "treemap"
id = "cost-breakdown"
title = "Cost by category"
items_key = "categories"
value_key = "cost"
name_key = "name"
```

Matching `output.json`: `{"categories": [{"name": "Materials", "cost": 41200}]}`. Rectangle area is proportional to `value_key`; `color_key` optionally groups rectangles into a categorical color. `colors` pins specific `color_key` values to specific Tailwind color names (or a `{ light, dark }` pair of names), e.g. `colors = { "Late job" = "red-600", "Unassigned" = { light = "gray-500", dark = "gray-400" } }` — hex is not accepted — every other value keeps auto-cycling through the default palette (skipping any color pinned here). `capacity_key` is a dot-path to a total-capacity number — when the rows' summed `value_key` is less than this, a synthetic "Free" tile fills the remainder, so area doubles as a capacity gauge; omitted, or at/below the summed value, adds no tile.

### `heatmap` — entity x time-bucket grid

```toml
[[widgets]]
type = "heatmap"
id = "hourly-cycles"
title = "Cycles per hour"
items_key = "hourly_cycles"
resource_key = "resource"
bucket_key = "bucket"
value_key = "value"
```

Matching `output.json`: `{"hourly_cycles": [{"resource": "M1", "bucket": 8, "value": 42}]}`. One row per `(resource, bucket)` pair, shaded by `value_key` intensity; `resource_key`/`bucket_key`/`value_key` default to `resource`/`bucket`/`value` and are fields within each row, not dot-paths. A `(resource, bucket)` pair with no matching row renders as a distinct unavailable cell, not a zero — so a machine with no cycles logged for an hour looks different from one that logged zero.

### `map` — geocoded points and/or routes

```toml
[[widgets]]
type = "map"
id = "routes"
title = "Delivery routes"
points_key = "stops"
label_key = "label"
color_key = "vehicle"
routes_key = "routes"
route_color_key = "vehicle"
```

Matching `output.json`: `{"stops": [{"lat": 40.71, "lng": -74.0, "label": "Depot", "vehicle": "V1"}], "routes": [{"vehicle": "V1", "path": [[40.71, -74.0], [40.73, -73.99]]}]}`. Set `points_key`, `routes_key`, or both. Neither is required on its own, but a map with neither renders nothing. `lat_key`/`lng_key` default to `lat`/`lng`, and `route_path_key` defaults to `path`. A path is an ordered array of `[lat, lng]` pairs or `{ lat, lng }` objects. Rows with a missing, null, or out-of-range coordinate are dropped. `id_key` joins a point to the shared dashboard selection, the same way `timeline`'s does. Tiles default to OpenStreetMap. `tile_url` must be an `https://` XYZ template, and every viewer of the dashboard, including share-link viewers, requests tiles from that host. `attribution` is plain text; HTML in it is escaped, not rendered.

### `chart` — line, bar, area, scatter, pie or donut, by `variant`

```toml
[[widgets]]
type = "chart"
id = "trend"
title = "Objective value over time"
variant = "line"
data_key = "timeseries"
x_key = "label"
series = [{ key = "value", label = "Objective value" }]
```

Matching `output.json`: `{"timeseries": [{"label": "Mon", "value": 412}, {"label": "Tue", "value": 398}]}`. `x_key` and `series[].key` are fields within each data point, not dot-paths. Multiple `series` entries render as multiple lines/bars/areas. Changing `variant` redraws the same data; it never needs a different widget.

Pick the variant by the question: `line`/`area` for a trend over time, `bar` for comparing categories (`orientation = "horizontal"` when labels are long), `pie`/`donut` only for the parts of one whole with about six slices or fewer, `scatter` for how two numbers relate. A `pie`/`donut` draws only `series[0]`, only positive values, and folds the smallest slices into **Other** past eight; for `scatter`, `x_key` must hold numbers.

- **`group_key`** — for long-format rows (one per category and group), each distinct value of this field becomes its own series, valued by `series[0].key`. Don't list one series per group by hand.
- **`stack`** — `stacked` piles bar/area series up; `percent` normalizes each category to 100%. Bars and areas only (a line series makes `percent` fall back to `stacked`).
- **`series[].mark`** — `line`, `bar` or `area`, overriding `variant` for that one series: bars plus a line is `variant = "bar"` with `{ key = "target", mark = "line" }`.
- **`sort`**, **`curve`**, **`format`**/**`unit`**, **`x_label`**/**`y_label`** — ordering, how lines join, number format (shared with `metric`), and axis titles.
- **`colors`** — pins a pie/donut slice (by its `x_key` value) or a `group_key` group to a color; leave colors unset otherwise.

```toml
[[widgets]]
type = "chart"
id = "cost-mix"
title = "Cost by machine and shift"
variant = "bar"
stack = "stacked"
data_key = "cost_by_shift"
x_key = "machine"
group_key = "shift"
series = [{ key = "cost", label = "Cost" }]
format = "currency"
```

### `line-chart` / `bar-chart` — retired, write `chart`

Aliases the platform and `harumi dashboard validate` read as `chart` with `variant = "line"` / `"bar"` (an explicit `variant` wins). Same other fields as `chart`. Kept only for specs written before `chart` existed.

### `gantt-chart` — deprecated, use `timeline`

The shape for job-shop / scheduling solver output: one row per resource/machine, one bar per task.

```toml
[[widgets]]
type = "gantt-chart"
id = "schedule"
title = "Machine schedule"
tasks_key = "schedule"
time_unit = "min"
```

Matching `output.json`:

```json
{
  "schedule": [
    { "resource": "Machine 1", "task": "Job A op1", "start": 0, "end": 45 },
    { "resource": "Machine 1", "task": "Job B op1", "start": 45, "end": 90 },
    { "resource": "Machine 2", "task": "Job A op2", "start": 45, "end": 120, "group": "Job A" }
  ]
}
```

Semantics worth knowing:

- `resource_key`/`label_key`/`start_key`/`end_key` default to `resource`/`task`/`start`/`end` and are fields within each task object, not dot-paths.
- Set either `end_key` or `duration_key` (added to the start). If both are set, `end_key` wins. A task resolving neither is dropped from the chart.
- `color_key` names a field grouping tasks into a categorical color (e.g. tasks belonging to the same job).
- `colors` pins specific `color_key` values to specific Tailwind color names (or a `{ light, dark }` pair of names), e.g. `colors = { "Late job" = "red-600", "Unassigned" = { light = "gray-500", dark = "gray-400" } }` — hex is not accepted — every other value keeps auto-cycling through the default palette (skipping any color pinned here). Same field on `timeline`.
- `time_unit` is either a plain display suffix (e.g. `"min"`, the default reading — start/end/duration are bare numbers with that unit) or a wall-clock sentinel: `"epoch"` (seconds since epoch), `"epoch_ms"` (milliseconds), or `"iso"` (an ISO 8601 string) — any of the three render as a real date/time instead of a bare number, and scale a `[clock]` play bar's playback speed accordingly.

`timeline` is the same shape plus more: fragmented tasks fold into one item with gaps (`id_key`), non-working spans render as background bands (`regions_key` + `region_*`), and a `[clock]` section (see below) drives a now-marker over it.

### `custom` — HTML in a sandboxed frame

`source` is a repo HTML path (e.g. `widgets/board.html`), `output:<path>` for a file written by the run, or `app` for the project's deployed Streamlit app.

- **`chrome`**: defaults to `none` (frameless; `title`/`subtitle` and the card action bar are hidden, and the HTML draws the whole panel). Set `chrome = "card"` to wrap it in a standard widget card with a header and expand action.
- **Auto-sizing**: omit `height` so the frame grows and shrinks with its content (up to 6000 px), or set `height` / call `harumi.resize(height)` to pin it.
- **SDK (`window.harumi`)**: `harumi.context` (including `activeRun` and `expanded`), `harumi.getOutput(path?)`, `harumi.getRuns()`, `harumi.onChange(cb)`, `harumi.expand()`, `harumi.download(filename, data, mime?)` (both click-gated), plus `harumi.inputs.*` when `capabilities` includes `"inputs"` and `harumi.run({ inputs })` when it includes `"run"`. `window.Chart` (Chart.js 4) is preloaded.
- **Theme & starter classes**: style with CSS variables (`var(--foreground)`, `--border`, etc.) and starter classes (`h-panel`, `h-row`, `h-field`, `h-label`, `h-hint`, `h-value`, `h-input`, `h-slider`, `h-button`, `h-note`), plus `h-flow`, `h-card`, and `h-cell` for gap-free wrapping layouts (`--h-grow`, `--h-basis`).

## Datasets, metrics, and the clock

Beyond `[[widgets]]`, a spec can declare three more top-level sections, all checked by `harumi dashboard validate` the same way a widget is — an invalid entry is reported and dropped, not silently rendered wrong:

- **`[[datasets]]`** — names a dataset's shape once instead of restating it per widget. Needs `id`, `kind` (`intervals`\|`records`\|`timeline`\|`scalars`), `source_key` (a dot-path into `output.json`), and a `[datasets.roles]` sub-table naming which fields play which role: `intervals` needs `start` plus `end` or `duration`; `timeline` needs `at` or `start` plus `value`; `records`/`scalars` need no roles at all.
- **`[[metrics]]`** — a KPI as a single read-only SQL query, run against the declared datasets and exposed to any widget under `metrics.<id>`. `sql` must be exactly one `SELECT`/`WITH`/`FROM`/`DESCRIBE`/`SUMMARIZE` statement — no writes, no `ATTACH`/`COPY`/`INSTALL`/`LOAD`/`PRAGMA`, and no table function that reads a path or URL (`read_csv`, `read_parquet`, `postgres_scan`, ...).
- **`[clock]`** — turns one `intervals` dataset into a play/pause/scrub bar, drawn at the top of each `timeline` and `gantt-chart` card (a `[clock]` with neither is reported as a config error by the dashboard). `dataset` must name a declared `intervals` dataset, or (with no `[[datasets]]` entry needed) a `gantt-chart`/`timeline` widget's own id, suffixed `__source` (e.g. `dataset = "schedule__source"` for `id = "schedule"`) — its rendered schedule counts as an implicit `intervals` dataset. `speed` is optional and, if set, must be a positive finite number.

```toml
[[datasets]]
id = "schedule"
kind = "intervals"
source_key = "schedule"

[datasets.roles]
start = "start"
end = "end"

[[metrics]]
id = "makespan"
sql = "SELECT max(end) - min(start) AS value FROM schedule"

[clock]
dataset = "schedule"
speed = 30
```

## Layout

`title` is per-dashboard, at the top level of each spec:

```toml
title = "Cost breakdown"   # picker label; optional
```

There is nothing to lay out by hand: the dashboard packs widgets into rows in declaration order. Consecutive `metric` cards share a row, `chart`/`treemap`/`heatmap` pair two per row, and `table`/`timeline`/`gantt-chart`/`map` take a row each. Put the `metric` widgets first so the headline numbers sit on top. An old `[layout] columns` is still accepted but ignored.

## Validating

```bash
harumi dashboard widgets                           # the reference table above, always current
harumi dashboard validate                          # every ./dashboard/*.toml, else ./dashboard.toml
harumi dashboard validate ./dashboard/costs.toml   # just one spec
harumi dashboard validate --ref feature/solver-v2  # the repo's specs on a branch
harumi dashboard validate --against ./output.json  # + check dot-paths against a local file
harumi dashboard validate --latest                 # + check dot-paths against the latest run's output.json
harumi dashboard validate --run <RUN_ID>           # + a specific run
```

With no `PATH` it validates **every** spec it finds (locally, or in the repo with `--ref`), printing each filename as a heading, and exits non-zero if any spec would drop a widget, dataset, metric, or clock entry, isn't valid TOML, or (when checking dot-paths) would render a widget empty.
