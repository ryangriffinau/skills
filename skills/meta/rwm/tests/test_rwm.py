"""Tests for rwm that need no terminal, no tmux and no Claude install."""
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

import agents  # noqa: E402
import ghostty  # noqa: E402
import rwm  # noqa: E402

A = "aaaaaaaa-0000-4000-8000-000000000001"
B = "bbbbbbbb-0000-4000-8000-000000000002"
C = "cccccccc-0000-4000-8000-000000000003"
FLAGS = ["--dangerously-skip-permissions"]

PS = """\
  100   100   300 ttys001  Wed Dec 16 01:43:01 2026     -/bin/zsh
  300   300   300 ttys001  Wed Dec 16 01:54:55 2026     claude -r one --dangerously-skip-permissions --chrome
  310   300   300 ttys001  Wed Dec 16 02:37:09 2026     caffeinate -i -t 300
  400   400   400 ttys002  Wed Dec 16 01:43:01 2026     -zsh
  500   500   500 ttys003  Wed Dec  6 01:00:00 2026     /usr/local/bin/am --port 8765
  600   600   600 ttys004  Wed Dec 16 01:00:00 2026     tmux attach -t skills
  700   700   700 ttys010  Wed Dec 16 01:00:00 2026     claude -r conductor --model opus
  800   800   800 ttys011  Wed Dec 16 01:00:00 2026     claude
  900   900   900 ??       Wed Dec 16 01:00:00 2026     claude --bg
  950   950   950 ttys005  Wed Dec 16 01:00:00 2026     /usr/bin/python3 rwm.py save
"""


def pane(tab, name, index, pane_id, tty, cwd="/w"):
    return {"window": "w1", "tab": tab, "tab_index": index, "tab_name": name,
            "id": pane_id, "tty": tty, "cwd": cwd}


def run(session_id, name, pid, tty, kind="interactive", status="idle", cwd="/w"):
    return {"id": session_id, "name": name, "cwd": cwd, "kind": kind, "status": status,
            "pid": pid, "tty": tty, "flags": list(FLAGS)}


class FakeSaved:
    def __init__(self, sessions):
        self.sessions = sessions

    def named(self, name):
        return [s for s in self.sessions if s["name"].lower() == name.lower()]

    def exists(self, session_id):
        return any(s["id"] == session_id for s in self.sessions)

    def folder(self, session_id):
        return next((s["folder"] for s in self.sessions if s["id"] == session_id), "")


def live_fixture():
    snap = {"front_window": "w1", "focused": "p1", "panes": [
        pane("t1", "dash", 1, "p1", "ttys001"),
        pane("t1", "dash", 1, "p2", "ttys002"),
        pane("t2", "util", 2, "p3", "ttys003"),
        pane("t3", "swarm", 3, "p4", "ttys004"),
        pane("t4", "", 4, "p5", "ttys005")]}
    clients, tmux_panes = agents.parse_tmux(
        "/dev/ttys004\tskills\n",
        "skills\t0.0\t/dev/ttys010\t/repo\tskills__user_0\n"
        "skills\t1.0\t/dev/ttys011\t/repo\tskills__cc_1\n"
        "hidden\t0.0\t/dev/ttys020\t/x\tzsh\n")
    claude = [run(A, "one", 300, "ttys001"), run(B, "conductor", 700, "ttys010"),
              run(C, "worker", 800, "ttys011"), run("dddddddd-0000-4000-8000-000000000004", "job", 900, "??", "bg")]
    return rwm.build_live(snap, agents.parse_ps(PS), claude, clients, tmux_panes, own_pgid=950)


class WorkspaceFile(unittest.TestCase):
    TEXT = "dash:\n# one\ncd ~ && claude -r %s\ncd ~\n\nutil:\ncd ~ && am\n" % A

    def test_round_trip(self):
        tabs = rwm.parse_workspace(self.TEXT)
        self.assertEqual([t["name"] for t in tabs], ["dash", "util"])
        self.assertEqual(tabs[0]["panes"][0], {"line": "cd ~ && claude -r " + A, "note": "one"})
        self.assertEqual(rwm.format_workspace(tabs), self.TEXT)

    def test_name_line_counts_only_at_block_start(self):
        tabs = rwm.parse_workspace("cd ~ && am\nlater:\n")
        self.assertEqual(tabs[0]["name"], "")
        self.assertEqual(len(tabs[0]["panes"]), 2)

    def test_tab_with_no_name_uses_first_folder(self):
        self.assertEqual(rwm.tab_title(rwm.parse_workspace("cd ~/Code/my-repo && am\n")[0]), "my-repo")

    def test_errors(self):
        with self.assertRaises(ValueError):
            rwm.parse_workspace("a:\ncd ~\n\na:\ncd ~\n")
        with self.assertRaises(ValueError):
            rwm.parse_workspace("a:\n\nb:\ncd ~\n")

    def test_classify(self):
        self.assertEqual(rwm.classify("cd ~ && claude -r %s --chrome" % A), {"kind": "claude", "ref": A})
        self.assertEqual(rwm.classify('claude --chrome --resume "My Conductor"')["ref"], "My Conductor")
        self.assertEqual(rwm.classify("cd ~ && claude -r")["kind"], "plain")
        self.assertEqual(rwm.classify("cd ~ && claude --chrome")["program"], "claude")
        self.assertEqual(rwm.classify("cd '/a b' && /usr/local/bin/am --port 1")["program"], "am")
        self.assertEqual(rwm.classify("cd ~/x")["program"], "")
        self.assertEqual(rwm.classify("codex resume " + A)["program"], "codex")


class Layout(unittest.TestCase):
    def test_new_tab(self):
        self.assertEqual(ghostty.layout(1), [])
        self.assertEqual(ghostty.layout(3), [(1, "right"), (2, "right")])
        self.assertEqual(ghostty.layout(4), [(1, "right"), (1, "down"), (2, "down")])
        self.assertEqual(ghostty.layout(5), [(1, "right"), (2, "right"), (1, "down"), (2, "down")])
        for count in range(1, 9):
            self.assertEqual(len(ghostty.layout(count)), count - 1)

    def test_add_to_tab(self):
        self.assertEqual(ghostty.add_ops(1, 3), [(1, "right"), (2, "right"), (3, "down")])
        self.assertEqual(ghostty.add_ops(3, 1), [(1, "down")])

    def test_snapshot_parse(self):
        snap = ghostty.parse_snapshot(json.dumps({"front_window": "w1", "focused": "p1", "panes": [pane(
            "t1", "dash", 2, "p1", "/dev/ttys001")]}))
        self.assertEqual(snap["focused"], "p1")
        self.assertEqual(snap["panes"][0]["tty"], "ttys001")
        self.assertEqual(snap["panes"][0]["tab_index"], 2)
        with self.assertRaisesRegex(RuntimeError, "cannot read the Ghostty snapshot"):
            ghostty.parse_snapshot("")

    def test_two_ghostty_apps(self):
        apps, parents = ghostty.parse_apps(
            "  900     1 Tue Dec 22 16:33:55 2026     /Applications/Ghostty.app/Contents/MacOS/ghostty --title=dev -e /tmp/x.zsh\n"
            "  100     1 Wed Dec 16 12:43:01 2026     /Applications/Ghostty.app/Contents/MacOS/ghostty\n"
            "  110   100 Wed Dec 16 12:43:02 2026     /usr/bin/login -flp me /bin/zsh\n"
            "  120   110 Wed Dec 16 12:43:03 2026     -zsh\n"
            "  910   900 Tue Dec 22 16:33:56 2026     /usr/bin/login -flp me /tmp/x.zsh\n"
            "  500     1 Wed Dec 16 12:00:00 2026     tmux new-session -s work\n"
            "  510   500 Wed Dec 16 12:00:01 2026     grep ghostty\n")
        self.assertEqual([app["pid"] for app in apps], [100, 900])  # oldest first
        self.assertEqual(ghostty.choose_app(apps, parents, 120), 100)
        self.assertEqual(ghostty.choose_app(apps, parents, 910), 900)
        self.assertEqual(ghostty.choose_app(apps, parents, 510), 100)  # inside tmux: the oldest app
        self.assertEqual(ghostty.choose_app([], parents, 120), 0)

    def test_no_new_tab_when_applescript_reaches_another_app(self):
        apps = [{"pid": 100, "command": "ghostty"}, {"pid": 900, "command": "ghostty --title=dev"}]
        answers = {"mine": ["p1", "p2"], "reached": "p9"}
        patches = [
            mock.patch.object(ghostty, "_apps", lambda: (apps, 100)),
            mock.patch.object(ghostty, "snapshot", lambda: {"panes": [{"id": i} for i in answers["mine"]]}),
            mock.patch.object(ghostty, "_osascript", lambda script, *args, **kw: answers["reached"]),
            mock.patch.dict(ghostty._route, clear=True)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        with self.assertRaisesRegex(RuntimeError, "2 Ghostty apps are running.*process 900: ghostty --title=dev"):
            ghostty.open_tab("x", ["cd ~"])
        answers["reached"] = ""  # the app that answers has no terminal: not proof
        with self.assertRaisesRegex(RuntimeError, "2 Ghostty apps"):
            ghostty.focus("p1")
        answers["reached"] = ghostty.FS.join(["p2", "p1"])
        ghostty._check_route()
        self.assertEqual(ghostty._route, {"checked": True})


class Processes(unittest.TestCase):
    def test_parse_and_foreground(self):
        procs = agents.parse_ps(PS)
        self.assertEqual(procs[300]["start"], "Wed Dec 16 01:54:55 2026")
        self.assertEqual(procs[500]["start"], "Wed Dec 6 01:00:00 2026")
        self.assertEqual(agents.foreground(procs, "ttys001")["pid"], 300)
        self.assertEqual(agents.program(procs[100]["command"]), "zsh")
        self.assertEqual(agents.program(procs[500]["command"]), "am")

    def test_live_claude_trusts_only_the_same_process(self):
        procs = agents.parse_ps(PS)
        with tempfile.TemporaryDirectory() as folder:
            def write(pid, session_id, start):
                with open(os.path.join(folder, "%d.json" % pid), "w") as handle:
                    json.dump({"pid": pid, "sessionId": session_id, "name": "n%d" % pid, "cwd": "/w",
                               "kind": "interactive", "status": "idle", "procStart": start}, handle)
            write(300, A, "Wed Dec 16 01:54:55 2026")   # same process
            write(700, B, "Wed Dec 15 09:00:00 2026")   # process ID reused after a restart
            write(500, C, "Wed Dec  6 01:00:00 2026")   # process ID now runs another program
            write(999, C, "Wed Dec 16 01:00:00 2026")   # process is gone
            live = agents.live_claude(procs, folder)
        self.assertEqual([item["id"] for item in live], [A])
        self.assertEqual(live[0]["tty"], "ttys001")
        self.assertEqual(live[0]["flags"], ["--dangerously-skip-permissions", "--chrome"])

    def test_flags(self):
        self.assertEqual(agents.claude_flags("claude -r x --model opus --verbose"),
                         ["--dangerously-skip-permissions", "--model", "opus"])
        self.assertEqual(agents.claude_flags("claude --model=fable --no-chrome"),
                         ["--dangerously-skip-permissions", "--model=fable", "--no-chrome"])

    def test_tmux_worker_titles(self):
        _, panes = agents.parse_tmux("", "s\t0.0\t/dev/ttys1\t/r\tclaude\ns\t1.0\t/dev/ttys2\t/r\ts__cod_2\n"
                                         "s\t1.1\t/dev/ttys3\t/r\tother__cc_1\n"
                                         "s\t0.0\t/dev/ttys4\t/r\ts__user_0\ns\t1.2\t/dev/ttys5\t/r\ts__cc_1_opus\n")
        self.assertEqual([p["worker"] for p in panes], [False, True, False, False, True])


class Transcripts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.realpath(self.tmp.name)
        self.work = os.path.join(self.root, "my.repo")
        os.makedirs(self.work)
        self.projects = os.path.join(self.root, "projects")

    def write(self, session_id, rows, folder=None):
        project = os.path.join(self.projects, agents.slug(folder or self.work))
        os.makedirs(project, exist_ok=True)
        path = os.path.join(project, session_id + ".jsonl")
        with open(path, "w") as handle:
            for row in rows:
                handle.write(json.dumps(row, separators=(",", ":")) + "\n")
        return path

    def test_name_folder_chrome(self):
        path = self.write(A, [
            {"type": "user", "cwd": self.work + "/sub"},
            {"type": "user", "cwd": self.work},
            {"type": "custom-title", "customTitle": "first", "sessionId": A},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "mcp__claude-in-chrome__navigate"}]}},
            {"type": "custom-title", "customTitle": "My Conductor", "sessionId": A}])
        self.assertEqual(agents.read_transcript(path), ("My Conductor", self.work, True))
        plain = self.write(B, [{"type": "user", "cwd": self.work, "text": "mcp__claude-in-chrome__ in prose"}])
        self.assertEqual(agents.read_transcript(plain), ("", self.work, False))

    def test_unslug_finds_a_folder_with_dots_and_dashes(self):
        deep = os.path.join(self.root, "a.b", "c-d")
        os.makedirs(deep)
        os.makedirs(os.path.join(self.root, "a"))
        self.assertEqual(agents.unslug(agents.slug("/a.b/c-d"), self.root), deep)
        self.assertEqual(agents.unslug(agents.slug("/a.b/gone"), self.root), "")

    def test_index_and_cache(self):
        self.write(A, [{"cwd": self.work}, {"type": "custom-title", "customTitle": "one"}])
        cache = os.path.join(self.root, "cache", "sessions.json")
        found = agents.index(self.projects, cache)
        self.assertEqual([(s["id"], s["name"], s["folder"]) for s in found], [(A, "one", self.work)])
        self.assertTrue(os.path.exists(cache))
        self.assertEqual(agents.index(self.projects, cache)[0]["name"], "one")
        self.assertEqual(agents.transcript_path(A, self.projects), found[0]["path"])
        self.assertEqual(agents.transcript_path(B, self.projects), "")
        self.assertEqual(agents.transcript_path("../x", self.projects), "")

    def test_resume_line_quotes(self):
        self.assertEqual(agents.resume_line(A, "/a b", ["--model", "x y"]),
                         "cd '/a b' && claude -r %s --model 'x y'" % A)
        self.assertEqual(agents.resume_line(A, agents.HOME), "cd ~ && claude -r %s --dangerously-skip-permissions" % A)
        self.assertEqual(agents.quote("=name"), "'=name'")
        self.assertEqual(agents.quote("~"), "'~'")
        self.assertEqual(agents.quote("--model=x"), "--model=x")
        self.assertEqual(agents.quote("it's"), "'it'\"'\"'s'")


class LiveState(unittest.TestCase):
    def test_join_by_tty(self):
        live = live_fixture()
        kinds = [[p["what"]["kind"] for p in tab["panes"]] for tab in live["tabs"]]
        self.assertEqual(kinds, [["claude", "plain"], ["plain"], ["tmux"], ["plain"]])
        self.assertEqual(live["tabs"][1]["panes"][0]["what"]["command"], "/usr/local/bin/am --port 8765")
        self.assertEqual(live["tabs"][3]["panes"][0]["what"]["command"], "")  # rwm itself is not saved
        self.assertEqual(live["claude"][A][0]["where"], ("terminal", "dash"))
        self.assertEqual(live["claude"][B][0]["where"], ("tmux", "skills", "swarm"))
        self.assertEqual(live["tmux"]["hidden"]["shown"], "")

    def test_save_lines(self):
        tabs, warnings = rwm.tabs_from_live(live_fixture(), lambda session_id: "/repo")
        self.assertEqual(tabs[0]["panes"][0], {
            "line": "cd /repo && claude -r %s --dangerously-skip-permissions" % A, "note": "one"})
        self.assertEqual(tabs[0]["panes"][1]["line"], "cd /w")
        self.assertEqual(tabs[1]["panes"][0]["line"], "cd /w && /usr/local/bin/am --port 8765")
        line = tabs[2]["panes"][0]["line"]
        # zsh expands a bare =word, so the exact-match target must be quoted.
        self.assertIn("if tmux has-session -t '=skills' 2>/dev/null; then tmux attach -t '=skills'; else "
                      "tmux new-session -s skills -c /repo 'claude -r %s" % B, line)
        self.assertNotIn(C, line)  # the swarm worker is left out
        self.assertEqual(rwm.classify(line), {"kind": "tmux", "session": "skills", "ids": [B]})
        self.assertEqual(tabs[3]["name"], "")
        self.assertEqual(len(warnings), 1)

    def test_open_after_save_starts_nothing(self):
        live = live_fixture()
        tabs, _ = rwm.tabs_from_live(live, lambda session_id: "/repo")
        tabs = rwm.parse_workspace(rwm.format_workspace(tabs[:3]))
        rows = rwm.plan_open(tabs, live, FakeSaved([]))
        self.assertEqual([row["state"] for row in rows], ["running"] * 4)


class SavedWorkspaces(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for target, name, value in ((rwm, "HOME_DIR", self.tmp.name), (rwm, "gather", live_fixture),
                                    (rwm.Saved, "folder", lambda self, session_id: "/repo")):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def rwm(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rwm.main(list(args))
        return out.getvalue()

    def edit(self, text):
        path = rwm.workspace_path("main")
        with open(path, "w") as handle:
            handle.write(text)
        saved = time.mktime((2026, 12, 3, 9, 5, 0, 0, 0, -1))
        os.utime(path, (saved, saved))

    def test_save_keeps_dated_versions_that_open_can_read(self):
        self.rwm("save")
        self.edit("first:\ncd ~\n")
        self.assertIn("rwm open main-2026-12-03a", self.rwm("save"))
        self.edit("second:\ncd ~\n")
        self.assertIn("rwm open main-2026-12-03b", self.rwm("save"))
        self.assertIn("no change", self.rwm("save"))
        self.assertEqual(rwm.read_workspace("main-2026-12-03a"), "first:\ncd ~\n")
        with self.assertRaisesRegex(SystemExit, "Saved: main"):
            rwm.read_workspace("nope")

    def test_list(self):
        self.assertIn("no saved workspace", self.rwm("list"))
        self.rwm("save")
        self.edit("first:\ncd ~\n")
        self.rwm("save")
        self.rwm("save", "client")
        text = self.rwm("list")
        self.assertIn("client", text)
        self.assertIn("dash, util, swarm, w", text)
        self.assertNotIn("main-2026-12-03a", text)
        self.assertIn("Earlier versions: 1.", text)
        self.assertRegex(self.rwm("list", "--all"), r"main-2026-12-03a +2026-12-03 09:05 +1 +1 +first")
        self.assertEqual([item["earlier"] for item in rwm.list_workspaces()], [False, False, True])

    def test_list_shows_a_file_it_cannot_read(self):
        self.edit("a:\n\nb:\ncd ~\n")
        self.assertIn("cannot read: tab 'a' has no pane lines", self.rwm("list"))

    def test_status_names_the_conductor_and_counts_workers(self):
        text = self.rwm("status")
        self.assertIn("skills (1 swarm workers)", text)
        self.assertRegex(text, r"    claude +conductor +idle")
        self.assertNotIn("worker ", text)


class Open(unittest.TestCase):
    SAVED = [{"id": A, "name": "one", "folder": "/w"}, {"id": B, "name": "conductor", "folder": "/repo"},
             {"id": C, "name": "Twin", "folder": "/w"},
             {"id": "eeeeeeee-0000-4000-8000-000000000005", "name": "twin", "folder": "/w"},
             {"id": "ffffffff-0000-4000-8000-000000000006", "name": "Fresh One", "folder": "/a b"}]

    def states(self, text, live=None):
        rows = rwm.plan_open(rwm.parse_workspace(text), live or live_fixture(), FakeSaved(self.SAVED))
        return rows, [row["state"] for row in rows]

    def test_claude_states(self):
        gone = "99999999-0000-4000-8000-000000000009"
        job = "dddddddd-0000-4000-8000-000000000004"
        rows, states = self.states("new:\nclaude -r %s\nclaude -r %s\nclaude -r %s\nclaude -r %s\nclaude -r %s\n"
                                   % (A, B, job, gone, A))
        self.assertEqual(states, ["running", "running", "elsewhere", "unknown", "duplicate"])
        self.assertIn("bg", rows[2]["detail"])

    def test_names(self):
        rows, states = self.states('new:\nclaude -r "Fresh One" --chrome\nclaude -r twin\nclaude -r nobody\n')
        self.assertEqual(states, ["launch", "ambiguous", "unknown"])
        self.assertEqual(rows[0]["line"],
                         "cd '/a b' && claude -r ffffffff-0000-4000-8000-000000000006 --chrome")
        self.assertEqual(rows[0]["note"], "Fresh One")

    def test_detached_tmux(self):
        live = live_fixture()
        live["tmux"]["skills"]["shown"] = ""
        for item in live["claude"][B]:
            item["where"] = ("tmux", "skills", "")
        rows, states = self.states("x:\nclaude -r %s\n" % B, live)
        self.assertEqual(states, ["detached"])
        self.assertIn("tmux attach -t skills", rows[0]["detail"])

    def test_tmux_lines(self):
        self.assertEqual(rwm.classify("tmux attach -t work; exit")["session"], "work")
        line = "if tmux has-session -t '=%s' 2>/dev/null; then tmux attach -t '=%s'; else tmux new-session -s %s 'claude -r %s'; fi"
        rows, states = self.states("a:\n%s\n\nb:\n%s\n\nc:\n%s\n\nd:\n%s\n" % (
            line % ("skills", "skills", "skills", B), line % ("hidden", "hidden", "hidden", C),
            line % ("gone", "gone", "gone", A),
            line % ("new", "new", "new", "ffffffff-0000-4000-8000-000000000006")))
        self.assertEqual(states, ["running", "launch", "elsewhere", "launch"])
        self.assertEqual(rows[3]["ids"], ["ffffffff-0000-4000-8000-000000000006"])

    def test_plain_lines(self):
        _, states = self.states("util:\ncd ~ && am\ncd ~ && htop\n\ndash:\ncd ~\ncd ~ && am\n\nfresh:\ncd ~ && am\n")
        self.assertEqual(states, ["running", "launch", "running", "launch", "launch"])
        _, states = self.states("dash:\ncd ~ && am\n")
        self.assertEqual(states, ["occupied"])

    def test_no_wait_marks_launched(self):
        rows = [{"state": "launch", "ids": [A], "detail": ""}, {"state": "running", "ids": [], "detail": ""}]
        rwm.confirm(rows, 0)
        self.assertEqual([row["state"] for row in rows], ["launched", "running"])

    def test_launch_groups_by_tab(self):
        calls = []

        class Fake:
            @staticmethod
            def add_panes(pane_ids, lines):
                calls.append(("add", pane_ids, lines))
                return {"terminals": ["n1"]}

            @staticmethod
            def open_tab(name, lines, window, new_window):
                calls.append(("tab", name, lines, window, new_window))
                return {"window": "w9", "tab": "t9", "terminals": ["n2"]}

        real, rwm.terminal = rwm.terminal, Fake
        try:
            live = live_fixture()
            rows = rwm.plan_open(rwm.parse_workspace(
                "util:\ncd ~ && am\ncd ~ && htop\n\nfresh:\ncd ~ && am\n\nmore:\ncd ~\n"), live, FakeSaved([]))
            made = rwm.launch(rows, live, new_window=True)
        finally:
            rwm.terminal = real
        self.assertEqual(calls, [("add", ["p3"], ["cd ~ && htop"]),
                                 ("tab", "fresh", ["cd ~ && am"], "w1", True),
                                 ("tab", "more", ["cd ~"], "w9", False)])
        self.assertEqual(made, ["n1", "n2", "n2"])


if __name__ == "__main__":
    unittest.main()
