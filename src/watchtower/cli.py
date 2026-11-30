"""Command-line interface for Watchtower."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Sequence
from functools import partial
from pathlib import Path

from watchtower import (
    ChangeEvent,
    ConfigError,
    EventBus,
    MissingDependencyError,
    WatchtowerError,
    list_plugins,
)
from watchtower.config import Config, load_config
from watchtower.core import LoggingObserver, Scheduler, Watcher
from watchtower.storage import HistoryRecorder, HistoryStore, SnapshotStore

_LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"


def _configure_logging() -> None:
    """Show Watchtower's own log at INFO, and other libraries' only from WARNING."""
    logging.basicConfig(level=logging.WARNING, format=_LOG_FORMAT)
    logging.getLogger("watchtower").setLevel(logging.INFO)


def _open_database(database: Path | None, event_bus: EventBus) -> SnapshotStore | None:
    """Open the config's database for snapshots and start recording history in it.

    Args:
        database: SQLite file named in the config, or None if it names none.
        event_bus: Bus whose checks and changes are recorded.

    Returns:
        The snapshot store, or None when the config has no database.

    Raises:
        StorageError: If the database cannot be opened.
    """
    if database is None:
        return None
    HistoryRecorder(HistoryStore(database)).attach(event_bus)
    return SnapshotStore(database)


def _build_watchers(
    config: Config, store: SnapshotStore | None, event_bus: EventBus
) -> list[Watcher]:
    """Build every watcher of a config, sharing one event bus and one snapshot store.

    Args:
        config: Loaded config file.
        store: Store for the snapshots; None keeps them in memory.
        event_bus: Bus all watchers publish on.

    Returns:
        The watchers, in file order.

    Raises:
        ConfigError: If a watcher is incomplete.
    """
    return [builder.store(store).event_bus(event_bus).build() for builder in config.watchers]


def _reload_watchers(
    path: Path, database: Path | None, store: SnapshotStore | None, event_bus: EventBus
) -> list[Watcher]:
    """Read a config file again and build its watchers on the database that is already open.

    Args:
        path: YAML config file.
        database: Database the app was started with, or None.
        store: Snapshot store of that database, or None.
        event_bus: Bus all watchers publish on.

    Returns:
        The new watchers, in file order.

    Raises:
        ConfigError: If the file is invalid or names another database.
    """
    config = load_config(path)
    if config.database != database:
        msg = "The database cannot be changed while the app runs; restart it"
        raise ConfigError(msg)
    return _build_watchers(config, store, event_bus)


def _describe_check(watcher_name: str, is_first_run: bool, event: ChangeEvent | None) -> str:
    """Say in one line what a check found.

    Args:
        watcher_name: Name of the checked watcher.
        is_first_run: Whether there was no snapshot to compare with.
        event: Changes the check reported, or None.

    Returns:
        The line to print.
    """
    if is_first_run:
        return f"{watcher_name}: baseline saved"
    if event is None:
        return f"{watcher_name}: no changes"
    return f"{watcher_name}: {event.summary}"


def _check_watcher(watcher: Watcher) -> bool:
    """Check one watcher and print what it found, or why it failed.

    The changes themselves are printed by the watcher's notifiers; the line
    printed here makes a quiet check visibly different from a broken one.

    Args:
        watcher: Watcher to check.

    Returns:
        True if the check succeeded.
    """
    try:
        is_first_run = watcher.store is None or watcher.store.load(watcher.name) is None
        event = watcher.check_once()
    except WatchtowerError as err:
        print(f"Error: {watcher.name}: {err}", file=sys.stderr)
        return False
    print(_describe_check(watcher.name, is_first_run, event))
    return True


def _check_command(args: argparse.Namespace) -> int:
    """Check every watcher of a config file once.

    A failing watcher is reported and the others are still checked.

    Args:
        args: Parsed arguments with the `config` path.

    Returns:
        0 if every check succeeded, 1 otherwise.

    Raises:
        WatchtowerError: If the config or the database cannot be used.
    """
    config = load_config(args.config)
    event_bus = EventBus()
    store = _open_database(config.database, event_bus)
    watchers = _build_watchers(config, store, event_bus)
    results = [_check_watcher(watcher) for watcher in watchers]
    return 0 if all(results) else 1


def _run_command(args: argparse.Namespace) -> int:
    """Run the watchers of a config file at their intervals until Ctrl+C.

    Args:
        args: Parsed arguments with the `config` path.

    Returns:
        0 when stopped with Ctrl+C.

    Raises:
        WatchtowerError: If the config or the database cannot be used.
    """
    config = load_config(args.config)
    event_bus = EventBus()
    LoggingObserver().attach(event_bus)
    store = _open_database(config.database, event_bus)
    watchers = _build_watchers(config, store, event_bus)
    scheduler = Scheduler()
    for watcher in watchers:
        scheduler.add(watcher)

    _configure_logging()
    print(f"Running {len(watchers)} watcher(s). Press Ctrl+C to stop.")
    try:
        scheduler.run_forever()
    except KeyboardInterrupt:
        print("Stopped.")
    return 0


def _require_display() -> None:
    """Fail with a clear message where Qt would abort for lack of a display.

    Raises:
        WatchtowerError: If on Linux neither X11 nor Wayland is available and
            no Qt platform is chosen with QT_QPA_PLATFORM.
    """
    display_variables = ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM")
    if sys.platform == "linux" and not any(os.environ.get(name) for name in display_variables):
        msg = (
            "The gui command needs a display, but DISPLAY and WAYLAND_DISPLAY are not set; "
            "`watchtower run` runs the same watchers without a window"
        )
        raise WatchtowerError(msg)


def _gui_command(args: argparse.Namespace) -> int:
    """Run the watchers of a config file in the tray app until Quit.

    Args:
        args: Parsed arguments with the `config` path.

    Returns:
        The exit code of the app.

    Raises:
        WatchtowerError: If the gui extra or a system library it needs is
            missing, there is no display, or the config or the database
            cannot be used.
    """
    # Imported here, so the other commands work without the gui extra (ADR-003).
    try:
        from watchtower.gui import run_gui
    except ModuleNotFoundError as err:
        msg = "The gui command requires PySide6; install it with `uv sync --extra gui`"
        raise MissingDependencyError(msg) from err
    except ImportError as err:
        msg = f"PySide6 cannot load a system library ({err}); install them with `just system-deps`"
        raise MissingDependencyError(msg) from err
    _require_display()

    config = load_config(args.config)
    event_bus = EventBus()
    LoggingObserver().attach(event_bus)
    store = _open_database(config.database, event_bus)
    load_watchers = partial(_reload_watchers, args.config, config.database, store, event_bus)
    scheduler = Scheduler(load_watchers=load_watchers, event_bus=event_bus)
    for watcher in _build_watchers(config, store, event_bus):
        scheduler.add(watcher)
    history = HistoryStore(config.database) if config.database is not None else None

    _configure_logging()
    return run_gui(scheduler, event_bus, history)


def _report_command(args: argparse.Namespace) -> int:
    """Save charts of the history of a config's database as PNG files.

    Args:
        args: Parsed arguments with the `config` path and the `out` folder.

    Returns:
        0 when the charts are saved.

    Raises:
        WatchtowerError: If the reports extra is missing, the config has no
            database, or the history cannot be read.
    """
    # Imported here, so the other commands work without the reports extra (ADR-003).
    try:
        from watchtower.reports import save_charts
    except ImportError as err:
        msg = (
            "The report command requires pandas and matplotlib; "
            "install them with `uv sync --extra reports`"
        )
        raise MissingDependencyError(msg) from err

    config = load_config(args.config)
    if config.database is None:
        msg = f"Config file {args.config} has no 'database' key; reports need a database"
        raise ConfigError(msg)

    paths = save_charts(HistoryStore(config.database), args.out)
    for path in paths:
        print(path)
    return 0


def _plugins_command(args: argparse.Namespace) -> int:
    """Print the names of the registered plugins, by kind.

    Given a config file, the plugins it lists under `plugins` are loaded first.

    Args:
        args: Parsed arguments with the optional `config` path.

    Returns:
        0.

    Raises:
        ConfigError: If the config file is invalid.
    """
    if args.config is not None:
        load_config(args.config)
    for kind, names in list_plugins().items():
        print(f"{kind}: {', '.join(names)}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    """Create the command-line parser with its subcommands.

    Each subcommand stores the function that runs it as `handler`.

    Returns:
        The parser for the `watchtower` command.
    """
    parser = argparse.ArgumentParser(
        prog="watchtower",
        description="A plugin-based monitoring framework: watch anything, detect changes, react.",
    )
    subparsers = parser.add_subparsers(dest="command", help="Available subcommands")

    check_parser = subparsers.add_parser("check", help="Check every watcher of a config once")
    check_parser.add_argument("config", type=Path, help="YAML config file")
    check_parser.set_defaults(handler=_check_command)

    run_parser = subparsers.add_parser("run", help="Run the watchers of a config until Ctrl+C")
    run_parser.add_argument("config", type=Path, help="YAML config file")
    run_parser.set_defaults(handler=_run_command)

    gui_parser = subparsers.add_parser("gui", help="Run the watchers of a config in the tray app")
    gui_parser.add_argument("config", type=Path, help="YAML config file")
    gui_parser.set_defaults(handler=_gui_command)

    report_parser = subparsers.add_parser("report", help="Save charts of a config's history")
    report_parser.add_argument("config", type=Path, help="YAML config file with a database")
    report_parser.add_argument(
        "--out", type=Path, default=Path("reports_out"), help="folder for the PNG files"
    )
    report_parser.set_defaults(handler=_report_command)

    plugins_parser = subparsers.add_parser("plugins", help="List the registered plugins")
    plugins_parser.add_argument(
        "config", type=Path, nargs="?", help="YAML config file whose plugins to load as well"
    )
    plugins_parser.set_defaults(handler=_plugins_command)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the `watchtower` command.

    Args:
        argv: Command-line arguments; None means `sys.argv[1:]`.

    Returns:
        Exit code: 0 on success, 1 on a Watchtower error, 2 on wrong usage.
    """
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_help()
        return 0
    try:
        exit_code: int = args.handler(args)
    except WatchtowerError as err:
        print(f"Error: {err}", file=sys.stderr)
        exit_code = 1
    return exit_code
