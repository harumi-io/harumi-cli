"""files and share: readable tables, a real answer to a delete, and no UUID typing at a terminal.

Driven against a fake API with the real payload shapes. The tables are rendered at 80 columns, the
width of a default terminal, because an id that is cut there cannot be pasted into the next command.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from typer.testing import CliRunner

from harumi import cli, config, interactive
from harumi.client import Client

runner = CliRunner()
P = "proj-1"
L1, L2, L3 = (f"{i}{i}{i}{i}{i}{i}{i}{i}-aaaa-4bbb-8ccc-00000000000{i}" for i in (1, 2, 3))


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch, isolate_harumi_home):
    """A throwaway home: these tests must not read, or depend on, the real ~/.harumi."""
    isolate_harumi_home(tmp_path / "home")
    monkeypatch.setattr(cli.console, "_width", 80)
    config.save_credentials(access_token="a", refresh_token="r", email="ana@example.com")


def ago(**kw) -> str:
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat()


def link(id_, token, label=None, enabled=True, password=False, **perms):
    return {
        "id": id_, "project_id": P, "token": token, "label": label, "enabled": enabled, "password_set": password,
        "app_enabled": perms.get("app", False), "chat_enabled": perms.get("chat", False),
        "run_history_enabled": perms.get("history", False), "run_control_enabled": perms.get("control", False),
    }


class Api:
    def __init__(self):
        self.files = {
            "inputs/demand.csv": (2048, ago(days=3)),
            "models/model.lp": (1_500_000, ago(hours=5)),
            "data/2026/q3.csv": (90_000_000, ago(days=40)),
        }
        self.links = [
            link(L1, "tok_open", "Client dashboard"),
            link(L2, "tok_wide", None, app=True, chat=True, history=True, control=True),
            link(L3, "tok_off", "Old meeting", enabled=False, password=True),
        ]
        self.truncated = False
        self.calls: list[str] = []
        self.deleted_files: list[str] = []
        self.deleted_links: list[str] = []
        self.rotated: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        p, m = request.url.path, request.method
        self.calls.append(f"{m} {p}")
        if request.url.host == "s3.test":
            return httpx.Response(200, content=b"x")
        if p.endswith("/files") and m == "GET":
            return httpx.Response(200, json={"files": [
                {"name": n, "key": f"{P}/{n}", "size": s, "last_modified": t} for n, (s, t) in self.files.items()
            ], "is_truncated": self.truncated})
        if p.endswith("/files") and m == "DELETE":
            name = request.url.params["path"]
            self.deleted_files.append(name)
            return httpx.Response(200, json={"deleted": 1})  # harumi-api answers 1 for any path
        if p.endswith("/files/download-url"):
            name = request.url.params["path"]
            if name not in self.files:
                return httpx.Response(404, json={"detail": "File not found"})
            return httpx.Response(200, json={"url": f"https://s3.test/{name}", "expires_in": 900})
        if p.endswith("/share-links") and m == "GET":
            return httpx.Response(200, json={"links": self.links})
        if p.endswith("/rotate"):
            lid = p.split("/")[-2]
            if not any(x["id"] == lid for x in self.links):
                return httpx.Response(404, json={"detail": "Share link not found"})
            self.rotated.append(lid)
            return httpx.Response(200, json={**self.links[0], "token": "tok_rotated"})
        if "/share-links/" in p and m == "DELETE":
            lid = p.split("/")[-1]
            if not any(x["id"] == lid for x in self.links):
                return httpx.Response(404, json={"detail": "Share link not found"})
            self.deleted_links.append(lid)
            return httpx.Response(204)
        if "/share-links/" in p and m == "PATCH":
            lid = p.split("/")[-1]
            row = next((x for x in self.links if x["id"] == lid), None)
            return httpx.Response(200, json={**row, **json.loads(request.content)}) if row else httpx.Response(404, json={"detail": "Share link not found"})
        return httpx.Response(404, json={"detail": "not routed"})


@pytest.fixture
def api(monkeypatch):
    a = Api()
    monkeypatch.setattr(cli, "_get_client", lambda *x, **k: Client(api_url="https://api-gcp.harumi.io/api", transport=httpx.MockTransport(a.handler)))
    monkeypatch.setattr(cli, "_resolve_project", lambda p, *a, **k: p or P)
    return a


@pytest.fixture
def no_terminal(monkeypatch):
    monkeypatch.setattr(interactive, "is_interactive", lambda *a, **k: False)


def pick(monkeypatch, value):
    seen = {}

    def select(message, options, *, flag=None, default=None):
        seen.update(message=message, values=[o.value for o in options], labels=[o.label for o in options], flag=flag)
        return value

    monkeypatch.setattr(interactive, "select", select)
    return seen


def plain(text: str) -> str:
    return " ".join(text.split())


# -- files ls -----------------------------------------------------------------------------------------------


# -- files rm -----------------------------------------------------------------------------------------------


def test_removing_a_file_that_is_not_there_says_so_instead_of_reporting_a_deletion(api):
    result = runner.invoke(cli.app, ["files", "rm", "nope.csv", "--yes"])

    out = plain(result.output)
    assert result.exit_code == 1 and "No file called nope.csv" in out and "harumi files ls" in out
    assert api.deleted_files == []  # and nothing was sent


def test_removing_a_folder_name_points_at_the_files_inside(api):
    result = runner.invoke(cli.app, ["files", "rm", "data", "--yes"])

    out = plain(result.output)
    assert result.exit_code == 1 and "data is a folder" in out and "data/2026/q3.csv" in out
    assert api.deleted_files == []


def test_the_question_names_the_file_and_what_it_holds(api, monkeypatch):
    monkeypatch.setattr(interactive, "is_interactive", lambda *a, **k: True)
    result = runner.invoke(cli.app, ["files", "rm", "models/model.lp"], input="n\n")

    out = plain(result.output)
    assert "models/model.lp" in out and "1.4 MB" in out and "Aborted" in out
    assert api.deleted_files == []


def test_a_truncated_listing_cannot_prove_a_file_is_missing_so_it_asks_the_server(api):
    api.truncated = True

    result = runner.invoke(cli.app, ["files", "rm", "late/in/the/alphabet.csv", "--yes"])

    assert result.exit_code == 0 and api.deleted_files == ["late/in/the/alphabet.csv"]


# -- files get ----------------------------------------------------------------------------------------------


def test_a_missing_download_points_at_files_ls(api, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(cli.app, ["files", "get", "nope.csv"])

    out = plain(result.output)
    assert result.exit_code == 1 and "No file called nope.csv" in out and "harumi files ls" in out
    assert not (tmp_path / "nope.csv").exists() and not (tmp_path / "nope.csv.part").exists()


# -- share list ---------------------------------------------------------------------------------------------


def first_column(out: str) -> list[str]:
    cells = []
    for line in out.splitlines():
        parts = [c.strip() for c in line.strip("│ ").split("│")]
        # A wrapped row repeats nothing in the first column; only a cell that starts a row is an id.
        if line.startswith("│") and parts[0] and parts[0].isalnum():
            cells.append(parts[0])
    return cells


def test_every_id_the_list_prints_works_as_an_argument(api):
    """The point of an id column is to copy from it. What is printed must be accepted as-is."""
    out = runner.invoke(cli.app, ["share", "list"]).output
    ids = first_column(out)

    assert len(ids) == 3 and "…" not in out
    for shown in ids:
        result = runner.invoke(cli.app, ["share", "get", shown])
        assert result.exit_code == 0, f"{shown!r} was printed by `share list` but `share get` refused it:\n{result.output}"
        assert shown in result.output


def test_two_links_sharing_a_start_are_not_guessed_between(api):
    api.links[1]["id"] = L1[:8] + "-bbbb-4ccc-8ddd-999999999999"

    result = runner.invoke(cli.app, ["share", "get", L1[:8]])

    assert result.exit_code == 1 and "more than one" in plain(result.output)


def test_share_list_does_not_print_the_tokens(api):
    out = runner.invoke(cli.app, ["share", "list"]).output

    assert "tok_open" not in out and "tok_wide" not in out  # the URL is in `share get`


# -- share get / update / rm / rotate: no UUID to type at a terminal -------------------------------------


@pytest.mark.parametrize("args", [["share", "get"], ["share", "rm"], ["share", "rotate"], ["share", "update", "--disable"]])
def test_without_an_id_a_terminal_user_picks_from_the_links(api, monkeypatch, args):
    seen = pick(monkeypatch, L1)
    monkeypatch.setattr(interactive, "is_interactive", lambda *a, **k: True)

    runner.invoke(cli.app, args, input="y\n")

    assert seen["values"] == [L1, L2, L3]
    assert any("Client dashboard" in label or L1[:8] in label for label in seen["labels"])


@pytest.mark.parametrize("args", [["share", "get"], ["share", "rm"], ["share", "rotate"], ["share", "update", "--disable"]])
def test_without_an_id_or_a_terminal_it_lists_the_links_and_names_the_argument(api, no_terminal, args):
    result = runner.invoke(cli.app, args)

    out = plain(result.output)
    assert result.exit_code == 1 and "LINK_ID" in out and L1 in out
    assert api.deleted_links == [] and api.rotated == []


@pytest.mark.parametrize("command", ["rm", "rotate"])
def test_yes_without_an_id_refuses_instead_of_acting_on_a_pick(api, monkeypatch, command):
    """--yes removes the question, so a slip in a list would have nothing standing in its way."""
    pick(monkeypatch, L1)
    monkeypatch.setattr(interactive, "is_interactive", lambda *a, **k: True)

    result = runner.invoke(cli.app, ["share", command, "--yes"])

    assert result.exit_code == 1 and "link id" in plain(result.output).lower()
    assert api.deleted_links == [] and api.rotated == []


def test_picking_a_link_to_remove_still_asks_for_confirmation(api, monkeypatch):
    pick(monkeypatch, L1)
    monkeypatch.setattr(interactive, "is_interactive", lambda *a, **k: True)

    runner.invoke(cli.app, ["share", "rm"], input="n\n")

    assert api.deleted_links == []


def test_backing_out_of_the_picker_does_nothing(api, monkeypatch):
    pick(monkeypatch, None)
    monkeypatch.setattr(interactive, "is_interactive", lambda *a, **k: True)

    result = runner.invoke(cli.app, ["share", "rm"])

    assert result.exit_code == 0 and api.deleted_links == []


def test_a_short_id_that_is_unambiguous_is_accepted(api):
    """What a person copies from a narrow terminal is often only the start of the id."""
    result = runner.invoke(cli.app, ["share", "get", L2[:8]])

    assert result.exit_code == 0 and L2 in result.output


def test_a_wrong_id_points_at_share_list(api):
    result = runner.invoke(cli.app, ["share", "get", "nope"])

    out = plain(result.output)
    assert result.exit_code == 1 and "No share link 'nope'" in out and "harumi share list" in out


# -- what a link looks like once you have it ----------------------------------------------------------------


# -- a full id is used as given -----------------------------------------------------------------------------


UNKNOWN = "99999999-aaaa-4bbb-8ccc-000000000009"


@pytest.mark.parametrize(
    "args",
    [["share", "get", UNKNOWN], ["share", "update", UNKNOWN, "--disable"], ["share", "rm", UNKNOWN, "--yes"], ["share", "rotate", UNKNOWN, "--yes"]],
)
def test_a_full_but_unknown_id_goes_to_the_server_and_comes_back_with_a_pointer(api, args):
    api.links = []  # nothing to match; the full id must still be tried as given

    result = runner.invoke(cli.app, args)

    assert result.exit_code == 1 and "harumi share list" in plain(result.output)
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)  # not a traceback


def test_a_full_id_costs_no_extra_request(api):
    runner.invoke(cli.app, ["share", "rm", L1, "--yes"])

    assert api.calls == [f"DELETE /api/projects/{P}/share-links/{L1}"]  # no listing first


# -- the warning is for the exposed case only: it must not cry wolf ----------------------------------------


def _careful(out: str) -> bool:
    return "Careful" in out or "anyone with the link can use it" in plain(out)


# -- the skill reference matches ----------------------------------------------------------------------------


# -- a script that removes a file that may already be gone -------------------------------------------------


def test_removing_a_missing_file_with_missing_ok_succeeds_quietly(api):
    """`files rm x --yes` used to exit 0 for any name (harumi-api answers deleted: 1 for everything).
    Cleanup scripts depend on that; --missing-ok keeps them working without hiding typos by default."""
    result = runner.invoke(cli.app, ["files", "rm", "nope.csv", "--yes", "--missing-ok"])

    out = plain(result.output)
    assert result.exit_code == 0 and "was not there" in out and "nothing to delete" in out
    assert api.deleted_files == []


def test_missing_ok_does_not_excuse_a_folder_name(api):
    result = runner.invoke(cli.app, ["files", "rm", "data", "--yes", "--missing-ok"])

    assert result.exit_code == 1 and "is a folder" in plain(result.output)


# -- the confirmation names what you are deleting ----------------------------------------------------------


def test_the_share_rm_question_shows_the_label_so_a_wrong_prefix_is_noticed(api, monkeypatch):
    monkeypatch.setattr(interactive, "is_interactive", lambda *a, **k: True)
    result = runner.invoke(cli.app, ["share", "rm", L1[:8]], input="n\n")

    out = plain(result.output)
    assert "Client dashboard" in out and L1 in out and "Aborted" in out
    assert api.deleted_links == []


# -- review: one listing for rm, and a label cannot drive the terminal ---------------------------------------


def test_a_label_with_terminal_control_characters_is_not_echoed_raw(api):
    api.links[0]["label"] = "Q3\x1b[2J\x07 board"

    result = runner.invoke(cli.app, ["share", "rm", L1], input="n\n")

    assert "\x1b" not in result.output and "\x07" not in result.output
    assert "Q3" in result.output and "board" in result.output


def test_a_file_name_with_terminal_control_characters_is_not_echoed_raw_by_files_ls(api):
    api.files["inputs/evil\x1b[2J\x07.csv"] = (1, ago(days=1))

    out = runner.invoke(cli.app, ["files", "ls"]).output

    assert "\x1b" not in out and "\x07" not in out and "inputs/evil" in out


# -- review round 3: names others chose, bidi tricks, and what the docs promise ----------------------------


@pytest.mark.parametrize(
    "raw, clean",
    [
        ("plain name", "plain name"),
        ("tab\there", "tab here"),  # a tab is harmless in a name, but keep the words apart
        ("line\nbreak", "line break"),
        ("esc\x1b[2Japed", "esc[2Japed"),  # the escape byte goes; the harmless text after it stays
        ("bell\x07ring", "bellring"),
        ("nul\x00byte", "nulbyte"),
        ("c1\x9bcontrol", "c1control"),
        ("\x7fdelete", "delete"),
        ("zero\u200bwidth", "zerowidth"),
        ("mark\u200e\u200fs", "marks"),
        ("flip\u202eevil", "flipevil"),  # right-to-left override: makes "evil" read backwards in front of "flip"
        ("iso\u2066late\u2069d", "isolated"),
        ("bom\ufeffhere", "bomhere"),
        ("naïve café 日本語", "naïve café 日本語"),  # ordinary non-ASCII text is left alone
        ("", ""),
    ],
)
def test_printable_removes_what_could_drive_or_mislead_a_terminal(raw, clean):
    assert cli._printable(raw) == clean


def test_share_rm_says_a_full_id_that_is_not_in_the_listing_is_refused_before_asking(api):
    """With --yes a full id is sent as given. Without it, the listing is read to name the link in the
    question, so an unknown full id is reported before the question rather than after it."""
    result = runner.invoke(cli.app, ["share", "rm", UNKNOWN], input="y\n")

    assert result.exit_code == 1 and "[y/N]" not in result.output and "harumi share list" in plain(result.output)
    assert api.deleted_links == []


def test_a_typed_name_with_control_characters_is_cleaned_in_every_message_that_repeats_it(api):
    """The user typed it, so the risk is low; but a name pasted from somewhere else may carry an
    escape sequence, and every message that echoes it goes through the same cleaning."""
    bad = "x\x1b[2J\u202e"
    api.files["f\x1b[2J\u202e/inner.csv"] = (1, ago(days=1))  # a folder whose own name carries them
    api.files[bad] = (5, ago(days=1))  # a file that exists, to reach the "Deleted" line

    for args in (
        ["files", "rm", "f\x1b[2J\u202e", "--yes"],  # the folder message echoes the folder name
        ["files", "rm", "nope\x1b[2J\u202e", "--yes", "--missing-ok"],  # the "was not there" line
        ["files", "rm", bad, "--yes"],  # the "Deleted" line
    ):
        out = runner.invoke(cli.app, args).output
        assert "\x1b" not in out and "\u202e" not in out, f"{args} echoed a control character:\n{out!r}"


# -- review round 4: the prompt and the other echoes, more invisible characters, a readable pattern --------


def test_the_delete_sends_the_name_as_given_even_though_it_is_shown_cleaned(api):
    odd = "inputs/x\u202e.csv"
    api.files[odd] = (5, ago(days=1))

    result = runner.invoke(cli.app, ["files", "rm", odd, "--yes"])

    assert result.exit_code == 0 and api.deleted_files == [odd]  # the real name reached the API
    assert "\u202e" not in result.output


def test_the_token_never_appears_in_a_table_cell(api):
    """The tokens are the secret in the public URLs; the list shows only that they exist."""
    out = runner.invoke(cli.app, ["share", "list"]).output

    for row in api.links:
        assert row["token"] not in out
