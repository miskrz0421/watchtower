"""Tests for the watchtower CLI."""

from __future__ import annotations

import importlib.abc
import logging
import socket
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from textwrap import dedent
from types import ModuleType

import pytest

from conftest import SAMPLE_LISTINGS, FakeListings
from watchtower import Change, ChangeEvent, ChangeKind, Item
from watchtower.cli import main
from watchtower.core import ReloadConfig, Scheduler
from watchtower.storage import HistoryStore


def _write_config(folder: Path, text: str) -> Path:
    """Write a config file into the folder and return its path."""
    config = folder / "config.yaml"
    config.write_text(text, encoding="utf-8")
    return config


def _file_config(folder: Path, watched: Path, database: str | None = "watchtower.db") -> Path:
    """Write a config with one text watcher on a local file."""
    database_line = f"database: {database}\n" if database is not None else ""
    return _write_config(
        folder,
        database_line
        + dedent(f"""
            watchers:
              - name: Notes
                source: {{ type: file, path: "{watched.as_posix()}" }}
                diff: {{ type: text }}
                notify: [{{ type: console }}]
            """),
    )


def _flats_config(folder: Path, base_url: str) -> Path:
    """Write a config watching the listings website for new flats under 3000 without agencies."""
    return _write_config(
        folder,
        dedent(f"""
            database: watchtower.db
            watchers:
              - name: Cheap flats
                source:
                  type: webpage
                  url: "{base_url}/listings"
                  selector: ".offer"
                  title_selector: ".title"
                  price_selector: ".price"
                  key_attribute: "data-id"
                interval: 30s
                diff: {{ type: items }}
                filters:
                  - new_items
                  - price_below: 3000
                  - not: {{ text_contains: agency }}
                notify: [{{ type: console }}]
            """),
    )


def test_no_command_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    """Test that watchtower without a command prints the help text."""
    assert main([]) == 0
    assert "usage: watchtower" in capsys.readouterr().out


def test_plugins_lists_every_kind(capsys: pytest.CaptureFixture[str]) -> None:
    """Test that the plugins command prints the registered names by kind."""
    assert main(["plugins"]) == 0
    out = capsys.readouterr().out
    assert "source: fake, file, json_api, rss, webpage" in out
    assert "differ: items, text" in out
    assert "notifier: console" in out


@pytest.mark.usefixtures("forget_plugins")
def test_plugins_lists_the_plugins_of_a_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test that the plugins command given a config loads the plugin files it lists."""
    plugin = tmp_path / "shout.py"
    plugin.write_text(
        dedent('''\
            from watchtower import ChangeEvent, Notifier, register_notifier


            @register_notifier("shout")
            class ShoutNotifier(Notifier):
                """Print nothing."""

                def send(self, event: ChangeEvent) -> None:
                    """Print nothing."""
        '''),
        encoding="utf-8",
    )
    config = _write_config(tmp_path, "plugins: [shout.py]\nwatchers: []\n")

    assert main(["plugins", str(config)]) == 0
    assert "shout" in capsys.readouterr().out


def test_check_reports_missing_optional_dependency(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], no_desktop_notifier: None
) -> None:
    """A config needing an absent extra fails with a clear error, not a traceback."""
    watched = tmp_path / "notes.txt"
    watched.write_text("contents\n", encoding="utf-8")
    config = _write_config(
        tmp_path,
        dedent(f"""
            watchers:
              - name: Notes
                source: {{ type: file, path: "{watched.as_posix()}" }}
                diff: {{ type: text }}
                notify: [{{ type: desktop }}]
        """),
    )

    assert main(["check", str(config)]) == 1
    err = capsys.readouterr().err
    assert "Error: Watcher 'Notes' key 'notify'" in err
    assert "requires the desktop-notifier package" in err


def test_check_reports_file_change_between_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test that check saves a baseline, then shows what changed since the last run."""
    watched = tmp_path / "notes.txt"
    watched.write_text("initial contents\n", encoding="utf-8")
    config = _file_config(tmp_path, watched)

    assert main(["check", str(config)]) == 0
    assert "Notes: baseline saved" in capsys.readouterr().out

    assert main(["check", str(config)]) == 0
    assert "Notes: no changes" in capsys.readouterr().out

    watched.write_text("edited contents\n", encoding="utf-8")
    assert main(["check", str(config)]) == 0
    out = capsys.readouterr().out
    assert "-initial contents" in out
    assert "+edited contents" in out
    assert "Notes: 1 change(s) detected" in out


def test_check_without_database_starts_from_scratch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test that without a database every check is a baseline."""
    watched = tmp_path / "notes.txt"
    watched.write_text("contents\n", encoding="utf-8")
    config = _file_config(tmp_path, watched, database=None)

    assert main(["check", str(config)]) == 0
    assert main(["check", str(config)]) == 0
    assert capsys.readouterr().out.count("Notes: baseline saved") == 2


def test_check_records_history(tmp_path: Path) -> None:
    """Test that every check is saved to the history in the config's database."""
    watched = tmp_path / "notes.txt"
    watched.write_text("contents\n", encoding="utf-8")
    config = _file_config(tmp_path, watched)

    main(["check", str(config)])
    main(["check", str(config)])

    checks = list(HistoryStore(tmp_path / "watchtower.db").checks())
    assert [(check.watcher_name, check.ok) for check in checks] == [("Notes", True)] * 2


def test_check_goes_on_after_a_failing_watcher(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test that one broken watcher is reported and the next one still runs."""
    watched = tmp_path / "notes.txt"
    watched.write_text("contents\n", encoding="utf-8")
    config = _write_config(
        tmp_path,
        dedent(f"""
            watchers:
              - name: Missing
                source: {{ type: file, path: "{(tmp_path / "missing.txt").as_posix()}" }}
                diff: {{ type: text }}
              - name: Notes
                source: {{ type: file, path: "{watched.as_posix()}" }}
                diff: {{ type: text }}
            """),
    )

    assert main(["check", str(config)]) == 1
    captured = capsys.readouterr()
    assert "Error: Missing:" in captured.err
    assert "Notes: baseline saved" in captured.out


def test_missing_config_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Test that a config file that does not exist gives an error, not a traceback."""
    assert main(["check", str(tmp_path / "missing.yaml")]) == 1
    assert capsys.readouterr().err.startswith("Error:")


def test_unusable_database_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Test that a database in a folder that does not exist gives an error message."""
    watched = tmp_path / "notes.txt"
    watched.write_text("contents\n", encoding="utf-8")
    config = _file_config(tmp_path, watched, database="missing/watchtower.db")

    assert main(["check", str(config)]) == 1
    assert capsys.readouterr().err.startswith("Error:")


def test_run_checks_until_ctrl_c(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that run starts the scheduler with logging and stops cleanly on Ctrl+C."""

    def run_once_then_ctrl_c(scheduler: Scheduler) -> None:
        """Run the due checks, then act as if the user pressed Ctrl+C."""
        scheduler.run_pending()
        raise KeyboardInterrupt

    monkeypatch.setattr(Scheduler, "run_forever", run_once_then_ctrl_c)
    watched = tmp_path / "notes.txt"
    watched.write_text("contents\n", encoding="utf-8")

    with caplog.at_level(logging.INFO):
        assert main(["run", str(_file_config(tmp_path, watched))]) == 0

    out = capsys.readouterr().out
    assert "Running 1 watcher(s)" in out
    assert "Stopped." in out
    assert "Checked 'Notes'" in caplog.text
    assert len(list(HistoryStore(tmp_path / "watchtower.db").checks())) == 1


def test_gui_reload_uses_the_edited_config(
    tmp_path: Path, started_apps: list[tuple[Scheduler, HistoryStore | None]]
) -> None:
    """Test that ReloadConfig reads the file again and every check is still recorded once."""
    watched = tmp_path / "notes.txt"
    watched.write_text("contents\n", encoding="utf-8")
    config = _file_config(tmp_path, watched)
    main(["gui", str(config)])
    [(scheduler, _)] = started_apps
    scheduler.run_pending()

    edited = config.read_text(encoding="utf-8").replace("name: Notes", "name: Diary")
    config.write_text(edited, encoding="utf-8")
    scheduler.submit(ReloadConfig())
    scheduler.run_pending()

    checks = HistoryStore(tmp_path / "watchtower.db").checks()
    assert [check.watcher_name for check in checks] == ["Notes", "Diary"]


@pytest.mark.parametrize(
    ("edited", "message"),
    [
        ("database: other.db\nwatchers: []\n", "The database cannot be changed"),
        ("watchers: [", "Invalid YAML"),
    ],
)
def test_gui_reload_rejects_a_bad_config(
    tmp_path: Path,
    started_apps: list[tuple[Scheduler, HistoryStore | None]],
    caplog: pytest.LogCaptureFixture,
    edited: str,
    message: str,
) -> None:
    """Test that an invalid file or another database is logged and the old watcher stays."""
    watched = tmp_path / "notes.txt"
    watched.write_text("contents\n", encoding="utf-8")
    config = _file_config(tmp_path, watched)
    main(["gui", str(config)])
    [(scheduler, _)] = started_apps

    config.write_text(edited, encoding="utf-8")
    scheduler.submit(ReloadConfig())
    scheduler.run_pending()

    assert message in caplog.text
    assert [status.name for status in scheduler.statuses()] == ["Notes"]


def test_gui_starts_the_app_with_the_watchers_of_the_config(
    tmp_path: Path, started_apps: list[tuple[Scheduler, HistoryStore | None]]
) -> None:
    """Test that gui gives run_gui the scheduled watchers and the history, and returns its code."""
    watched = tmp_path / "notes.txt"
    watched.write_text("contents\n", encoding="utf-8")

    assert main(["gui", str(_file_config(tmp_path, watched))]) == 3
    [(scheduler, history)] = started_apps
    assert [status.name for status in scheduler.statuses()] == ["Notes"]
    assert history is not None


def test_gui_without_gui_extra_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test that gui prints an install hint instead of a traceback without the gui extra."""
    watched = tmp_path / "notes.txt"
    watched.write_text("contents\n", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "watchtower.gui", None)

    assert main(["gui", str(_file_config(tmp_path, watched))]) == 1
    err = capsys.readouterr().err
    assert err.startswith("Error:")
    assert "uv sync --extra gui" in err


class _MissingSystemLibrary(importlib.abc.MetaPathFinder):
    """Fail the import of the gui package the way PySide6 does without libGL."""

    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: ModuleType | None = None
    ) -> None:
        """Raise the ImportError of a missing shared library for the gui package."""
        if fullname == "watchtower.gui":
            raise ImportError("libGL.so.1: cannot open shared object file")


def test_gui_without_a_system_library_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test that gui names the missing library and the command that installs it."""
    watched = tmp_path / "notes.txt"
    watched.write_text("contents\n", encoding="utf-8")
    monkeypatch.delitem(sys.modules, "watchtower.gui")
    monkeypatch.setattr(sys, "meta_path", [_MissingSystemLibrary(), *sys.meta_path])

    assert main(["gui", str(_file_config(tmp_path, watched))]) == 1
    err = capsys.readouterr().err
    assert "libGL.so.1" in err
    assert "just system-deps" in err


def test_gui_without_a_display_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test that gui on Linux without X11 or Wayland points to the run command."""
    watched = tmp_path / "notes.txt"
    watched.write_text("contents\n", encoding="utf-8")
    monkeypatch.setattr(sys, "platform", "linux")
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM"):
        monkeypatch.delenv(name, raising=False)

    assert main(["gui", str(_file_config(tmp_path, watched))]) == 1
    assert "`watchtower run`" in capsys.readouterr().err


@pytest.mark.network
def test_check_reports_only_cheap_new_flats(
    tmp_path: Path, fake_listings: FakeListings, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test that only a new flat under 3000 without an agency is reported."""
    config = _flats_config(tmp_path, fake_listings.base_url)
    assert main(["check", str(config)]) == 0
    assert "Cheap flats: baseline saved" in capsys.readouterr().out

    new_flats = [
        {"id": "3", "title": "Flat Krowodrza", "price": 2800, "description": ""},
        {"id": "4", "title": "Flat Podgorze", "price": 4200, "description": ""},
        {"id": "5", "title": "Agency flat", "price": 2000, "description": ""},
    ]
    fake_listings.write([*SAMPLE_LISTINGS, *new_flats])
    assert main(["check", str(config)]) == 0
    out = capsys.readouterr().out
    assert "Flat Krowodrza" in out
    assert "Flat Podgorze" not in out
    assert "Agency flat" not in out

    changes = list(HistoryStore(tmp_path / "watchtower.db").changes())
    assert [change.title for change in changes] == ["Flat Krowodrza"]


def test_check_server_down(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Test that an unreachable website gives an error naming the watcher."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        free_port = sock.getsockname()[1]
    config = _flats_config(tmp_path, f"http://127.0.0.1:{free_port}")

    assert main(["check", str(config)]) == 1
    assert "Error: Cheap flats:" in capsys.readouterr().err


def test_report_saves_charts_and_prints_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test that report writes PNG charts for the config's database and prints their paths."""
    watched = tmp_path / "notes.txt"
    watched.write_text("contents\n", encoding="utf-8")
    config = _file_config(tmp_path, watched)
    history = HistoryStore(tmp_path / "watchtower.db")
    history.record_changes(
        ChangeEvent(
            watcher_name="Flats",
            timestamp=datetime(2026, 11, 15, 12, 0, tzinfo=UTC),
            changes=(Change(kind=ChangeKind.NEW, item=Item(key="1", title="Flat", price=2800.0)),),
            summary="1 change",
        )
    )
    out_dir = tmp_path / "charts"

    assert main(["report", str(config), "--out", str(out_dir)]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert [Path(line).name for line in lines] == [
        "changes.png",
        "failure_rate.png",
        "prices_Flats.png",
    ]
    for line in lines:
        assert Path(line).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_report_without_database_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test that report fails with an Error line when the config has no database."""
    watched = tmp_path / "notes.txt"
    watched.write_text("contents\n", encoding="utf-8")
    config = _file_config(tmp_path, watched, database=None)

    assert main(["report", str(config)]) == 1
    assert capsys.readouterr().err.startswith("Error:")


def test_report_without_reports_extra_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test that report prints an install hint instead of a traceback without the reports extra."""
    watched = tmp_path / "notes.txt"
    watched.write_text("contents\n", encoding="utf-8")
    config = _file_config(tmp_path, watched)
    monkeypatch.setitem(sys.modules, "watchtower.reports", None)

    assert main(["report", str(config)]) == 1
    err = capsys.readouterr().err
    assert err.startswith("Error:")
    assert "uv sync --extra reports" in err


def test_report_unusable_database_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test that report fails with an Error line when the database path cannot be opened."""
    watched = tmp_path / "notes.txt"
    watched.write_text("contents\n", encoding="utf-8")
    config = _file_config(tmp_path, watched, database="missing/watchtower.db")

    assert main(["report", str(config)]) == 1
    assert capsys.readouterr().err.startswith("Error:")
