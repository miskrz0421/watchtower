# Architecture

Watchtower checks sources (web pages, feeds, JSON APIs, files) on a schedule, finds what changed
since the last check, keeps the changes that pass the filters and sends them to notifiers. This
file describes how the code is built; the reasons behind each choice are in
[decisions.md](decisions.md) and are referred to as ADR-NNN.

## Layers

```
+------------------------------------------------------------------+
|  front ends   cli.py                          gui/               |
+------------------------------------------------------------------+
|  set-up       config/    YAML file -> WatcherBuilder per watcher |
+------------------------------------------------------------------+
|  runtime      core/      Scheduler, Watcher, states, commands    |
+------------------------------------------------------------------+
|  plugins      sources/   diffs/   filters/   notifiers/          |
|  data         storage/   reports/                                |
+------------------------------------------------------------------+
|  foundation   _models   _errors   _events   _registry            |
|               _http     _retry                                   |
+------------------------------------------------------------------+
          a package imports only from the layers below it
```

| Layer | Packages | Imports from |
|---|---|---|
| Front ends | `cli.py`, `gui/` | any layer below |
| Set-up | `config/` | `core/` (the builder), `filters/`, `notifiers/` (decorators), foundation |
| Runtime | `core/` | the plugin base classes, `storage/`, foundation |
| Plugins and data | `sources/`, `diffs/`, `filters/`, `notifiers/`, `storage/`, `reports/` | foundation only; `reports/` also reads `storage/` |
| Foundation | `_models`, `_errors`, `_events`, `_registry`, `_http`, `_retry` | nothing above it at runtime |

Three rules follow from it:

- **The runtime never imports Qt.** The GUI is one more subscriber on the event bus, so
  `watchtower run` works on a server without a display, and `core/` is tested without Qt.
- **Plugins do not know each other or the runtime.** A source never imports a filter or the
  scheduler, so each one can be written, tested and replaced on its own.
- **Optional parts are imported only where they are used.** PySide6 (`gui` extra), pandas and
  matplotlib (`reports`) and `desktop-notifier` (`desktop`) are imported inside the command or
  plugin that needs them; without them the rest works, and that command ends in one `Error:` line
  naming what to install (ADR-003).

Two imports point upwards and are allowed on purpose: `_registry` imports the plugin base classes
inside a function, to check that a registered class is of the right kind (ADR-034), and `_events`
imports `WatcherStatus` from `core/` only for type checking.

## From a config file to running watchers

```
config.yaml
   |  load_config()                                  config/_loader.py
   |    ${NAME} -> value of the environment variable  (ADR-010)
   |    plugins: files and modules are imported       (ADR-035)
   |    every source, diff, filter and notifier entry:
   |      registry create(kind, name, **arguments)    _registry.py
   v
Config: database path + one WatcherBuilder per watcher
   |  cli.py adds the SnapshotStore and the EventBus,
   |  then build()                                   core/_builder.py
   v
Watchers -> Scheduler.add()                          core/_scheduler.py
   |
   +-- watchtower run    Scheduler.run_forever() in the main thread
   +-- watchtower gui    the same loop in an EngineThread (QThread)
   +-- watchtower check  Watcher.check_once() for each watcher, once
```

Python code can build a watcher with the same `WatcherBuilder`, without a config file (ADR-018).
Reload config repeats these steps and swaps the scheduler's watchers for the new ones; if the
file is invalid, the old watchers keep running (ADR-028).

## One check

```
Scheduler: the watcher is due
 |
 +- Watcher.check_once()                             core/_watcher.py
 |    1. Source.snapshot()      fetch() + parse() -> Snapshot
 |    2. SnapshotStore.load()   the Snapshot of the previous check
 |    3. Differ.diff(old, new)  -> Changes; none on the first check
 |    4. Filter.matches(change) keep the Changes that pass every filter
 |    5. Notifier.send(event)   one ChangeEvent to each of its notifiers
 |    6. SnapshotStore.save()   only now, so an alert is never lost
 |    7. EventBus.publish()     ChangeDetected, CheckCompleted
 |
 |    A failure in steps 1-3 or 6 ends the check: nothing is saved,
 |    and the bus gets FetchFailed and a failed CheckCompleted.
 |
 +- next state = state.after_success() or state.after_failure()
 +- next check = now + state.delay(interval), or never (None)
```

The first check only saves a baseline, so starting a watcher does not report everything as new
(ADR-004). Filters judge single Changes, not whole events (ADR-005). A watcher calls its own
notifiers directly; the bus is for observers of every watcher, such as the history and the GUI
(ADR-006). The scheduler runs one check at a time, in one thread (ADR-007), and asks an injected
`Clock` for the time, so tests never sleep (ADR-008).

## Core concepts

These are the contracts between the packages. A change to one needs an entry in
[decisions.md](decisions.md).

| Concept | What it is | Key rules |
|---|---|---|
| **Item** | One thing being watched (a listing, a feed entry) | Frozen dataclass: `key`, `title`, `url`, `price`, `text`, `published`. Compared by value, so diffs can use sets (ADR-012). |
| **Snapshot** | The state of a source at one moment | Frozen: `items` (a tuple), `raw_text`, `taken_at`. Saved as JSON. |
| **Change** | One difference between two snapshots | `kind` is new, removed, changed or text; plus `item`, `before`, `diff_text`. |
| **ChangeEvent** | What a notifier receives | Watcher name, time, the Changes that passed the filters, a `summary`. An alert about the watcher itself has no Changes (ADR-033). |
| **Source** | Where data comes from (Template Method) | `snapshot()` calls the abstract `fetch()` and `parse()`. Raises `SourceError` or `ParseError`. |
| **Differ** | How to compare (Strategy) | `diff(old, new)` returns Changes; `old` is None on the first check. |
| **Filter** | What matters (Specification) | `matches(change)`; combined with `&`, `\|`, `~` into `And`, `Or`, `Not`. |
| **Notifier** | Where to send it (Adapter) | `send(event)`; raises `NotifyError`. Decorators wrap a notifier and are notifiers themselves. |
| **EventBus** | Observer hub | `subscribe(event_type, handler)`, `publish(event)`. Synchronous. |
| **Watcher** | One pipeline and its snapshot store | Built by `WatcherBuilder`. Has an `interval` but does not schedule itself. |
| **Scheduler** | Who runs when (Mediator) | Next due time and state per watcher; runs due watchers one at a time; applies queued commands first. |

## Events on the bus

| Event | Published when | Subscribers |
|---|---|---|
| `CheckCompleted` | After every check, with ok or error and duration | HistoryRecorder, LoggingObserver, GUI |
| `ChangeDetected` | A ChangeEvent passed the filters | HistoryRecorder, LoggingObserver, Changes tab |
| `FetchFailed` | A check failed (after the retries of an HTTP source) | observers interested only in failures |
| `WatcherStateChanged` | A watcher changed state (published by the Scheduler) | LoggingObserver, Watchers tab, tray icon |
| `ConfigReloaded` | The scheduler replaced its watchers after Reload config | LoggingObserver, Watchers tab, tray icon |

## Watcher states

```
              check fails              5th failure in a row
    Active ----------------> Backoff ---------------------> Disabled
      ^   <----------------   |   ^                         alerts the
      |     check succeeds    +---+ fails again:            user once
      |                       next delay x 2, at most 1 h
      |
      +---- Resume ---- Paused       (Pause works from any state)
      +---- Resume ---- Disabled
```

Each state is an object (State pattern, ADR-023): `delay(interval)` says when the watcher is
checked next (None: not at all), and `after_success()` and `after_failure()` return the state
that follows a check. The Scheduler keeps one state per watcher and publishes
`WatcherStateChanged` when it changes. A watcher that becomes Disabled alerts the user through its
own notifiers (ADR-033). A reload starts every watcher as Active again (ADR-028). HTTP sources
also retry a failed request a few times within one check (ADR-029), so Backoff starts only after
those retries.

## Storage

One SQLite file, named by `database` in the config:

| Table | Contents | Written by | Read by |
|---|---|---|---|
| `snapshots` | The last Snapshot of each watcher, as JSON | SnapshotStore | the Watcher on its next check, also after a restart |
| `changes` | One row per reported Change | HistoryRecorder | Changes tab, reports |
| `checks` | One row per check: time, ok or error, duration | HistoryRecorder | reports (failure rate) |

Every call opens its own connection, because a `sqlite3` connection must not be shared between
threads (ADR-013, ADR-021). Only reported Changes reach the history, so a watcher filtered with
`new_items` does not record later price changes (ADR-031).

## Threads in the GUI

```
GUI thread (Qt event loop)            engine thread (EngineThread)
--------------------------            ----------------------------
MainWindow, tabs, TrayIcon            Scheduler.run_forever()
   |                                     Watcher.check_once()
   | button: Scheduler.submit(Pause)          |
   +--------> SimpleQueue ----------> applied at once, between checks
                                              |
   +<------- queued Qt signal <------- EventBus.publish(event)
   |         (EngineBridge)                   |
widgets and models update             HistoryRecorder writes SQLite
```

- **Engine to GUI:** `EngineBridge` lives in the GUI thread and re-emits bus events as Qt signals,
  which Qt delivers to the GUI thread as queued calls. Only GUI-thread code touches widgets
  (ADR-024).
- **GUI to engine:** buttons submit a command (`Pause`, `Resume`, `CheckNow`, `ReloadConfig`) to a
  thread-safe queue and wake the scheduler, which applies them between two checks (Command
  pattern, ADR-023).
- **Log to GUI:** a `logging.Handler` passes the `watchtower` log lines to the Log tab through the
  bridge (ADR-032).
- **Desktop notifications** use `desktop-notifier`, not Qt, so they work the same in `run` and in
  `gui` (ADR-024).

## Errors

```
WatchtowerError
 +- SourceError              fetching failed (network, missing file)
 +- ParseError               the fetched content could not be read
 +- NotifyError              a notifier could not deliver an event
 +- StorageError             the SQLite file or saved data is unusable
 +- ConfigError              the config file or a watcher is invalid
 +- MissingDependencyError   an optional extra or library is missing
```

Each error is caught where something sensible can be done with it:

| Where | What happens |
|---|---|
| `Scheduler` | A failed check moves the watcher to Backoff, and in the end to Disabled. Errors other than `WatchtowerError` are logged as bugs, and the watcher is treated the same. |
| `Watcher` | A failing notifier is logged; the other notifiers still get the event. |
| `EventBus` | A failing handler is logged; the other handlers still get the event. |
| `cli.main` | Any `WatchtowerError` becomes one `Error: ...` line on stderr and exit code 1. |

## Extending Watchtower

Every source, differ, filter and notifier is a plugin: a subclass of the base class of its kind,
registered under a name with `@register_source`, `@register_differ`, `@register_filter` or
`@register_notifier`. The config refers to plugins by that name. The registry checks that the
name is free, that the class is of the right kind and that the config's arguments match the
constructor's simple type annotations, so a wrong value is a `ConfigError` when the config is
loaded rather than an exception in the middle of a check (ADR-034). A config lists its own plugin
files under `plugins` (ADR-035); `examples/plugin_demo/` is a complete example.

## Package layout

```
src/watchtower/
  __init__.py   public API: Watcher, models, events, base classes,
                registry (ADR-015)
  _models.py    Item, Snapshot, Change, ChangeKind, ChangeEvent
  _errors.py    WatchtowerError and its subclasses
  _events.py    event dataclasses, EventBus
  _registry.py  @register_* decorators, create(kind, name, **params)
  _retry.py     @retry, @timed
  _http.py      shared HTTP settings: timeout, user agent
  cli.py        commands: check, run, gui, report, plugins
  sources/      _base (Template Method), _file, _webpage, _rss,
                _json_api, _fake, _http, _polite (Proxy), _parsing
  diffs/        _base (Strategy), _text, _items
  filters/      _base (Specification, And/Or/Not), _builtin
  notifiers/    _base (Adapter), _console, _discord, _desktop,
                _decorators (RateLimited, QuietHours), _format
  storage/      _snapshots (Memento), _history, _recorder
  config/       _loader, _intervals, _filters, _plugins
  core/         _watcher, _builder (Builder), _scheduler (Mediator),
                _clock, _states (State), _commands (Command),
                _logging_observer
  reports/      _tables (pandas), _charts (matplotlib)
  gui/          _app (run_gui), _engine (EngineThread), _bridge,
                _tray, _main_window, _log_handler, _colours, _format
    tabs/       _watchers, _changes, _reports, _log

tests/          one folder per package, plus test_end_to_end.py,
                which runs the whole demo through `watchtower gui`
                without a window
examples/       config.yaml, fake_listings/ (demo website),
                plugin_demo/
docs/           this file, decisions.md, the sources of the PDF
```

Modules start with `_`; other code imports only what a package's `__init__.py` lists in
`__all__` (ADR-015).

## Design patterns

| Pattern | Where |
|---|---|
| Template Method | `sources/_base.py`: `snapshot()` calls `fetch()` and `parse()` |
| Memento | `storage/_snapshots.py`: `SnapshotStore` |
| Proxy | `sources/_polite.py`: `PoliteTransport`, polite and caching HTTP (ADR-030) |
| Factory and Registry | `_registry.py`, used by the YAML loader |
| Strategy | `diffs/`: `TextDiff`, `ItemDiff` |
| Specification and Composite | `filters/`: `&`, `\|`, `~` build `And`, `Or`, `Not` |
| Builder | `core/_builder.py`: `WatcherBuilder` |
| Adapter | `notifiers/`: one interface over the console, Discord and the desktop |
| Decorator | `notifiers/_decorators.py`: `RateLimited`, `QuietHours` |
| Observer | `_events.py`: `EventBus`; `gui/_bridge.py` |
| State | `core/_states.py` |
| Mediator | `core/_scheduler.py` |
| Command | `core/_commands.py` |
| Model-View | `gui/tabs/`: `QAbstractTableModel` subclasses |
