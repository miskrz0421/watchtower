"""Loading watchers from a YAML config file."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import yaml

from watchtower._errors import ConfigError, MissingDependencyError
from watchtower._registry import (
    create_differ,
    create_notifier,
    create_source,
    list_plugins,
)
from watchtower.config._filters import build_filter
from watchtower.config._intervals import parse_interval
from watchtower.config._plugins import load_plugins
from watchtower.core._builder import WatcherBuilder
from watchtower.notifiers import Notifier, QuietHours, RateLimited

_ALLOWED_TOP_LEVEL_KEYS = {"database", "plugins", "watchers"}
_ALLOWED_WATCHER_KEYS = {"name", "source", "diff", "interval", "filters", "notify"}
_NOTIFIER_DECORATOR_KEYS = frozenset({"rate_limit", "quiet_hours", "send_alerts"})
_ENV_VAR_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

type _YamlMapping = dict[str, object]


@dataclass(frozen=True)
class Config:
    """Contents of a config file, ready to be turned into watchers.

    Attributes:
        database: SQLite file for snapshots and history, or None if the file
            has no `database` key. A relative path starts at the config file's
            folder.
        watchers: One builder per entry under `watchers`, in file order. The
            caller adds the store and the event bus, then calls `build`.
    """

    database: Path | None
    watchers: tuple[WatcherBuilder, ...]


def _read_yaml(path: Path) -> _YamlMapping:
    """Read and parse a YAML configuration file.

    Args:
        path: Path to the YAML file.

    Returns:
        The parsed YAML mapping.

    Raises:
        ConfigError: If the file does not exist, cannot be read, or is not a mapping.
    """
    if not path.is_file():
        msg = f"Config file not found: {path}"
        raise ConfigError(msg)
    try:
        with path.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as err:
        msg = f"Invalid YAML in {path}: {err}"
        raise ConfigError(msg) from err
    except OSError as err:
        msg = f"Cannot read config file {path}: {err}"
        raise ConfigError(msg) from err
    if not isinstance(data, dict):
        msg = f"Config file {path} must contain a mapping"
        raise ConfigError(msg)
    return data


def _replace_env_var(match: re.Match[str]) -> str:
    """Replace one `${NAME}` placeholder with the value of that environment variable.

    Args:
        match: Regex match whose first group is the variable name.

    Returns:
        The environment variable's value.

    Raises:
        ConfigError: If the environment variable is not set.
    """
    name = match.group(1)
    try:
        return os.environ[name]
    except KeyError as err:
        msg = f"Environment variable {name!r} is not set but is used in the config file"
        raise ConfigError(msg) from err


def _substitute_env_vars[T](value: T) -> T:
    """Replace `${NAME}` placeholders with environment variables, in nested values too.

    Args:
        value: A value parsed from the config file.

    Returns:
        The value with every placeholder replaced. Other value types are unchanged.

    Raises:
        ConfigError: If a referenced environment variable is not set.
    """
    if isinstance(value, dict):
        return cast(T, {key: _substitute_env_vars(item) for key, item in value.items()})
    if isinstance(value, list):
        return cast(T, [_substitute_env_vars(item) for item in value])
    if isinstance(value, str):
        return cast(T, _ENV_VAR_PATTERN.sub(_replace_env_var, value))
    return value


def _resolve_database(raw_database: object, config_dir: Path) -> Path | None:
    """Resolve database path from configuration data.

    Args:
        raw_database: Raw database configuration value from the config file.
        config_dir: Directory containing the config file.

    Returns:
        The resolved absolute or config-relative Path, or None if omitted.

    Raises:
        ConfigError: If the database path is not valid text or is empty.
    """
    if raw_database is None:
        return None
    if not isinstance(raw_database, str) or not raw_database:
        msg = f"Config file key 'database' must be a non-empty string, got {raw_database!r}"
        raise ConfigError(msg)
    path = Path(raw_database)
    return path if path.is_absolute() else config_dir / path


def _build_component[T](
    key_name: str,
    plugin_kind: str,
    factory: Callable[..., T],
    watcher_name: str,
    config: object,
) -> T:
    """Instantiate a plugin component (source, differ, notifier) from config mapping.

    Args:
        key_name: Configuration key name (e.g. 'source', 'diff', 'notify').
        plugin_kind: Registry plugin category (e.g. 'source', 'differ', 'notifier').
        factory: Registry factory function to instantiate the plugin.
        watcher_name: Name of the watcher for error messages.
        config: Component configuration mapping.

    Returns:
        The instantiated plugin object.

    Raises:
        ConfigError: If configuration is invalid or names an unknown plugin.
    """
    if not isinstance(config, dict):
        msg = f"Watcher {watcher_name!r} key {key_name!r}: must be a mapping"
        raise ConfigError(msg)
    if "type" not in config:
        msg = f"Watcher {watcher_name!r} key {key_name!r}: missing required key 'type'"
        raise ConfigError(msg)
    plugin_type = config["type"]
    if not isinstance(plugin_type, str):
        msg = f"Watcher {watcher_name!r} key {key_name!r}: 'type' must be a string"
        raise ConfigError(msg)

    registered = list_plugins(plugin_kind).get(plugin_kind, [])
    if plugin_type not in registered:
        msg = (
            f"Watcher {watcher_name!r} key {key_name!r}: "
            f"unknown {plugin_kind} plugin {plugin_type!r}"
        )
        raise ConfigError(msg)

    params = {k: v for k, v in config.items() if k != "type"}
    try:
        return factory(plugin_type, **params)
    except (TypeError, ValueError, MissingDependencyError) as err:
        msg = f"Watcher {watcher_name!r} key {key_name!r}: {err}"
        raise ConfigError(msg) from err


def _wrap_notifier(watcher_name: str, notifier: Notifier, options: _YamlMapping) -> Notifier:
    """Wrap a notifier in the decorators its notify entry asks for (ADR-026).

    With both, the result is `QuietHours(RateLimited(notifier))`, so an event
    dropped in the quiet hours does not use up the limit.

    Args:
        watcher_name: Name of the watcher for error messages.
        notifier: Notifier built from the entry's plugin keys.
        options: Decorator keys taken out of the notify entry.

    Returns:
        The notifier, wrapped or not.

    Raises:
        ConfigError: If a decorator value has the wrong type or is invalid.
    """
    prefix = f"Watcher {watcher_name!r} key 'notify':"
    send_alerts = options.get("send_alerts", False)
    if not isinstance(send_alerts, bool):
        msg = f"{prefix} 'send_alerts' must be a boolean, got {type(send_alerts).__name__}"
        raise ConfigError(msg)
    if "rate_limit" in options:
        notifier = _rate_limited(prefix, notifier, options["rate_limit"], send_alerts)
    if "quiet_hours" in options:
        notifier = _quiet_hours(prefix, notifier, options["quiet_hours"], send_alerts)
    return notifier


def _rate_limited(prefix: str, notifier: Notifier, value: object, send_alerts: bool) -> Notifier:
    """Wrap a notifier in `RateLimited` built from the `rate_limit` value.

    Args:
        prefix: Start of error messages, naming the watcher and key.
        notifier: Notifier to wrap.
        value: `rate_limit` value from the config.
        send_alerts: Whether alerts bypass the limit.

    Returns:
        The wrapped notifier.

    Raises:
        ConfigError: If the value is not a positive integer.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        msg = f"{prefix} 'rate_limit' must be an integer, got {type(value).__name__}"
        raise ConfigError(msg)
    try:
        return RateLimited(notifier, value, send_alerts=send_alerts)
    except ValueError as err:
        msg = f"{prefix} rate_limit: {err}"
        raise ConfigError(msg) from err


def _quiet_hours(prefix: str, notifier: Notifier, value: object, send_alerts: bool) -> Notifier:
    """Wrap a notifier in `QuietHours` built from the `quiet_hours` value.

    Args:
        prefix: Start of error messages, naming the watcher and key.
        notifier: Notifier to wrap.
        value: `quiet_hours` value from the config, `[start, end]`.
        send_alerts: Whether alerts bypass the quiet hours.

    Returns:
        The wrapped notifier.

    Raises:
        ConfigError: If the value is not a list of two valid hours.
    """
    if (
        not isinstance(value, list)
        or len(value) != 2
        or any(isinstance(hour, bool) or not isinstance(hour, int) for hour in value)
    ):
        msg = f"{prefix} 'quiet_hours' must be a list of two integers, got {type(value).__name__}"
        raise ConfigError(msg)
    start, end = value
    try:
        return QuietHours(notifier, start, end, send_alerts=send_alerts)
    except ValueError as err:
        msg = f"{prefix} quiet_hours: {err}"
        raise ConfigError(msg) from err


def _watcher_name(entry: _YamlMapping, seen_names: set[str]) -> str:
    """Validate and return the watcher name, ensuring it is unique.

    Args:
        entry: Watcher configuration mapping.
        seen_names: Set of already seen watcher names, updated in place.

    Returns:
        The validated watcher name.

    Raises:
        ConfigError: If the name is missing, empty, not a string, or duplicated.
    """
    if "name" not in entry:
        msg = "Watcher entry missing required key 'name'"
        raise ConfigError(msg)
    name = entry["name"]
    if not isinstance(name, str) or not name.strip():
        msg = f"Watcher key 'name' must be a non-empty string, got {name!r}"
        raise ConfigError(msg)
    if name in seen_names:
        msg = f"Watcher {name!r} key 'name': duplicate watcher name"
        raise ConfigError(msg)
    seen_names.add(name)
    return name


def _check_watcher_keys(name: str, entry: _YamlMapping) -> None:
    """Validate allowed keys and ensure required source and diff keys are present.

    Args:
        name: Name of the watcher for error messages.
        entry: Watcher configuration mapping.

    Raises:
        ConfigError: If an unknown key is present or 'source'/'diff' is missing.
    """
    for key in entry:
        if key not in _ALLOWED_WATCHER_KEYS:
            msg = f"Watcher {name!r} has unknown key {key!r}"
            raise ConfigError(msg)
    if "source" not in entry:
        msg = f"Watcher {name!r} missing required key 'source'"
        raise ConfigError(msg)
    if "diff" not in entry:
        msg = f"Watcher {name!r} missing required key 'diff'"
        raise ConfigError(msg)


def _add_interval(builder: WatcherBuilder, name: str, entry: _YamlMapping) -> None:
    """Configure check interval on the builder if specified.

    Args:
        builder: WatcherBuilder to configure.
        name: Name of the watcher for error messages.
        entry: Watcher configuration mapping.

    Raises:
        ConfigError: If the interval specification is invalid.
    """
    if "interval" not in entry:
        return
    try:
        builder.every(parse_interval(entry["interval"]))
    except ConfigError as err:
        msg = f"Watcher {name!r} key 'interval': {err}"
        raise ConfigError(msg) from err


def _add_filters(builder: WatcherBuilder, name: str, entry: _YamlMapping) -> None:
    """Configure filter chain on the builder if specified.

    Args:
        builder: WatcherBuilder to configure.
        name: Name of the watcher for error messages.
        entry: Watcher configuration mapping.

    Raises:
        ConfigError: If 'filters' is not a list or contains an invalid filter.
    """
    if "filters" not in entry:
        return
    filters_raw = entry["filters"]
    if not isinstance(filters_raw, list):
        msg = f"Watcher {name!r} key 'filters': must be a list"
        raise ConfigError(msg)
    for filter_entry in filters_raw:
        builder.only_if(build_filter(name, filter_entry))


def _add_notifiers(builder: WatcherBuilder, name: str, entry: _YamlMapping) -> None:
    """Configure notifiers on the builder if specified.

    Args:
        builder: WatcherBuilder to configure.
        name: Name of the watcher for error messages.
        entry: Watcher configuration mapping.

    Raises:
        ConfigError: If 'notify' is not a list or contains an invalid notifier.
    """
    if "notify" not in entry:
        return
    notify_raw = entry["notify"]
    if not isinstance(notify_raw, list):
        msg = f"Watcher {name!r} key 'notify': must be a list"
        raise ConfigError(msg)
    for notifier_cfg in notify_raw:
        if not isinstance(notifier_cfg, dict):
            msg = f"Watcher {name!r} key 'notify': must be a mapping"
            raise ConfigError(msg)
        decorator_options = {
            key: notifier_cfg[key] for key in _NOTIFIER_DECORATOR_KEYS if key in notifier_cfg
        }
        plugin_cfg = {
            key: value for key, value in notifier_cfg.items() if key not in _NOTIFIER_DECORATOR_KEYS
        }
        notifier = _build_component("notify", "notifier", create_notifier, name, plugin_cfg)
        builder.notify(_wrap_notifier(name, notifier, decorator_options))


def _build_watcher(entry: object, seen_names: set[str]) -> WatcherBuilder:
    """Build a WatcherBuilder from a single watcher configuration entry.

    Args:
        entry: Watcher configuration mapping.
        seen_names: Set of already seen watcher names for duplicate detection.

    Returns:
        Configured WatcherBuilder.

    Raises:
        ConfigError: If the watcher configuration has missing or invalid keys.
    """
    if not isinstance(entry, dict):
        msg = "Watcher entry must be a mapping"
        raise ConfigError(msg)

    name = _watcher_name(entry, seen_names)
    _check_watcher_keys(name, entry)

    source = _build_component("source", "source", create_source, name, entry["source"])
    differ = _build_component("diff", "differ", create_differ, name, entry["diff"])
    builder = WatcherBuilder(name).source(source).diff(differ)

    _add_interval(builder, name, entry)
    _add_filters(builder, name, entry)
    _add_notifiers(builder, name, entry)

    return builder


def load_config(path: Path) -> Config:
    """Read a YAML config file.

    Sources, differs, notifiers and filters are created by name through the
    registry and handed to a WatcherBuilder, the same one the Python API uses
    (see ADR-018). `${NAME}` placeholders in any value are replaced from the
    environment, so secrets stay out of the file (see ADR-010). The modules
    listed under `plugins` are imported first, so the watchers can use their
    plugins (see ADR-035). Notify entries may also carry the optional
    decorators of ADR-026. The file format is described in ADR-017 and shown
    in `examples/config.yaml`.

    Args:
        path: Path to the YAML file.

    Returns:
        The database path and one builder per watcher.

    Raises:
        ConfigError: If the file is missing, is not valid YAML, lacks a
            required key, names an unknown plugin, repeats a watcher name,
            refers to an environment variable that is not set or lists a
            plugin module that cannot be imported.
    """
    raw_config = _substitute_env_vars(_read_yaml(path))
    for key in raw_config:
        if key not in _ALLOWED_TOP_LEVEL_KEYS:
            msg = f"Config file {path} has unknown key {key!r}"
            raise ConfigError(msg)

    load_plugins(raw_config.get("plugins", []), path.parent)
    database = _resolve_database(raw_config.get("database"), path.parent)
    if "watchers" not in raw_config:
        msg = f"Config file {path} lacks required key 'watchers'"
        raise ConfigError(msg)
    watchers_raw = raw_config["watchers"]
    if not isinstance(watchers_raw, list):
        msg = f"Config file {path} key 'watchers' must be a list"
        raise ConfigError(msg)

    seen_names: set[str] = set()
    builders = [_build_watcher(entry, seen_names) for entry in watchers_raw]

    return Config(database=database, watchers=tuple(builders))
