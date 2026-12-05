"""Tests for harumi.dashboard: the widget contract loaded from the vendored
schema artifact, dashboard spec discovery, and the spec validator.
"""

from __future__ import annotations

import importlib
from unittest import mock

import pytest

from harumi.dashboard import (
    DashboardTomlError,
    local_dashboard_paths,
    parse_clock_entry,
    parse_dataset_entry,
    parse_metric_entry,
    parse_widget_entry,
    pick_dashboard_paths,
    deprecation_warnings,
    resolve_path,
    validate_dashboard_toml,
    widget_schemas,
)


def test_schema_artifact_is_loaded_not_hardcoded():
    """The whole point of vendoring: an unusable artifact must fail loudly
    rather than fall back to a stale built-in contract that reports a broken
    spec as fine."""
    from harumi.dashboard import SCHEMA_ARTIFACT_PATH, DashboardSchemaError, _artifact, schema_version

    assert SCHEMA_ARTIFACT_PATH.is_file(), "the artifact ships inside the package"
    assert schema_version() >= 1

    # Patch the artifact path's own `read_text`, not `Path.read_text` globally,
    # so an unrelated file read inside this test can't fail too.
    _artifact.cache_clear()
    try:
        with mock.patch.object(type(SCHEMA_ARTIFACT_PATH), "read_text", side_effect=OSError("boom")):
            with pytest.raises(DashboardSchemaError):
                _artifact()
    finally:
        _artifact.cache_clear()


@pytest.mark.parametrize(
    ("artifact", "expected_fragment"),
    [
        ("not json at all {{{", "not valid JSON"),
        ('["a", "list"]', "not a JSON object"),
        ('{"version": 1}', "no widgetTypes"),
        ('{"version": 1, "widgetTypes": ["nope"]}', "non-object entry"),
        ('{"version": 1, "widgetTypes": [{"fields": []}]}', "no string type"),
        ('{"version": 1, "widgetTypes": [{"type": "metric"}]}', "no fields array"),
        (
            '{"version": 1, "widgetTypes": [{"type": "metric", "fields": [{"required": true}]}]}',
            "no tomlKey",
        ),
        # A typo in a field's type would otherwise make that field impossible to
        # satisfy — validation would silently accept widgets the platform drops,
        # the exact failure this contract exists to catch.
        (
            '{"version": 1, "widgetTypes": [{"type": "metric", "fields": '
            '[{"tomlKey": "value_key", "type": "strnig"}]}]}',
            'unknown type "strnig"',
        ),
        (
            '{"version": 1, "widgetTypes": [{"type": "metric", "fields": '
            '[{"tomlKey": "format", "type": "enum"}]}]}',
            "enum with no values",
        ),
    ],
)
def test_malformed_artifact_raises_a_clear_error(artifact, expected_fragment, tmp_path, monkeypatch):
    """A broken artifact must produce DashboardSchemaError, not a KeyError or a
    quietly weakened contract."""
    import harumi.dashboard as dashboard_module
    from harumi.dashboard import DashboardSchemaError

    path = tmp_path / "dashboard-schema.json"
    path.write_text(artifact, encoding="utf-8")
    monkeypatch.setattr(dashboard_module, "SCHEMA_ARTIFACT_PATH", path)

    dashboard_module._artifact.cache_clear()
    dashboard_module.widget_schemas.cache_clear()
    try:
        with pytest.raises(DashboardSchemaError) as exc:
            dashboard_module.widget_schemas()
        assert expected_fragment in str(exc.value)
    finally:
        dashboard_module._artifact.cache_clear()
        dashboard_module.widget_schemas.cache_clear()


def test_importing_the_cli_does_not_read_the_artifact():
    """Regression guard. `cli.py` imports `harumi.dashboard` at module level, so
    loading the contract eagerly would make a corrupt artifact break *every*
    command — `harumi --version`, `harumi login` — not just the dashboard ones.
    The schema this replaced was a hardcoded dict that couldn't fail, so eager
    loading would be a real regression.
    """
    import harumi.dashboard as dashboard_module

    dashboard_module._artifact.cache_clear()
    dashboard_module.widget_schemas.cache_clear()
    with mock.patch.object(
        type(dashboard_module.SCHEMA_ARTIFACT_PATH), "read_text", side_effect=AssertionError("read at import")
    ):
        importlib.reload(importlib.import_module("harumi.cli"))

    # And the discovery rule keeps working without the artifact, so
    # `harumi dashboard list` survives a bad JSON file.
    assert dashboard_module.pick_dashboard_paths(["dashboard.toml"]) == ["dashboard.toml"]


class TestCustomWidget:
    @staticmethod
    def _entry(**extra):
        return {"type": "custom", "id": "cw", "title": "CW", "source": "widgets/board.html", **extra}

    def test_keeps_props_and_known_capabilities(self):
        widget, issue = parse_widget_entry(
            self._entry(capabilities=["inputs", "run", "teleport", "inputs"], props={"key": "m.x", "n": [1, 2]}, width="half")
        )
        assert issue is None and widget is not None
        assert widget["capabilities"] == ["inputs", "run"]
        assert widget["props"] == {"key": "m.x", "n": [1, 2]}
        assert widget["width"] == "half"

    @pytest.mark.parametrize(
        "source",
        ["", "output:", "/etc/passwd", "../x.html", "widgets/../x.html", "a//b.html", "widgets/board.js", "output:../x.html"],
    )
    def test_a_bad_source_is_rejected(self, source):
        widget, issue = parse_widget_entry(self._entry(source=source))
        assert widget is None and issue is not None and "custom" in issue.message

    def test_a_missing_repo_file_is_reported_but_the_widget_is_kept(self):
        body = "[[widgets]]\ntype = 'custom'\nid = 'cw'\ntitle = 'CW'\nsource = 'widgets/board.html'\n"
        widgets, issues = validate_dashboard_toml(body, repo_file_exists=lambda p: False)
        assert len(widgets) == 1
        assert [i.label for i in issues] == ["missing"] and not issues[0].dropped
        _, ok = validate_dashboard_toml(body, repo_file_exists=lambda p: p == "widgets/board.html")
        assert ok == []

    def test_output_sources_are_never_checked_against_the_repo(self):
        body = "[[widgets]]\ntype = 'custom'\nid = 'cw'\ntitle = 'CW'\nsource = 'output:a.html'\n"
        _, issues = validate_dashboard_toml(body, repo_file_exists=lambda p: False)
        assert issues == []


class TestParseWidgetEntry:
    def test_parses_a_minimal_valid_entry_for_every_type(self):
        entries = {
            "metric": {"type": "metric", "id": "m", "title": "M", "value_key": "totals.x"},
            "table": {
                "type": "table",
                "id": "t",
                "title": "T",
                "rows_key": "rows",
                "columns": [{"key": "name", "label": "Name"}],
            },
            "treemap": {
                "type": "treemap",
                "id": "tm",
                "title": "TM",
                "items_key": "categories",
                "value_key": "cost",
                "name_key": "name",
            },
            "heatmap": {
                "type": "heatmap",
                "id": "hm",
                "title": "HM",
                "items_key": "hourly",
            },
            "chart": {
                "type": "chart",
                "id": "c",
                "title": "C",
                "variant": "line",
                "data_key": "series",
                "x_key": "label",
                "series": [{"key": "value"}],
            },
            "gantt-chart": {"type": "gantt-chart", "id": "g", "title": "G", "tasks_key": "schedule"},
            "timeline": {"type": "timeline", "id": "tl", "title": "TL", "items_key": "schedule"},
            "map": {"type": "map", "id": "mp", "title": "MP", "points_key": "stops"},
            **{
                control: {"type": control, "id": control, "title": "C", "input": "demand_multiplier"}
                for control in (
                    "input-number",
                    "input-slider",
                    "input-toggle",
                    "input-select",
                    "input-text",
                    "input-date",
                    "input-file",
                )
            },
            "run-button": {"type": "run-button", "id": "rerun", "title": "Re-run"},
            "inputs": {"type": "inputs", "id": "form", "title": "Scenario", "only": ["demand_multiplier"]},
            "custom": {"type": "custom", "id": "cw", "title": "CW", "source": "widgets/board.html"},
        }
        for type_, entry in entries.items():
            widget, issue = parse_widget_entry(entry)
            assert issue is None, f"{type_} should parse cleanly"
            assert widget is not None and widget["type"] == type_
        # Every type the artifact declares must have a minimal entry above —
        # missing one here would mean this "every type" test silently stopped
        # covering a type without anyone noticing, the same drift the
        # re-vendor step above exists to catch.
        assert set(entries) == set(widget_schemas())

    def test_rejects_unknown_widget_type(self):
        widget, issue = parse_widget_entry({"type": "pie-chart", "id": "p", "title": "P"})
        assert widget is None
        assert issue is not None and issue.entity_id == "p"
        assert "unknown type" in issue.message

    def test_rejects_missing_type_id_title(self):
        widget, issue = parse_widget_entry({"type": "metric", "title": "M", "value_key": "x"})
        assert widget is None and issue is not None

    def test_reports_missing_required_field(self):
        widget, issue = parse_widget_entry({"type": "metric", "id": "m", "title": "M"})
        assert widget is None
        assert issue is not None and "value_key" in issue.message

    def test_unknown_enum_value_is_dropped_not_fatal(self):
        widget, issue = parse_widget_entry(
            {"type": "metric", "id": "m", "title": "M", "value_key": "x", "format": "scientific-notation"}
        )
        assert issue is None
        assert widget is not None and "format" not in widget

    def test_colors_table_drops_an_invalid_entry_but_keeps_the_valid_ones(self):
        widget, issue = parse_widget_entry(
            {
                "type": "gantt-chart",
                "id": "g",
                "title": "G",
                "tasks_key": "schedule",
                "colors": {"Good": "red-500", "Hex": "#ef4444", "Bad": "not-a-color"},
            }
        )
        assert issue is None
        assert widget is not None
        assert widget["colors"] == {"Good": "red-500"}

class TestParseDatasetEntry:
    def test_parses_a_minimal_intervals_dataset(self):
        dataset, issue = parse_dataset_entry(
            {"id": "schedule", "kind": "intervals", "source_key": "schedule", "roles": {"start": "start", "end": "end"}}
        )
        assert issue is None
        assert dataset == {
            "id": "schedule",
            "kind": "intervals",
            "source_key": "schedule",
            "roles": {"start": "start", "end": "end"},
        }

    def test_unknown_kind_is_rejected(self):
        dataset, issue = parse_dataset_entry({"id": "d", "kind": "graph", "source_key": "rows"})
        assert dataset is None
        assert issue is not None and 'unknown kind "graph"' in issue.message

    def test_intervals_needs_start_and_end_or_duration(self):
        dataset, issue = parse_dataset_entry({"id": "d", "kind": "intervals", "source_key": "s", "roles": {"start": "s"}})
        assert dataset is None
        assert issue is not None and '"end" or "duration"' in issue.message

    def test_intervals_accepts_duration_instead_of_end(self):
        dataset, issue = parse_dataset_entry(
            {"id": "d", "kind": "intervals", "source_key": "s", "roles": {"start": "s", "duration": "dur"}}
        )
        assert issue is None and dataset is not None

    def test_timeline_needs_an_instant_and_a_value(self):
        dataset, issue = parse_dataset_entry({"id": "d", "kind": "timeline", "source_key": "s", "roles": {"at": "t"}})
        assert dataset is None
        assert issue is not None and '"value"' in issue.message

    def test_timeline_accepts_start_instead_of_at(self):
        dataset, issue = parse_dataset_entry(
            {"id": "d", "kind": "timeline", "source_key": "s", "roles": {"start": "t", "value": "v"}}
        )
        assert issue is None and dataset is not None


class TestParseMetricEntry:
    def test_parses_a_minimal_metric(self):
        metric, issue = parse_metric_entry({"id": "makespan", "sql": "SELECT max(end) FROM schedule"})
        assert issue is None
        assert metric == {"id": "makespan", "sql": "SELECT max(end) FROM schedule"}

    def test_missing_sql_is_rejected(self):
        metric, issue = parse_metric_entry({"id": "m"})
        assert metric is None
        assert issue is not None and 'missing or invalid "sql"' in issue.message

    def test_a_write_query_is_rejected_by_the_sql_guard(self):
        metric, issue = parse_metric_entry({"id": "m", "sql": "DROP TABLE t"})
        assert metric is None
        assert issue is not None and issue.entity_id == "m"
        assert "read-only" in issue.message

    def test_time_key_is_carried_when_present(self):
        metric, issue = parse_metric_entry({"id": "occupancy", "sql": "SELECT 1", "time_key": "t"})
        assert issue is None
        assert metric is not None and metric["time_key"] == "t"

    def test_a_blank_time_key_is_dropped_not_carried(self):
        metric, issue = parse_metric_entry({"id": "m", "sql": "SELECT 1", "time_key": "  "})
        assert issue is None
        assert metric is not None and "time_key" not in metric


class TestParseClockEntry:
    def test_a_valid_clock_parses(self):
        clock, message = parse_clock_entry({"dataset": "schedule", "speed": 60}, {"schedule": "intervals"})
        assert message is None
        assert clock == {"dataset": "schedule", "speed": 60}

    def test_unknown_dataset_is_rejected(self):
        clock, message = parse_clock_entry({"dataset": "nope"}, {"schedule": "intervals"})
        assert clock is None
        assert message is not None and 'no dataset "nope"' in message

    def test_a_non_intervals_dataset_is_rejected(self):
        clock, message = parse_clock_entry({"dataset": "rows"}, {"rows": "records"})
        assert clock is None
        assert message is not None and "is records, but a clock needs an intervals dataset" in message

    @pytest.mark.parametrize("speed", [0, -1, float("inf"), float("nan"), "fast", True])
    def test_invalid_speed_is_rejected(self, speed):
        clock, message = parse_clock_entry({"dataset": "schedule", "speed": speed}, {"schedule": "intervals"})
        assert clock is None
        assert message is not None and '"speed" must be a positive finite number' in message

    def test_an_oversized_integer_speed_is_rejected_not_a_crash(self):
        # tomllib parses a TOML integer into an arbitrary-precision Python int
        # with no 64-bit bound check, so `speed = 10**400` parses fine.
        # math.isfinite() converts its argument to a C double and raises
        # OverflowError for anything outside float range instead of
        # returning False — this used to crash instead of reporting a
        # rejection.
        clock, message = parse_clock_entry({"dataset": "schedule", "speed": 10**400}, {"schedule": "intervals"})
        assert clock is None
        assert message is not None and '"speed" must be a positive finite number' in message

class TestValidateDashboardTomlDatasetsMetricsClock:
    """`validate_dashboard_toml` used to only look at `[[widgets]]` — a bad
    `[[datasets]]`/`[[metrics]]`/`[clock]` entry was invisible to `harumi
    dashboard validate` and only surfaced as an error banner on the platform,
    later and to a different audience."""

    def test_a_full_spec_with_all_four_sections_validates_clean(self):
        raw = """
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

[[widgets]]
type = "metric"
id = "objective"
title = "Objective"
value_key = "objective"
"""
        widgets, issues = validate_dashboard_toml(raw)
        assert len(widgets) == 1
        assert issues == []

    def test_a_bad_dataset_is_reported(self):
        raw = """
[[datasets]]
id = "schedule"
kind = "not-a-kind"
source_key = "schedule"
"""
        _, issues = validate_dashboard_toml(raw)
        assert len(issues) == 1
        assert issues[0].entity_id == "schedule"
        assert "unknown kind" in issues[0].message

    def test_a_duplicate_dataset_id_is_reported(self):
        raw = """
[[datasets]]
id = "schedule"
kind = "records"
source_key = "a"

[[datasets]]
id = "schedule"
kind = "records"
source_key = "b"
"""
        _, issues = validate_dashboard_toml(raw)
        assert len(issues) == 1 and "duplicate id" in issues[0].message

    def test_a_non_select_metric_is_reported(self):
        raw = """
[[metrics]]
id = "danger"
sql = "DELETE FROM schedule"
"""
        _, issues = validate_dashboard_toml(raw)
        assert len(issues) == 1
        assert issues[0].entity_id == "danger"
        assert "DELETE" in issues[0].message

    def test_a_clock_naming_an_undeclared_dataset_is_reported(self):
        raw = """
[clock]
dataset = "nope"
"""
        _, issues = validate_dashboard_toml(raw)
        assert len(issues) == 1 and 'no dataset "nope"' in issues[0].message

    def test_a_time_keyed_metric_with_a_clock_validates_clean(self):
        raw = """
[[datasets]]
id = "schedule"
kind = "intervals"
source_key = "schedule"

[datasets.roles]
start = "start"
end = "end"

[[metrics]]
id = "occupancy"
time_key = "t"
sql = "SELECT 1 AS t, 2 AS value"

[clock]
dataset = "schedule"
"""
        _, issues = validate_dashboard_toml(raw)
        assert issues == []

    def test_a_time_keyed_metric_without_a_clock_is_reported(self):
        raw = """
[[metrics]]
id = "occupancy"
time_key = "t"
sql = "SELECT 1 AS t, 2 AS value"
"""
        _, issues = validate_dashboard_toml(raw)
        assert len(issues) == 1
        assert issues[0].entity_id == "occupancy"
        assert '"time_key" requires a [clock] section' in issues[0].message

    def test_a_clock_can_name_a_timeline_widgets_synthesized_dataset(self):
        """No `[[datasets]]` entry at all — the clock names the dataset a bare
        `timeline` widget implies, the same way the platform's
        `synthesizeDatasets` lets it without an explicit declaration."""
        raw = """
[[widgets]]
type = "timeline"
id = "schedule"
title = "Schedule"
items_key = "ops"

[clock]
dataset = "schedule__source"
"""
        _, issues = validate_dashboard_toml(raw)
        assert issues == []

class TestResolvePath:
    def test_resolves_nested_dot_path(self):
        assert resolve_path({"totals": {"revenue": 100}}, "totals.revenue") == 100

    def test_missing_path_is_none(self):
        assert resolve_path({"totals": {}}, "totals.revenue") is None

class TestValidateDashboardToml:
    def test_invalid_toml_raises(self):
        with pytest.raises(DashboardTomlError):
            validate_dashboard_toml("not = [valid toml")

    def test_dropped_widget_is_reported(self):
        raw = """
[[widgets]]
type = "metric"
id = "revenue"
title = "Revenue"
valueKey = "totals.revenue"
"""
        widgets, issues = validate_dashboard_toml(raw)
        assert widgets == []
        assert len(issues) == 1 and issues[0].dropped is True

    def test_unresolved_dot_path_is_reported_but_not_dropped(self):
        raw = """
[[widgets]]
type = "metric"
id = "objective"
title = "Objective"
value_key = "totals.objective"
"""
        widgets, issues = validate_dashboard_toml(raw, output={"objective": 42})
        assert len(widgets) == 1
        assert len(issues) == 1 and issues[0].dropped is False
        assert "totals.objective" in issues[0].message

    def test_resolved_dot_path_has_no_issues(self):
        raw = """
[[widgets]]
type = "metric"
id = "objective"
title = "Objective"
value_key = "objective"
"""
        widgets, issues = validate_dashboard_toml(raw, output={"objective": 42})
        assert len(widgets) == 1
        assert issues == []

    def test_top_level_title_and_layout_are_accepted_and_ignored(self):
        """`title` is the dashboard's picker label when a project has several
        specs — the validator only cares about widgets, so it must not treat
        either non-widget table as a problem."""
        raw = """
title = "Machine schedule"

[layout]
columns = 3

[[widgets]]
type = "metric"
id = "objective"
title = "Objective"
value_key = "objective"
"""
        widgets, issues = validate_dashboard_toml(raw)
        assert len(widgets) == 1
        assert issues == []


class TestColorAndMapWarnings:
    """`parse_widget_entry` mirrors the platform's permissive parse, which drops an
    invalid color or a non-https `tile_url` without a word. `validate` has to say so,
    or a spec that used hex before schema v12 passes clean while losing its colors."""

    @staticmethod
    def _validate(body: str):
        return validate_dashboard_toml(body)

    @staticmethod
    def _series(color: str) -> str:
        return (
            "[[widgets]]\ntype = 'line-chart'\nid = 'c'\ntitle = 'C'\ndata_key = 'rows'\nx_key = 'x'\n"
            f"series = [{{ key = 'v', color = {color} }}]\n"
        )

    @pytest.mark.parametrize(
        "color",
        ["'red-600'", "{ light = 'green-600', dark = 'green-400' }", "'black'"],
    )
    def test_a_valid_series_color_is_not_flagged(self, color):
        widgets, issues = self._validate(self._series(color))
        assert len(widgets) == 1
        assert widgets[0]["series"][0]["color"]  # kept, not dropped
        assert issues == []

    def test_a_hex_series_color_is_flagged_and_the_widget_still_renders(self):
        widgets, issues = self._validate(self._series("'#ef4444'"))
        assert len(widgets) == 1
        assert "color" not in widgets[0]["series"][0]  # dropped, as the platform does
        assert len(issues) == 1
        assert issues[0].dropped is False and issues[0].label == "ignored"
        assert "#ef4444" in issues[0].message and "hex isn't supported" in issues[0].message
        assert "series[1].color" in issues[0].message

    @pytest.mark.parametrize(
        "color",
        [
            "'reed-600'",  # typo
            "'red'",  # a hue with no shade is not a name in colorNames
            "{ light = 'green-600', dark = 'nope' }",  # pair with one bad half
            "{ light = 'green-600' }",  # pair missing its dark half
        ],
    )
    def test_other_invalid_series_colors_are_flagged(self, color):
        widgets, issues = self._validate(self._series(color))
        assert len(widgets) == 1
        assert len(issues) == 1 and issues[0].dropped is False
        assert "hex isn't supported" not in issues[0].message

    def test_a_map_with_neither_points_nor_routes_is_flagged(self):
        widgets, issues = self._validate("[[widgets]]\ntype = 'map'\nid = 'm'\ntitle = 'M'\n")
        assert len(widgets) == 1
        assert len(issues) == 1 and "renders nothing" in issues[0].message

    @pytest.mark.parametrize("url", ["http://tiles.example.com/{z}/{x}/{y}.png", "//tiles.example.com/x", "HTTPS://t/{z}"])
    def test_a_non_https_tile_url_is_flagged(self, url):
        raw = f"[[widgets]]\ntype = 'map'\nid = 'm'\ntitle = 'M'\npoints_key = 'rows'\ntile_url = '{url}'\n"
        _, issues = self._validate(raw)
        assert len(issues) == 1 and "tile_url" in issues[0].message

class TestValidateTimeline:
    """The point of re-vendoring: before the refresh `harumi dashboard validate`
    called a valid timeline spec an unknown type and dropped it."""

    def test_a_timeline_missing_its_required_key_is_dropped(self):
        raw = """
[[widgets]]
type = "timeline"
id = "schedule"
title = "Machine schedule"
"""
        widgets, issues = validate_dashboard_toml(raw)
        assert widgets == []
        assert len(issues) == 1 and issues[0].dropped is True

    def test_an_unresolved_regions_path_is_reported(self):
        """`regions_key` is a dot-path into output.json, so a typo in it must be
        caught the same way `items_key` is — not silently render zero bands."""
        raw = """
[[widgets]]
type = "timeline"
id = "schedule"
title = "Machine schedule"
items_key = "schedule"
regions_key = "paradas"
"""
        _, issues = validate_dashboard_toml(raw, output={"schedule": [{"resource": "M1"}]})
        assert any("paradas" in issue.message for issue in issues)


class TestPickDashboardPaths:
    def test_folder_specs_first_alphabetically_then_the_legacy_root(self):
        assert pick_dashboard_paths(
            [
                "main.py",
                "dashboard/schedule.toml",
                "dashboard.toml",
                "dashboard/costs.toml",
            ]
        ) == ["dashboard/costs.toml", "dashboard/schedule.toml", "dashboard.toml"]

    def test_orders_by_code_point_like_the_platform_picker(self):
        """`discovery.ts` sorts by code point, matching `sorted()`.

        It used `localeCompare` until that was aligned, and these are exactly
        the names the two disagreed on — a leading underscore, and a `-`/`_`
        pair. `harumi dashboard list` numbers specs in this order, so a
        disagreement meant `harumi dashboard show 1` and the browser's first tab
        could be different files.
        """
        assert pick_dashboard_paths(
            [
                "dashboard/costs_v2.toml",
                "dashboard/Alpha.toml",
                "dashboard/costs-v2.toml",
                "dashboard/_draft.toml",
                "dashboard/beta.toml",
            ]
        ) == [
            "dashboard/Alpha.toml",
            "dashboard/_draft.toml",
            "dashboard/beta.toml",
            "dashboard/costs-v2.toml",
            "dashboard/costs_v2.toml",
        ]

    def test_ignores_non_toml_nested_and_unrelated_paths(self):
        assert pick_dashboard_paths(
            [
                "dashboard/README.md",
                "dashboard/archive/old.toml",
                "dashboards/other.toml",
                "harumi.toml",
            ]
        ) == []

class TestLocalDashboardPaths:
    def test_finds_folder_specs_then_the_root_file(self, tmp_path):
        (tmp_path / "dashboard").mkdir()
        (tmp_path / "dashboard" / "schedule.toml").write_text("")
        (tmp_path / "dashboard" / "costs.toml").write_text("")
        (tmp_path / "dashboard" / "notes.md").write_text("")
        (tmp_path / "dashboard.toml").write_text("")

        assert local_dashboard_paths(tmp_path) == [
            "dashboard/costs.toml",
            "dashboard/schedule.toml",
            "dashboard.toml",
        ]

# ------------------------------------------------------------------ #
#  aliases + series marks                                            #
# ------------------------------------------------------------------ #
#
# The platform folds retired widget types (`line-chart`/`bar-chart`) into
# `chart` at parse time and describes that in the artifact's optional `aliases`
# map. These patch the loaders so they pin the validator's behavior regardless
# of what the vendored artifact currently carries.

from harumi import dashboard as dash  # noqa: E402

_CHART_ALIASES = {
    "line-chart": {"type": "chart", "set": {"variant": "line"}},
    "bar-chart": {"type": "chart", "set": {"variant": "bar"}},
}

_LEGACY_ENTRY = {
    "type": "line-chart",
    "id": "trend",
    "title": "Trend",
    "data_key": "timeseries",
    "x_key": "label",
    "series": [{"key": "value"}],
}


def test_resolve_alias_rewrites_type_and_fills_implied_keys():
    with mock.patch.object(dash, "widget_aliases", return_value=_CHART_ALIASES):
        assert dash.resolve_alias({"type": "bar-chart", "id": "x"}) == {
            "type": "chart",
            "variant": "bar",
            "id": "x",
        }


def test_parse_widget_entry_treats_an_aliased_type_as_its_target():
    chart_fields = (
        dash.WidgetField("variant", required=True, kind="enum", values=("line", "bar")),
        dash.WidgetField("data_key", required=True),
        dash.WidgetField("x_key", required=True),
        dash.WidgetField("series", required=True, kind="series"),
    )
    # Nested rather than a parenthesized `with (...)`: that form is only
    # supported from Python 3.10 and this package declares >= 3.9.
    with mock.patch.object(dash, "widget_aliases", return_value=_CHART_ALIASES):
        with mock.patch.object(dash, "widget_schemas", return_value={"chart": chart_fields}):
            widget, issue = parse_widget_entry(dict(_LEGACY_ENTRY))
    assert issue is None
    assert widget is not None
    assert widget["type"] == "chart"
    assert widget["variant"] == "line"


def test_parse_widget_entry_still_rejects_a_retired_type_without_an_alias():
    with mock.patch.object(dash, "widget_aliases", return_value={}):
        with mock.patch.object(dash, "widget_schemas", return_value={"chart": ()}):
            widget, issue = parse_widget_entry(dict(_LEGACY_ENTRY))
    assert widget is None
    assert issue is not None and 'unknown type "line-chart"' in issue.message


def test_a_series_mark_is_kept_when_valid_and_dropped_when_not():
    with mock.patch.object(dash, "series_marks", return_value=("line", "bar", "area")):
        series = dash._coerce_series([{"key": "a", "mark": "bar"}, {"key": "b", "mark": "pie"}])
    assert series == [
        {"key": "a", "label": "a", "mark": "bar"},
        {"key": "b", "label": "b"},
    ]


def test_an_invalid_series_mark_is_reported_as_ignored_without_dropping_the_widget():
    widget = {"id": "w", "type": "chart"}
    entry = {"series": [{"key": "a", "mark": "pie"}]}
    schemas = {"chart": (dash.WidgetField("series", kind="series"),)}
    with mock.patch.object(dash, "series_marks", return_value=("line", "bar", "area")):
        with mock.patch.object(dash, "widget_schemas", return_value=schemas):
            issues = dash.widget_warnings(entry, widget)
    assert len(issues) == 1
    assert issues[0].dropped is False and issues[0].label == "ignored"
    assert "mark" in issues[0].message and "line, bar, area" in issues[0].message


class TestDeprecations:
    """The artifact's `deprecated` block, surfaced as notices that never drop a widget."""

    def test_a_deprecated_widget_type_names_its_replacement(self):
        raw = "[[widgets]]\ntype = 'gantt-chart'\nid = 'g'\ntitle = 'G'\ntasks_key = 'schedule'\n"
        issues = deprecation_warnings(raw)
        assert len(issues) == 1
        notice = issues[0]
        assert notice.label == "deprecated" and not notice.dropped
        assert 'use "timeline"' in notice.message

    def test_current_widgets_and_sections_raise_nothing(self):
        raw = "[[widgets]]\ntype = 'inputs'\nid = 'f'\ntitle = 'F'\n"
        issues = deprecation_warnings(raw)
        assert issues == []
