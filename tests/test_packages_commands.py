"""harumi packages catalog / list / add / rm / set / reset."""

from __future__ import annotations

import json

from typer.testing import CliRunner

import harumi.cli as cli
from tests.test_cli import api, isolated_harumi_home  # noqa: F401 - fixtures

runner = CliRunner()

CATALOG = {
    "packages": [
        {
            "name": "ortools",
            "label": "OR-Tools",
            "category": "solvers",
            "description": "Google OR-Tools",
            "default_in_base": True,
            "requires_kernel_family": None,
        },
        {
            "name": "polars",
            "label": "Polars",
            "category": "data",
            "description": "Fast DataFrame library",
            "default_in_base": False,
            "requires_kernel_family": None,
        },
    ]
}

CURRENT = {
    "project_id": "proj-1",
    "ref": "main",
    "kernel_spec": "or_python_small",
    "customized": True,
    "packages": ["ortools", "pandas"],
    "source": "harumi.toml",
    "editable": True,
    "extra_internal": "ignored",
}


def test_packages_catalog_json(api):
    api.route("GET", "/api/sandbox/packages", CATALOG)

    res = runner.invoke(cli.app, ["packages", "catalog", "--json"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.stdout) == CATALOG["packages"]


def test_packages_list_json(api):
    api.route("GET", "/api/projects/proj-1/packages", CURRENT)

    res = runner.invoke(cli.app, ["packages", "list", "--json", "--project", "proj-1"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.stdout)
    assert data["packages"] == ["ortools", "pandas"]
    assert "extra_internal" not in data


def test_packages_add_deduplicates_by_canonical_name(api):
    api.route("GET", "/api/projects/proj-1/packages", CURRENT)
    api.route(
        "PUT",
        "/api/projects/proj-1/packages",
        {
            "project_id": "proj-1",
            "branch": "main",
            "kernel_spec": "or_python_small",
            "customized": True,
            "packages": ["pandas", "ORTOOLS==9.14.6206", "polars>=1.0"],
            "commit_sha": "abc1234",
            "changed": 1,
        },
    )

    res = runner.invoke(
        cli.app,
        ["packages", "add", "ORTOOLS==9.14.6206", "polars>=1.0", "--project", "proj-1", "--json"],
    )
    assert res.exit_code == 0, res.output
    assert api.body_for("PUT", "/api/projects/proj-1/packages") == {
        "packages": ["pandas", "ORTOOLS==9.14.6206", "polars>=1.0"]
    }


def test_packages_rm_and_reset(api):
    api.route("GET", "/api/projects/proj-1/packages", CURRENT)
    api.route(
        "PUT",
        "/api/projects/proj-1/packages",
        {
            "project_id": "proj-1",
            "branch": "main",
            "kernel_spec": "or_python_small",
            "customized": True,
            "packages": ["ortools"],
            "commit_sha": "def5678",
            "changed": 1,
        },
    )

    res_rm = runner.invoke(cli.app, ["packages", "rm", "pandas", "--project", "proj-1", "--json"])
    assert res_rm.exit_code == 0, res_rm.output
    assert api.body_for("PUT", "/api/projects/proj-1/packages") == {"packages": ["ortools"]}

    api.route(
        "PUT",
        "/api/projects/proj-1/packages",
        {
            "project_id": "proj-1",
            "branch": "main",
            "kernel_spec": "or_python_small",
            "customized": False,
            "packages": ["ortools", "pandas"],
            "commit_sha": "1112223",
            "changed": 1,
        },
    )
    res_reset = runner.invoke(cli.app, ["packages", "reset", "--project", "proj-1", "--json"])
    assert res_reset.exit_code == 0, res_reset.output
    assert api.body_for("PUT", "/api/projects/proj-1/packages") == {"reset_packages": True}


def test_packages_rm_rejects_noop_on_non_customized_project(api):
    api.route(
        "GET",
        "/api/projects/proj-1/packages",
        {**CURRENT, "customized": False},
    )

    res = runner.invoke(cli.app, ["packages", "rm", "nonexistent", "--project", "proj-1"])
    assert res.exit_code != 0
    assert [r.method for r in api.requests] == ["GET"]
