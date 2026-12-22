# todo

Personal todo / groceries app at https://thauyel.com/todo/. Vanilla HTML/CSS/JS,
stdlib Python server, no build step, no dependencies. Looks: the shared kit v2
(`/ui/thauyel.css`, light and dark, theme button); `style.css` only adds what the
kit lacks.

- Lists as tabs (todo, groceries, + your own). Tap the active tab to rename;
  clear the name to delete (with undo).
- Tap a task to edit, tap its dot to cycle priority, `!h` / `!l` when typing.
- Drag `::` to reorder (mouse and touch); drop onto a tab to move it to that list.
- Paste several lines to add several tasks at once.
- Undo for delete, clear done and list delete (toast or ctrl+z).
- Works offline: changes queue locally and sync when the connection is back;
  a service worker (`sw.js`, network first) keeps the app shell and the kit (`/ui/`),
  so the app also opens with no network. PNG icons for iOS and Android.
- A task's note (e.g. `for: cacio e pepe` from the recipe app) shows as a
  muted second line; tap it to edit, clear it to remove it.
- Live across devices (polls every 4 s, instantly on focus).
- The recipe app (thauyel.com/recipe/) can push a recipe's ingredients into
  the groceries list.

## Sync model

The server owns the state (`tasks.json`, `{rev, lists, tasks}`). Clients never
upload the whole list; they send small ops to `POST /api/ops` which the server
applies to the current state, so two devices editing at once merge instead of
overwriting each other. Every change is auto-committed and pushed (2 s
debounce) as `Iris <iris@thauyel.com>`, so git history is the backup.

- A batch is applied to a copy and swapped in at the end. A malformed op (wrong
  JSON types) rejects the whole batch with 400 and changes nothing; the client
  drops a 4xx batch, so its offline queue cannot get stuck. Ops that are well
  formed but do not apply are listed in `errors` and the rest is kept.
- `tasks.json` is written to a temp file, fsynced, then renamed. If it is ever
  unreadable at start, it is moved to `tasks.json.corrupt-<time>` and the last
  committed version is restored.
- A failed push is retried once after `git pull --rebase`. Failures are logged
  at error priority (`journalctl -u todo -p err`) and shown in `/api/health`
  (`git.push_ok`, `git.unpushed`, `warn`), which the stats page shows as a
  warning. SIGTERM flushes a pending commit; at start a dirty `tasks.json` is
  committed and unpushed commits are pushed.

## API

    GET  /api/state[?since=REV]   {rev, lists, tasks} or {rev, unchanged: true}
    POST /api/ops                 {ops: [...]} -> new state
    GET  /api/tasks               flat task array (read-only, legacy)
    GET  /api/health              {ok, rev, git: {push_ok, last_push_at, unpushed}[, warn]}
    GET  /healthz                 the same (probed by list and stats, not logged)

Ops: `add`, `update`, `delete`, `move`, `clear_done`, `list_add`,
`list_rename`, `list_delete`, `list_move`. See the docstring in `server.py`.

## Dev

    TODO_PORT=8790 TODO_NO_GIT=1 python3 server.py    # in a copy: it writes tasks.json next to server.py
    /usr/bin/python3 -m pytest -q                      # unit, HTTP, git (temp repos) and SIGTERM tests

## Service

`todo.service` runs as ubuntu with a sandbox drop-in
(`/etc/systemd/system/todo.service.d/10-hardening.conf`): read-only system and
home, writes only to this directory (tasks.json and .git), secrets other than
`~/.git-credentials` (needed for the push) inaccessible, 256 MB memory cap.
`20-ops.conf` sets `TimeoutStopSec=75` so a stop can finish the final push.
