"""scripts/release_bump.py: the version bump that used to be a hand edit before each release.

It reads the newest changelog heading: if it has no date and its version is ahead of `__version__`, that is the release
being prepared. The script sets the version, dates the heading and regenerates cli-surface.json. A workflow runs it when
"Promote dev to main" is opened, so merging that PR is the only step left.
"""

from __future__ import annotations

import json
import pathlib
import re

import pytest

from scripts import release_bump as rb

ROOT = pathlib.Path(__file__).resolve().parent.parent

NOTES = """# Changelog

## 1.1.0

### New

- Something new.

## 1.0.0 - 2026-10-27

Intro.

### Fixed

- Something fixed.

## 0.11.1 - 2026-10-23

- A fix.
"""


def tree(tmp_path, *, version="1.0.0", notes=NOTES):
    (tmp_path / "src" / "harumi").mkdir(parents=True)
    (tmp_path / "src" / "harumi" / "__init__.py").write_text(
        f'"""doc"""\n\n__version__ = "{version}"\n\n__all__ = [\n    "__version__",\n]\n'
    )
    (tmp_path / "src" / "harumi" / "changelog.md").write_text(notes)
    (tmp_path / "cli-surface.json").write_text(json.dumps({"cli_version": version, "commands": []}))
    return tmp_path


def version_in(root):
    return re.search(r'^__version__ = "([^"]+)"$', (root / "src/harumi/__init__.py").read_text(), re.M).group(1)


# -- the decision ---------------------------------------------------------------------------------------------------


def test_an_undated_newer_heading_is_the_release_being_prepared():
    plan = rb.plan(NOTES, "1.0.0", today="2026-11-02")

    assert (plan.action, plan.version, plan.date) == ("bump", "1.1.0", "2026-11-02")


def test_running_twice_changes_nothing_the_second_time(tmp_path):
    root = tree(tmp_path)

    first = rb.run(root, today="2026-11-02", surface=False)
    after_first = (root / "src/harumi/changelog.md").read_text(), (root / "src/harumi/__init__.py").read_text()
    second = rb.run(root, today="2026-12-25", surface=False)  # a different day must not re-date it

    assert first.action == "bump" and second.action == "noop"
    assert after_first == ((root / "src/harumi/changelog.md").read_text(), (root / "src/harumi/__init__.py").read_text())


@pytest.mark.parametrize(
    "notes, current, said",
    [
        ("# Changelog\n\nNo headings at all.\n", "1.0.0", "no release notes"),
        (NOTES.replace("## 1.1.0\n", "## 0.9.0\n"), "1.0.0", "behind"),
        (NOTES.replace("## 1.1.0\n", "## 1.1.0rc1\n"), "1.0.0", "no release notes"),  # not a heading the changelog parser reads
    ],
    ids=["no headings", "older than the version", "a prerelease"],
)
def test_it_refuses_anything_it_cannot_make_sense_of(notes, current, said):
    with pytest.raises(rb.ReleaseError) as exc:
        rb.plan(notes, current, today="2026-11-02")
    assert said in str(exc.value).lower()


# -- the review bot's findings on the heading checks ------------------------------------------------------------------

PRERELEASE_ABOVE = "# Changelog\n\n## 1.1.0rc1\n\nrc notes\n\n## 1.1.0\n\nnotes\n\n## 1.0.0 - 2026-10-27\n\nx\n"
PRERELEASE_BELOW = "# Changelog\n\n## 1.1.0\n\nnotes\n\n## 1.1.0rc1\n\nold rc\n\n## 1.0.0 - 2026-10-27\n\nx\n"


def test_a_prerelease_heading_above_the_real_one_is_refused_even_when_their_text_overlaps():
    """`## 1.1.0rc1` starts with `## 1.1.0`, so looking the real heading up by its text found the rc line itself and
    the guard compared a position with itself: the bot would have released 1.1.0 and left the rc's notes behind."""
    with pytest.raises(rb.ReleaseError) as exc:
        rb.plan(PRERELEASE_ABOVE, "1.0.0", today="2026-11-02")

    assert "1.1.0rc1" in str(exc.value)


CRLF = "# Changelog\r\n\r\n## 1.1.0\r\n\r\n### New\r\n\r\n- Something.\r\n\r\n## 1.0.0 - 2026-10-27\r\n\r\nIntro.\r\n"


def test_a_failure_writing_the_notes_puts_the_version_back(tmp_path, monkeypatch):
    """`everything or nothing`: the notes are written after the version, so a failure there must undo the version."""
    root = tree(tmp_path)
    before = (root / "src/harumi/__init__.py").read_text()
    real_write = rb._write

    def flaky(path, text):
        if path.name == "changelog.md":
            raise OSError(28, "No space left on device")
        return real_write(path, text)

    monkeypatch.setattr(rb, "_write", flaky)

    with pytest.raises(OSError):
        rb.run(root, today="2026-11-02", surface=False)

    monkeypatch.setattr(rb, "_write", real_write)
    assert (root / "src/harumi/__init__.py").read_text() == before
    assert (root / "src/harumi/changelog.md").read_text() == NOTES, "the notes were never touched"


# -- what it writes -------------------------------------------------------------------------------------------------


def test_a_bump_sets_the_version_dates_the_heading_and_touches_nothing_else(tmp_path):
    root = tree(tmp_path)
    before_init = (root / "src/harumi/__init__.py").read_text()

    rb.run(root, today="2026-11-02", surface=False)

    assert version_in(root) == "1.1.0"
    notes = (root / "src/harumi/changelog.md").read_text()
    assert notes == NOTES.replace("## 1.1.0\n", "## 1.1.0 - 2026-11-02\n")
    assert (root / "src/harumi/__init__.py").read_text() == before_init.replace('"1.0.0"', '"1.1.0"', 1)
    assert '"__version__",' in (root / "src/harumi/__init__.py").read_text(), "the entry in __all__ is not the assignment"


# -- the command line, which the workflow uses ----------------------------------------------------------------------


def test_main_exits_one_with_the_reason_when_there_are_no_notes(tmp_path, capsys):
    root = tree(tmp_path, notes="# Changelog\n")

    assert rb.main(["--root", str(root), "--date", "2026-11-02", "--no-surface"]) == 1
    assert "no release notes" in capsys.readouterr().err.lower()


# -- against the real repository ------------------------------------------------------------------------------------

