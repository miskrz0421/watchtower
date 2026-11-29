# Plugin demo: GitHub pull requests

A watcher that checks open PRs in `Marvisak/VIctory` every 10 minutes through the
built-in `json_api` source. The `items` differ and `new_items` filter keep only PRs
that appeared since the previous check. Each new PR goes to two notifiers: the
built-in `desktop` notifier and the `file` notifier from [`file_notifier.py`](file_notifier.py),
a plugin that appends the console's event format to a text file. The plugin takes an
optional `encoding` keyword argument, which defaults to `utf-8`.

Run the commands from the repository root:

```bash
uv run watchtower plugins examples/plugin_demo/config.yaml   # lists the `file` notifier plugin
uv run watchtower check examples/plugin_demo/config.yaml     # one check; saves the first baseline
uv run watchtower run examples/plugin_demo/config.yaml       # repeats every 10 min, Ctrl+C to stop
```

The notifications land in `.artifacts/pr-notifications.txt` (gitignored); snapshots and
history go into `examples/plugin_demo/demo.db`. The first check only saves a
baseline, so add a PR (or wait for a real one) and check again to see a notification.

`desktop` needs the extra installed (`uv sync --extra desktop`, included in `uv sync` for
developers). The requests are unauthenticated, which GitHub limits to 60 per hour; one
check every 10 minutes stays within that limit. The file notifier's `path` is relative to
the working directory, like any other plugin argument in the config.
