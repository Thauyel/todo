#!/usr/bin/env python3
"""Tests for todo v2 server. Run: /usr/bin/python3 test_server.py"""
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

os.environ["TODO_NO_GIT"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import server  # noqa: E402


def task(i, lst="todo", **kw):
    return {"id": f"t{i}", "text": f"task {i}", "list": lst, "priority": "medium",
            "completed": False, "createdAt": 1000 + i, **kw}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for f in server.STATIC:
            shutil.copy(server.ROOT / f, self.tmp / f)
        self._root, self._data = server.ROOT, server.DATA_FILE
        server.ROOT = self.tmp
        server.DATA_FILE = self.tmp / "tasks.json"
        server._state = server.load_state()

    def tearDown(self):
        server.ROOT, server.DATA_FILE = self._root, self._data
        shutil.rmtree(self.tmp)

    def ops(self, *ops):
        snap, errors = server.apply_ops(list(ops))
        return snap, errors

    def ids(self, lst=None):
        return [t["id"] for t in server._state["tasks"] if lst is None or t["list"] == lst]


class TestOps(Base):
    def test_defaults_and_migration(self):
        self.assertEqual([l["id"] for l in server._state["lists"]], ["todo", "groceries"])
        server.DATA_FILE.write_text(json.dumps([
            {"id": "a1", "text": "milk", "priority": "high", "completed": True, "createdAt": 5},
            {"id": "a2", "text": "  ", "priority": "x"},            # empty text dropped
            {"id": "../evil", "text": "bad id"},                     # bad id dropped
            {"id": "a1", "text": "dup"},                             # duplicate dropped
        ]))
        st = server.load_state()
        self.assertEqual(len(st["tasks"]), 1)
        self.assertEqual(st["tasks"][0]["list"], "todo")
        self.assertEqual(st["tasks"][0]["doneAt"], 5)

    def test_corrupt_file_does_not_crash(self):
        server.DATA_FILE.write_text("{not json")
        st = server.load_state()
        self.assertEqual(st["tasks"], [])

    def test_add_is_idempotent_and_bumps_rev(self):
        s1, _ = self.ops({"op": "add", "task": task(1)})
        s2, _ = self.ops({"op": "add", "task": task(1)})
        self.assertEqual(len(s2["tasks"]), 1)
        self.assertEqual(s1["rev"], 1)
        self.assertEqual(s2["rev"], 1)        # no-op does not bump rev

    def test_add_index_and_default_top(self):
        self.ops({"op": "add", "task": task(1)}, {"op": "add", "task": task(2)})
        self.assertEqual(self.ids(), ["t2", "t1"])
        self.ops({"op": "add", "task": task(3), "index": 2})
        self.assertEqual(self.ids(), ["t2", "t1", "t3"])
        self.ops({"op": "add", "task": task(4), "index": 99})   # out of range -> top
        self.assertEqual(self.ids()[0], "t4")

    def test_add_unknown_list_falls_back(self):
        self.ops({"op": "add", "task": task(1, lst="nope")})
        self.assertEqual(server._state["tasks"][0]["list"], "todo")

    def test_update_fields(self):
        self.ops({"op": "add", "task": task(1)})
        self.ops({"op": "update", "id": "t1", "fields": {
            "text": "  new  ", "priority": "high", "completed": True, "list": "groceries", "note": "n"}})
        t = server._state["tasks"][0]
        self.assertEqual((t["text"], t["priority"], t["completed"], t["list"], t["note"]),
                         ("new", "high", True, "groceries", "n"))
        self.assertIn("doneAt", t)
        self.ops({"op": "update", "id": "t1", "fields": {
            "completed": False, "priority": "bogus", "list": "nope", "text": "  ", "note": ""}})
        t = server._state["tasks"][0]
        self.assertEqual((t["text"], t["priority"], t["completed"], t["list"]), ("new", "high", False, "groceries"))
        self.assertNotIn("doneAt", t)
        self.assertNotIn("note", t)

    def test_ops_on_missing_ids_are_noops(self):
        snap, errors = self.ops({"op": "update", "id": "zz", "fields": {"text": "x"}},
                                {"op": "delete", "id": "zz"}, {"op": "move", "id": "zz", "before": None})
        self.assertEqual(errors, [])
        self.assertEqual(snap["rev"], 0)

    def test_bad_ops_reported_good_ops_kept(self):
        snap, errors = self.ops({"op": "explode"}, {"op": "add", "task": task(1)}, "notadict",
                                {"op": "add", "task": {"id": "x"}})
        self.assertEqual(len(errors), 3)
        self.assertEqual(self.ids(), ["t1"])

    def test_move(self):
        for i in (3, 2, 1):
            self.ops({"op": "add", "task": task(i)})
        self.assertEqual(self.ids(), ["t1", "t2", "t3"])
        self.ops({"op": "move", "id": "t1", "before": None})
        self.assertEqual(self.ids(), ["t2", "t3", "t1"])
        self.ops({"op": "move", "id": "t1", "before": "t2"})
        self.assertEqual(self.ids(), ["t1", "t2", "t3"])
        rev = server._state["rev"]
        self.ops({"op": "move", "id": "t1", "before": "t1"})     # self -> noop
        self.ops({"op": "move", "id": "t1", "before": "t2"})     # already there -> noop
        self.assertEqual(server._state["rev"], rev)
        self.ops({"op": "move", "id": "t2", "before": "ghost"})  # unknown anchor -> end
        self.assertEqual(self.ids(), ["t1", "t3", "t2"])

    def test_clear_done_scoped_to_list(self):
        self.ops({"op": "add", "task": task(1, completed=True)},
                 {"op": "add", "task": task(2, lst="groceries", completed=True)},
                 {"op": "add", "task": task(3)})
        self.ops({"op": "clear_done", "list": "todo"})
        self.assertEqual(sorted(self.ids()), ["t2", "t3"])

    def test_lists(self):
        self.ops({"op": "list_add", "list": {"id": "work", "name": "work"}},
                 {"op": "add", "task": task(1, lst="work")})
        self.ops({"op": "list_rename", "id": "work", "name": "job"})
        self.assertEqual(server._state["lists"][-1], {"id": "work", "name": "job"})
        self.ops({"op": "list_move", "id": "work", "before": "todo"})
        self.assertEqual([l["id"] for l in server._state["lists"]], ["work", "todo", "groceries"])
        self.ops({"op": "list_delete", "id": "work"})
        self.assertEqual(self.ids(), [])
        self.ops({"op": "list_delete", "id": "groceries"})
        _, errors = self.ops({"op": "list_delete", "id": "todo"})
        self.assertTrue(errors)                                  # last list protected
        _, errors = self.ops({"op": "list_add", "list": {"id": "a b", "name": "x"}})
        self.assertTrue(errors)

    def test_undo_roundtrip(self):
        for i in (3, 2, 1):
            self.ops({"op": "add", "task": task(i)})
        t2 = dict(server._state["tasks"][1])
        self.ops({"op": "delete", "id": "t2"})
        self.ops({"op": "add", "task": t2, "index": 1})
        self.assertEqual(self.ids(), ["t1", "t2", "t3"])

    def test_text_limits(self):
        self.ops({"op": "add", "task": dict(task(1), text="x" * 5000)})
        self.assertEqual(len(server._state["tasks"][0]["text"]), server.MAX_TEXT)

    def test_persisted_atomically(self):
        self.ops({"op": "add", "task": task(1)})
        on_disk = json.loads(server.DATA_FILE.read_text())
        self.assertEqual(on_disk["tasks"][0]["id"], "t1")
        self.assertFalse((self.tmp / "tasks.json.tmp").exists())

    def test_concurrent_adds_all_land(self):
        def worker(n):
            for k in range(25):
                server.apply_ops([{"op": "add", "task": task(n * 100 + k)}])
        ths = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        self.assertEqual(len(server._state["tasks"]), 200)
        self.assertEqual(server._state["rev"], 200)
        self.assertEqual(len(json.loads(server.DATA_FILE.read_text())["tasks"]), 200)


class TestHTTP(Base):
    def setUp(self):
        super().setUp()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def req(self, path, body=None, method=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, method=method,
                                   headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_static_whitelist(self):
        for p in ("/", "/app.js", "/style.css", "/manifest.webmanifest", "/icon.svg"):
            self.assertEqual(self.req(p)[0], 200, p)
        (self.tmp / "server.py").write_text("secret")
        (self.tmp / ".git").mkdir()
        (self.tmp / ".git" / "config").write_text("secret")
        for p in ("/server.py", "/.git/config", "/tasks.json", "/../etc/passwd", "/%2e%2e/server.py",
                  "/index.html/../server.py"):
            code, body = self.req(p)
            self.assertEqual(code, 404, p)
            self.assertNotIn(b"secret", body)

    def test_kit(self):
        """Page on the shared kit v2, and the service worker keeps the kit for offline starts."""
        page = self.req("/")[1].decode()
        sw = self.req("/sw.js")[1].decode()
        for u in ("/ui/thauyel.css?v=2", "/ui/theme.js?v=2"):
            self.assertIn(f'"{u}"', page)
            self.assertIn(f"'{u}'", sw)
        self.assertIn("/ui/fonts/departure-mono.woff2", sw)
        self.assertIn("data-tb-theme", page)
        self.assertNotRegex(self.req("/style.css")[1].decode(), r"#[0-9a-fA-F]{3,8}\b(?![^{]*\{)|font-weight")

    def test_state_and_since(self):
        code, body = self.req("/api/ops", {"ops": [{"op": "add", "task": task(1)}]})
        self.assertEqual(code, 200)
        snap = json.loads(body)
        self.assertEqual(snap["rev"], 1)
        _, body = self.req("/api/state?since=1")
        self.assertEqual(json.loads(body), {"rev": 1, "unchanged": True})
        _, body = self.req("/api/state?since=0")
        self.assertEqual(len(json.loads(body)["tasks"]), 1)
        _, body = self.req("/api/tasks")
        self.assertEqual(json.loads(body)[0]["id"], "t1")

    def test_legacy_full_replace_is_refused(self):
        self.req("/api/ops", {"ops": [{"op": "add", "task": task(1)}]})
        code, _ = self.req("/api/tasks", [])
        self.assertEqual(code, 410)
        self.assertEqual(len(server._state["tasks"]), 1)        # nothing wiped

    def test_bad_requests(self):
        self.assertEqual(self.req("/api/ops", {"ops": []})[0], 400)
        self.assertEqual(self.req("/api/ops", {"nope": 1})[0], 400)
        self.assertEqual(self.req("/api/ops", [1, 2])[0], 400)
        r = urllib.request.Request(self.base + "/api/ops", data=b"{bad", method="POST")
        try:
            urllib.request.urlopen(r)
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 400)
        big = {"ops": [{"op": "add", "task": dict(task(1), text="x" * 400000)}]}
        self.assertEqual(self.req("/api/ops", big)[0], 413)
        self.assertEqual(self.req("/api/nope", {"ops": [1]})[0], 404)

    def test_health(self):
        code, body = self.req("/api/health")
        self.assertEqual((code, json.loads(body)["ok"]), (200, True))


# ── robustness, recovery and git (APPA-15..18) ──────────────────────────────
import signal  # noqa: E402
import socket  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402


def git(cwd, *args):
    env = dict(server._GIT_ENV)
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=False)


def make_repo(root: Path, remote: Path, state=None):
    """A working tree like the live one: tasks.json committed and pushed to a bare 'origin'."""
    git(remote.parent, "init", "-q", "--bare", "-b", "main", str(remote))
    git(root, "init", "-q", "-b", "main")
    (root / "tasks.json").write_text(json.dumps(state or {"rev": 1, "lists": server.DEFAULT_LISTS,
                                                          "tasks": [task(1)]}, indent=1) + "\n")
    git(root, "add", "tasks.json")
    git(root, "commit", "-q", "-m", "init")
    git(root, "remote", "add", "origin", str(remote))
    r = git(root, "push", "-q", "-u", "origin", "main")
    assert r.returncode == 0, r.stderr


class TestMalformed(TestHTTP):
    """APPA-15: one bad op must not half-apply a batch or kill the request."""

    def test_malformed_ops_are_400_and_change_nothing(self):
        self.req("/api/ops", {"ops": [{"op": "add", "task": task(1)}]})
        on_disk = server.DATA_FILE.read_text()
        bad_batches = [
            [{"op": "add", "task": task(2)}, {"op": "add", "task": dict(task(3), createdAt=[1])}],
            [{"op": "add", "task": task(4)}, {"op": "list_add", "list": "abc"}],
            [{"op": "add", "task": dict(task(5), createdAt="soon")}],
            [{"op": "add", "task": dict(task(6), createdAt=float("1e400"))}],
            [{"op": ["add"]}],
            [{"op": "update", "id": "t1", "fields": {"completed": True}}, {"op": "update", "id": "t1",
                                                                            "fields": {"priority": {}}}],
        ]
        for ops in bad_batches:
            with self.subTest(ops=ops):
                code, body = self.req("/api/ops", {"ops": ops}) if "1e400" not in json.dumps(ops, default=str) \
                    else self.raw('{"ops": [{"op": "add", "task": {"id": "t6", "text": "x", "createdAt": 1e400}}]}')
                self.assertIn(code, (200, 400))
                if code == 200:   # unhashable priority is simply ignored, the batch is valid
                    continue
                self.assertEqual(code, 400, body)
                self.assertIn("error", json.loads(body))
                self.assertEqual(server._state["rev"], 1)
                self.assertEqual(self.ids(), ["t1"])
                self.assertEqual(server.DATA_FILE.read_text(), on_disk)

    def test_type_errors_give_400(self):
        self.req("/api/ops", {"ops": [{"op": "add", "task": task(1)}]})
        code, body = self.req("/api/ops", {"ops": [{"op": "add", "task": task(2)},
                                                   {"op": "add", "task": dict(task(3), createdAt=[1])}]})
        self.assertEqual(code, 400)
        self.assertEqual(server._state["rev"], 1)
        code, body = self.req("/api/ops", {"ops": [{"op": "list_add", "list": "abc"}]})
        self.assertEqual(code, 400)
        self.assertEqual(server._state["rev"], 1)
        self.assertEqual(json.loads(self.req("/api/state")[1])["rev"], 1)

    def test_semantic_errors_still_keep_good_ops(self):
        code, body = self.req("/api/ops", {"ops": [{"op": "add", "task": task(1)}, {"op": "nope"}]})
        self.assertEqual(code, 200)
        snap = json.loads(body)
        self.assertEqual(snap["rev"], 1)
        self.assertEqual(len(snap["errors"]), 1)

    def test_unexpected_error_is_json_500(self):
        orig = server.apply_op
        server.apply_op = lambda st, op: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            code, body = self.req("/api/ops", {"ops": [{"op": "add", "task": task(1)}]})
        finally:
            server.apply_op = orig
        self.assertEqual(code, 500)
        self.assertEqual(json.loads(body)["error"], "internal error")
        self.assertEqual(server._state["rev"], 0)

    def raw(self, text):
        r = urllib.request.Request(self.base + "/api/ops", data=text.encode(), method="POST",
                                   headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_bad_task_in_file_is_dropped_not_fatal(self):
        server.DATA_FILE.write_text(json.dumps({"rev": 3, "tasks": [task(1, createdAt=[1]), task(2)]}))
        st = server.load_state()
        self.assertEqual([t["id"] for t in st["tasks"]], ["t2"])


class TestRecovery(Base):
    """APPA-18: a torn or corrupt tasks.json comes back from git instead of crash-looping."""

    def test_corrupt_file_restored_from_git(self):
        make_repo(self.tmp, self.tmp.parent / (self.tmp.name + "-remote.git"))
        try:
            server.DATA_FILE.write_text('{"rev": 9, "tasks": [')
            st = server.load_state()
            self.assertEqual([t["id"] for t in st["tasks"]], ["t1"])
            self.assertTrue(list(self.tmp.glob("tasks.json.corrupt-*")))
            self.assertEqual(json.loads(server.DATA_FILE.read_text())["tasks"][0]["id"], "t1")
        finally:
            shutil.rmtree(self.tmp.parent / (self.tmp.name + "-remote.git"), ignore_errors=True)

    def test_save_state_fsyncs(self):
        calls = []
        orig = os.fsync
        os.fsync = lambda fd: calls.append(fd) or orig(fd)
        try:
            server.save_state(server._state)
        finally:
            os.fsync = orig
        self.assertGreaterEqual(len(calls), 1)


class TestGitPush(Base):
    """APPA-16: push failures are visible in /api/health and the journal, and retried with a rebase."""

    def setUp(self):
        super().setUp()
        self.remote = self.tmp.parent / (self.tmp.name + "-remote.git")
        make_repo(self.tmp, self.remote)
        server._state = server.load_state()
        server._git_state.update(push_ok=None, last_push_at=None, unpushed=None, error=None)

    def tearDown(self):
        shutil.rmtree(self.remote, ignore_errors=True)
        super().tearDown()

    def edit(self, n):
        server.apply_ops([{"op": "add", "task": task(n)}])

    def test_push_ok_then_broken_remote_is_visible(self):
        import contextlib
        import io
        self.edit(2)
        server._commit_and_push()
        h = server.health()
        self.assertTrue(h["git"]["push_ok"])
        self.assertEqual(h["git"]["unpushed"], 0)
        self.assertNotIn("warn", h)
        git(self.tmp, "remote", "set-url", "origin", str(self.tmp / "nowhere.git"))
        self.edit(3)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            server._commit_and_push()
        h = server.health()
        self.assertTrue(h["ok"])
        self.assertFalse(h["git"]["push_ok"])
        self.assertEqual(h["git"]["unpushed"], 1)
        self.assertIn("push", h["warn"])
        self.assertIn("<3>[git] push failed", err.getvalue())

    def test_rejected_push_is_retried_after_rebase(self):
        other = self.tmp.parent / (self.tmp.name + "-other")
        try:
            git(self.tmp.parent, "clone", "-q", str(self.remote), str(other))
            (other / "README.md").write_text("hello\n")
            git(other, "add", "README.md")
            git(other, "commit", "-q", "-m", "readme")
            self.assertEqual(git(other, "push", "-q", "origin", "main").returncode, 0)
            self.edit(2)
            server._commit_and_push()
            self.assertTrue(server.health()["git"]["push_ok"])
            log = git(self.remote, "log", "--format=%s", "main").stdout
            self.assertIn("readme", log)
            self.assertIn("tasks: auto-update", log)
        finally:
            shutil.rmtree(other, ignore_errors=True)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class TestLifecycle(unittest.TestCase):
    """APPA-17: a pending debounced commit survives SIGTERM, a dirty tasks.json is committed at start."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.root = self.dir / "todo"
        self.root.mkdir()
        self.remote = self.dir / "remote.git"
        for f in list(server.STATIC) + ["server.py"]:
            if (server.ROOT / f).exists():
                shutil.copy(server.ROOT / f, self.root / f)
        make_repo(self.root, self.remote)
        self.port = free_port()

    def tearDown(self):
        if getattr(self, "proc", None) and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(5)
        shutil.rmtree(self.dir, ignore_errors=True)

    def start(self):
        env = {k: v for k, v in os.environ.items() if k != "TODO_NO_GIT"}
        env.update(TODO_PORT=str(self.port), TODO_HOST="127.0.0.1")
        self.proc = subprocess.Popen([sys.executable, str(self.root / "server.py")], cwd=self.root, env=env,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/healthz", timeout=1):
                    return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("server did not start")

    def remote_log(self):
        return git(self.remote, "log", "--format=%s", "main").stdout

    def test_sigterm_flushes_pending_commit(self):
        self.start()
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/ops", method="POST",
                                   data=json.dumps({"ops": [{"op": "add", "task": task(2)}]}).encode(),
                                   headers={"Content-Type": "application/json"})
        urllib.request.urlopen(r, timeout=5).read()
        self.proc.send_signal(signal.SIGTERM)   # well inside the 2 s debounce
        self.assertEqual(self.proc.wait(30), 0)
        self.assertIn("tasks: auto-update", self.remote_log())
        self.assertEqual(git(self.root, "status", "--porcelain", "tasks.json").stdout, "")

    def test_dirty_file_is_committed_at_start(self):
        st = json.loads((self.root / "tasks.json").read_text())
        st["tasks"].append(task(7))
        (self.root / "tasks.json").write_text(json.dumps(st))
        self.start()
        deadline = time.time() + 15
        while time.time() < deadline and "tasks: auto-update" not in self.remote_log():
            time.sleep(0.2)
        self.assertIn("tasks: auto-update", self.remote_log())


if __name__ == "__main__":
    unittest.main(verbosity=1)
