#!/usr/bin/env python3
"""rwm: save and open terminal workspaces (tabs, panes and the sessions in them).

    rwm list [--all] [--json]
    rwm save [name] [--dry-run] [--force]
    rwm remove name [name ...] [--yes]
    rwm open [name | file | -] [--dry-run] [--new-window] [--no-wait]
    rwm status [--json]
    rwm sessions [words ...] [--all] [--json]

This file holds the workspace file format and the decisions. agents.py finds
sessions. ghostty.py is the terminal adapter: rwm calls only its snapshot,
open_tab, add_panes and focus functions.
"""
from __future__ import annotations

import argparse
import datetime
import fcntl
import glob
import json
import os
import re
import shutil
import string
import sys
import time

sys.dont_write_bytecode = True  # keep the installed skill folder free of cache files

import agents  # noqa: E402
import ghostty as terminal  # noqa: E402

HOME_DIR = os.environ.get("RWM_HOME") or os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.join(agents.HOME, ".config"), "rwm")
TRASH = os.path.join(agents.HOME, ".Trash")
TAB = re.compile(r"^([A-Za-z0-9][A-Za-z0-9 ._+-]*):$")
RESUME = re.compile(r"""\bclaude\s+(?:[^;&|]*?\s)?(?:-r|--resume)\s+("[^"]*"|'[^']*'|[^\s;&|'"-][^\s;&|'"]*)""")
TMUX = re.compile(r"""\btmux\s+(?:new-session|new|attach-session|attach|has-session)\b[^;&|]*?\s-[st]\s+['"]?=?([^\s;&|'"]+)""")
CD = re.compile(r"""^\s*cd\s+("[^"]*"|'[^']*'|[^\s;&]+)\s*(?:&&\s*|;\s*|$)""")
ATTENTION = ("elsewhere", "detached", "unknown", "ambiguous", "occupied", "unconfirmed")


# ---------- workspace file ----------

def parse_workspace(text):
    """[{name, panes: [{line, note}]}] from workspace text. One block is one tab."""
    tabs, tab, note = [], None, ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            tab, note = None, ""
            continue
        if tab is None:
            tab = {"name": "", "panes": []}
            tabs.append(tab)
            found = TAB.match(line)
            if found:
                tab["name"] = found.group(1)
                continue
        if line.startswith("#"):
            note = line.lstrip("# ").strip()
            continue
        tab["panes"].append({"line": line, "note": note})
        note = ""
    names = [tab["name"] for tab in tabs if tab["name"]]
    for name in names:
        if names.count(name) > 1:
            raise ValueError("two tabs have the name %r" % name)
    for tab in tabs:
        if not tab["panes"]:
            raise ValueError("tab %r has no pane lines" % tab["name"])
    return tabs


def format_workspace(tabs):
    blocks = []
    for tab in tabs:
        rows = [tab["name"] + ":"] if tab["name"] else []
        for pane in tab["panes"]:
            if pane.get("note"):
                rows.append("# " + " ".join(pane["note"].split()))
            rows.append(pane["line"])
        blocks.append("\n".join(rows))
    return "\n\n".join(blocks) + "\n"


def unquote(text):
    return text[1:-1] if text[:1] in "\"'" and text[-1:] == text[:1] else text


def classify(line):
    """What a pane line starts: a tmux session, a Claude session, or a plain command."""
    refs = [unquote(ref) for ref in RESUME.findall(line)]
    found = TMUX.search(line)
    if found:
        return {"kind": "tmux", "session": found.group(1),
                "ids": [ref for ref in refs if agents.UUID.match(ref)]}
    if refs:
        return {"kind": "claude", "ref": refs[0]}
    command = CD.sub("", line, count=1).strip()
    return {"kind": "plain", "program": agents.program(command)}


def tab_title(tab):
    """A tab's name. A tab with no name gets the folder name of its first pane."""
    if tab["name"]:
        return tab["name"]
    found = CD.match(tab["panes"][0]["line"])
    folder = os.path.expanduser(unquote(found.group(1))) if found else ""
    return os.path.basename(folder.rstrip("/"))


# ---------- live state ----------

def build_live(snap, procs, claude, clients, tmux_panes, own_pgid=-1):
    """Join the terminal snapshot to processes, Claude sessions and tmux by TTY."""
    pane_tab = {}
    tabs = []
    for pane in snap["panes"]:
        if not tabs or tabs[-1]["tab"] != pane["tab"]:
            tabs.append({"tab": pane["tab"], "window": pane["window"], "panes": [],
                         "name": pane["tab_name"],
                         "label": pane["tab_name"] or "tab %d" % pane["tab_index"]})
        tabs[-1]["panes"].append(pane)
        pane_tab[pane["tty"]] = tabs[-1]["label"]
    tmux = {}
    for pane in tmux_panes:
        tmux.setdefault(pane["session"], {"shown": "", "panes": []})["panes"].append(pane)
    for tty, session in clients.items():
        if tty in pane_tab and session in tmux:
            tmux[session]["shown"] = pane_tab[tty]
    tmux_tty = {pane["tty"]: pane["session"] for pane in tmux_panes}
    by_tty, by_id = {}, {}
    for run in claude:
        if run["tty"] in pane_tab:
            run["where"] = ("terminal", pane_tab[run["tty"]])
        elif run["tty"] in tmux_tty:
            run["where"] = ("tmux", tmux_tty[run["tty"]], tmux[tmux_tty[run["tty"]]]["shown"])
        else:
            run["where"] = ("elsewhere",)
        by_tty[run["tty"]] = run
        by_id.setdefault(run["id"], []).append(run)
    for tab in tabs:
        for pane in tab["panes"]:
            front = agents.foreground(procs, pane["tty"])
            if pane["tty"] in clients:
                pane["what"] = {"kind": "tmux", "session": clients[pane["tty"]]}
            elif pane["tty"] in by_tty:
                pane["what"] = {"kind": "claude", "run": by_tty[pane["tty"]]}
            elif (not front or front["pgid"] == own_pgid
                  or agents.program(front["command"]) in agents.SHELLS):
                pane["what"] = {"kind": "plain", "command": ""}
            else:
                pane["what"] = {"kind": "plain", "command": front["command"]}
    return {"tabs": tabs, "claude": by_id, "claude_tty": by_tty, "tmux": tmux,
            "front_window": snap["front_window"], "focused": snap["focused"]}


def gather():
    procs = agents.processes()
    clients, tmux_panes = agents.tmux_state()
    return build_live(terminal.snapshot(), procs, agents.live_claude(procs),
                      clients, tmux_panes, os.getpgrp())


class Saved:
    """Saved Claude sessions. The full index is read only when a name is needed."""

    def __init__(self):
        self._all = None

    def all(self):
        if self._all is None:
            self._all = agents.index()
        return self._all

    def named(self, name):
        return [item for item in self.all() if item["name"].lower() == name.lower()]

    def exists(self, session_id):
        return bool(agents.transcript_path(session_id))

    def folder(self, session_id):
        path = agents.transcript_path(session_id)
        return agents.read_transcript(path)[1] if path else ""


# ---------- save ----------

def tmux_line(session, panes, claude_tty, folder_of, ref):
    """One line that attaches to a tmux session, or makes it again with its
    Claude panes when it is gone. ntm swarm worker panes are left out."""
    kept, names = [], []
    for pane in panes:
        run = None if pane["worker"] else claude_tty.get(pane["tty"])
        if run:
            folder = folder_of(run["id"]) or run["cwd"] or pane["cwd"]
            command = agents.resume_line(ref(run), "", run["flags"]) + '; exec "$SHELL" -l'
            kept.append("-c %s %s" % (agents.shpath(folder), agents.quote(command)))
            names.append(run["name"] or run["id"])
    folder = panes[0]["cwd"] if panes else agents.HOME
    target = agents.quote("=" + session)  # = makes tmux match the whole name
    create = "tmux new-session -s %s %s" % (
        agents.quote(session), kept[0] if kept else "-c " + agents.shpath(folder))
    for more in kept[1:]:
        create += " \\; split-window -h " + more
    line = "cd %s && if tmux has-session -t %s 2>/dev/null; then tmux attach -t %s; else %s; fi" % (
        agents.shpath(folder), target, target, create)
    return line, "tmux %s%s" % (session, ": " + ", ".join(names) if names else "")


def tabs_from_live(live, folder_of, exists=lambda session_id: True):
    """Workspace tabs for what is open now, and warnings for the user.

    A session is saved by its ID when the ID has a transcript. How long the
    session was idle makes no difference. An ID with no transcript (no prompt
    was sent yet) cannot be resumed: its line resumes the session that the
    process was started with, or starts a new session when there was none.
    """
    tabs, warnings, used = [], [], set()

    def ref(run):
        if exists(run["id"]):
            return run["id"]
        start = run.get("resume", "")
        warnings.append("Claude session %r has no history under its ID. Its line %s." % (
            run["name"] or run["id"],
            "resumes %r, the session its process was started with" % start if start
            else "starts a new session"))
        return start

    for tab in live["tabs"]:
        name = re.sub(r"[^A-Za-z0-9 ._+-]", "-", tab["name"]).strip(" -")
        if not name:
            warnings.append("%s has no name. Name the tab in the terminal, or add a 'name:' line."
                            % tab["label"])
        while name and name in used:
            name += "-2"
            warnings.append("two tabs have the same name; one is saved as %r" % name)
        used.add(name)
        panes = []
        for pane in tab["panes"]:
            what = pane["what"]
            if what["kind"] == "tmux":
                line, note = tmux_line(what["session"], live["tmux"].get(what["session"], {}).get("panes", []),
                                       live["claude_tty"], folder_of, ref)
            elif what["kind"] == "claude":
                run = what["run"]
                line = agents.resume_line(ref(run), folder_of(run["id"]) or run["cwd"] or pane["cwd"],
                                          run["flags"])
                note = run["name"]
            else:
                line = "cd " + agents.shpath(pane["cwd"] or agents.HOME)
                line += " && " + what["command"] if what["command"] else ""
                note = ""
            panes.append({"line": line, "note": note})
        tabs.append({"name": name, "panes": panes})
    return tabs, warnings


def workspace_path(name):
    if os.sep in name or name.endswith(".txt"):
        return os.path.expanduser(name)
    return os.path.join(HOME_DIR, name + ".txt")


def history_path(name):
    return os.path.join(HOME_DIR, "history", name + ".txt")


def next_version(path):
    """A free history path for a workspace file, named for the day the file was
    saved: main-2026-12-16a, then main-2026-12-16b."""
    name = os.path.splitext(os.path.basename(path))[0]
    day = time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(path)))
    letters = string.ascii_lowercase
    for end in list(letters) + [a + b for a in letters for b in letters]:
        kept = history_path("%s-%s%s" % (name, day, end))
        if not os.path.exists(kept):
            return kept
    raise RuntimeError("no free version name for %s on %s" % (name, day))


def read_text(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


# ---------- text output ----------

def short(text, size=48):
    text = " ".join(text.split())
    return text if len(text) <= size else text[:size - 1].rstrip() + "…"


def when(stamp):
    """A time as "today 17:41", "yesterday 09:10" or "2026-12-03 17:41"."""
    then, now = time.localtime(stamp), time.localtime()
    days = datetime.date(*now[:3]).toordinal() - datetime.date(*then[:3]).toordinal()
    day = {0: "today", 1: "yesterday"}.get(days) or time.strftime("%Y-%m-%d", then)
    return day + time.strftime(" %H:%M", then)


def place(path):
    """The last part of a folder path, with the home folder as ~."""
    return "~" if path == agents.HOME else os.path.basename(path.rstrip("/")) or path


def table(rows):
    """Print rows of cells in aligned columns. A row that is a string is a heading."""
    cells = [row for row in rows if not isinstance(row, str)]
    widths = [max(len(cell) for cell in column) for column in zip(*cells)]
    for row in rows:
        print(row if isinstance(row, str) else
              "  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())


def list_workspaces():
    """Saved workspaces, newest first, then their earlier versions, newest first."""
    found = []
    for earlier, pattern in ((False, os.path.join(HOME_DIR, "*.txt")), (True, history_path("*"))):
        for path in glob.glob(pattern):
            item = {"name": os.path.basename(path)[:-4], "saved": os.path.getmtime(path), "path": path,
                    "earlier": earlier, "tabs": [], "panes": 0, "error": ""}
            try:
                tabs = parse_workspace(read_text(path))
                item["tabs"] = [tab_title(tab) for tab in tabs]
                item["panes"] = sum(len(tab["panes"]) for tab in tabs)
            except (OSError, ValueError) as error:
                item["error"] = str(error)
            found.append(item)
    return sorted(found, key=lambda item: (item["earlier"], -item["saved"]))


def cmd_list(args):
    found = list_workspaces()
    earlier = sum(item["earlier"] for item in found)
    if args.json:
        json.dump(found, sys.stdout, indent=2)
        print()
        return 0
    if not found:
        print("no saved workspace. Save the open tabs: rwm save [name]")
        return 0
    rows = [("NAME", "SAVED", "TABS", "PANES", "TAB NAMES")]
    for item in found:
        if args.all or not item["earlier"]:
            rows.append((item["name"], when(item["saved"]), str(len(item["tabs"])), str(item["panes"]),
                         "cannot read: " + item["error"] if item["error"] else short(", ".join(item["tabs"]), 80)))
    table(rows)
    print("\nOpen one: rwm open <name>")
    if earlier and not args.all:
        print("Earlier versions: %d. See them: rwm list --all" % earlier)
    return 0


def started(tabs):
    """(Claude session IDs, tmux session names) that the lines of a workspace start."""
    ids, sessions = set(), set()
    for tab in tabs:
        for pane in tab["panes"]:
            info = classify(pane["line"])
            if info["kind"] == "tmux":
                sessions.add(info["session"])
                ids.update(info["ids"])
            elif info["kind"] == "claude":
                ids.add(info["ref"])
    return ids, sessions


def still_running(before, tabs, live):
    """Names of the sessions that the saved workspace has, that run now, and
    that the new layout does not have. A tab that the user closed is not in
    this list, because its sessions ended. A session in this list runs where
    rwm does not see it: another terminal app or window, a detached tmux
    session, or a background job."""
    (old_ids, old_tmux), (ids, tmux) = started(before), started(tabs)
    names = [live["claude"][i][0]["name"] or i for i in sorted(old_ids - ids) if i in live["claude"]]
    return names + ["tmux " + name for name in sorted(old_tmux - tmux) if name in live["tmux"]]


def cmd_save(args):
    saved, live = Saved(), gather()
    tabs, warnings = tabs_from_live(live, saved.folder, saved.exists)
    if not tabs:
        sys.exit("rwm: the terminal has no open tabs; nothing saved")
    text = format_workspace(tabs)
    for warning in warnings:
        print("warning: " + warning, file=sys.stderr)
    path = workspace_path(args.name)
    old = read_text(path) if os.path.exists(path) else None
    try:
        before = parse_workspace(old or "")
    except ValueError:
        before = []
    now, was = [tab_title(tab) for tab in tabs], [tab_title(tab) for tab in before]
    for label, names in (("tabs added", [name for name in now if name not in was]),
                         ("tabs removed", [name for name in was if name not in now])):
        if before and names:
            print("%s: %s" % (label, ", ".join(names)), file=sys.stderr)
    lost = [] if args.force else still_running(before, tabs, live)
    stop = "these sessions of workspace %s run now, but they are not in the %d tabs that rwm reads: %s. " \
           "Find them: rwm status. To save without them: rwm save %s --force" % (
               args.name, len(tabs), ", ".join(short(name, 30) for name in lost), agents.quote(args.name))
    if args.dry_run:
        if lost:
            print("warning: save would stop: " + stop, file=sys.stderr)
        sys.stdout.write(text)
        return 0
    if lost:
        sys.exit("rwm: not saved: " + stop)
    panes = sum(len(tab["panes"]) for tab in tabs)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if old == text:
        print("no change: " + path)
        return 0
    if old is not None:
        kept = next_version(path)
        os.makedirs(os.path.dirname(kept), exist_ok=True)
        shutil.copy2(path, kept)
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(path + ".tmp", path)
    print("saved %d tabs, %d panes: %s" % (len(tabs), panes, path))
    print("open it again: rwm open" + ("" if args.name == "main" else " " + agents.quote(args.name)))
    if old is not None:
        print("the version before it: rwm open " + agents.quote(os.path.basename(kept)[:-4]))
    return 0


# ---------- remove ----------

def trash(path):
    """Move a file to the Trash, so the user can get it back."""
    if not os.path.isdir(TRASH):
        raise RuntimeError("no Trash folder at %s; nothing removed" % TRASH)
    target = os.path.join(TRASH, os.path.basename(path))
    if os.path.exists(target):
        target = "%s %s.txt" % (target[:-4], time.strftime("%Y-%m-%d %H.%M.%S"))
    shutil.move(path, target)


def cmd_remove(args):
    """Earlier versions are removed when asked. A current workspace needs --yes."""
    found = []
    for name in args.names:
        current = os.path.join(HOME_DIR, name + ".txt")
        path = current if os.path.exists(current) else history_path(name)
        if os.sep in name or not os.path.exists(path):
            sys.exit("rwm: nothing removed: no workspace or earlier version has the name %r. "
                     "See: rwm list --all" % name)
        found.append((name, path, path == current))
    held = [name for name, _, current in found if current and not args.yes]
    if held:
        print("rwm: nothing removed: %s is a current workspace, not an earlier version. "
              "To remove a current workspace, the user must approve. Then add --yes."
              % ", ".join(held), file=sys.stderr)
        return 3
    for name, path, current in found:
        trash(path)
        print("removed %s %s: moved to the Trash" % ("workspace" if current else "earlier version", name))
    return 0


# ---------- open ----------

def claude_state(session_id, live):
    """(state, detail) for a Claude session that is live, or ("launch", "")."""
    runs = live["claude"].get(session_id, [])
    for run in runs:
        if run["where"][0] == "terminal":
            return "running", "in tab " + run["where"][1]
    for run in runs:
        if run["where"][0] == "tmux":
            if run["where"][2]:
                return "running", "in tmux %s, tab %s" % (run["where"][1], run["where"][2])
            return "detached", "in tmux %s, not shown. Use: tmux attach -t %s" % (
                run["where"][1], agents.quote(run["where"][1]))
    for run in runs:
        return "elsewhere", "live outside the terminal: %s, %s, pid %d" % (
            run["kind"] or "process", run["status"] or "state unknown", run["pid"])
    return "launch", ""


def plan_open(tabs, live, saved):
    """One row for each pane line: {tab, line, note, state, detail, ids}.

    State "launch" means the line is not live and rwm will start it. Every
    other state leaves the terminal as it is.
    """
    rows, seen = [], set()
    for tab in tabs:
        title = tab_title(tab)
        live_tab = next((t for t in live["tabs"] if title and t["name"] == title), None)
        free = [p["what"]["command"] for p in live_tab["panes"]
                if p["what"]["kind"] == "plain"] if live_tab else []
        # Live Claude sessions with no transcript: save wrote each one as a plain claude line.
        fresh = [p for p in live_tab["panes"] if p["what"]["kind"] == "claude"
                 and not saved.exists(p["what"]["run"]["id"])] if live_tab else []
        plain = []
        for pane in tab["panes"]:
            info = classify(pane["line"])
            row = {"tab": title, "live_tab": live_tab, "line": pane["line"], "note": pane["note"],
                   "state": "launch", "detail": "", "ids": []}
            rows.append(row)
            if info["kind"] == "plain":
                row["program"] = info["program"]
                plain.append(row)
                continue
            if info["kind"] == "tmux":
                keys = ["tmux:" + info["session"]] + ["claude:" + i for i in info["ids"]]
                session = live["tmux"].get(info["session"])
                if session and session["shown"]:
                    row["state"], row["detail"] = "running", "tmux session shown in tab " + session["shown"]
                elif session:
                    row["detail"] = "attaches to the tmux session"
                else:
                    row["ids"] = info["ids"]
                    for session_id in info["ids"]:
                        state, detail = claude_state(session_id, live)
                        if state != "launch":
                            row["state"], row["detail"] = "elsewhere", "%s is %s" % (session_id, detail)
                        elif not saved.exists(session_id):
                            row["state"], row["detail"] = "unknown", "no transcript for " + session_id
            else:
                ref = info["ref"]
                same = next((p for p in fresh if p["what"]["run"].get("resume") == ref), None)
                if same:  # started from this session, and no prompt was sent after that
                    fresh.remove(same)
                    row["state"], row["detail"] = "running", "in tab " + title
                    continue
                if not agents.UUID.match(ref):
                    matches = saved.named(ref)
                    if len(matches) != 1:
                        row["state"] = "ambiguous" if matches else "unknown"
                        row["detail"] = ("no session has the name %r" % ref if not matches else
                                         "%d sessions have this name: %s" % (
                                             len(matches), ", ".join(m["id"] for m in matches)))
                        continue
                    row["note"] = row["note"] or ref
                    ref = matches[0]["id"]
                    row["line"] = RESUME.sub(lambda m: m.group(0)[:m.start(1) - m.start(0)] + ref,
                                             row["line"], count=1)
                    if not CD.match(row["line"]) and matches[0]["folder"]:
                        row["line"] = "cd %s && %s" % (agents.shpath(matches[0]["folder"]), row["line"])
                keys, row["ids"] = ["claude:" + ref], [ref]
                row["state"], row["detail"] = claude_state(ref, live)
                if row["state"] == "launch" and not saved.exists(ref):
                    row["state"], row["detail"] = "unknown", "no transcript for this session ID"
            if any(key in seen for key in keys):
                row["state"], row["detail"] = "duplicate", "listed more than once; started once"
            seen.update(keys)
        # Plain lines: match by program in the same tab, then by pane count.
        for row in plain:
            match = next((c for c in free if agents.program(c) == row["program"]), None)
            if match is not None:
                free.remove(match)
            elif row["program"] == "claude" and fresh:
                fresh.pop()
            else:
                continue
            row["state"], row["detail"] = "running", "in tab " + row["tab"]
        for row in plain:
            if row["state"] == "launch" and free:
                other = agents.program(free.pop(0)) or "a shell"
                row["state"] = "occupied"
                row["detail"] = "tab %s has a pane that runs %s; not started again" % (row["tab"], other)
    return rows


def launch(rows, live, new_window):
    """Start every row in state "launch". Returns the ids of the new panes."""
    window, made, by_tab = live["front_window"], [], {}
    for row in rows:
        if row["state"] == "launch":
            by_tab.setdefault(row["tab"], []).append(row)
    for title, group in by_tab.items():
        lines = [row["line"] for row in group]
        live_tab = group[0]["live_tab"]
        if live_tab:
            made += terminal.add_panes([pane["id"] for pane in live_tab["panes"]], lines)["terminals"]
        else:
            done = terminal.open_tab(title, lines, window, new_window or not window)
            window, new_window = done["window"], False
            made += done["terminals"]
    return made


def confirm(rows, seconds):
    """Wait until every launched Claude session is live. 0 seconds: do not check."""
    waiting = {i for row in rows if row["state"] == "launch" for i in row["ids"]} if seconds else set()
    end = time.time() + seconds
    while waiting and time.time() < end:
        time.sleep(1)
        waiting -= {run["id"] for run in agents.live_claude(agents.processes())}
    for row in rows:
        if row["state"] == "launch":
            late = [i for i in row["ids"] if i in waiting]
            row["state"] = "unconfirmed" if late else "launched"
            row["detail"] = "not live after %d seconds; look at the pane" % seconds if late else row["detail"]


def report(rows):
    tab, lines = None, []
    for row in rows:
        if row["tab"] != tab:
            tab = row["tab"]
            lines.append(tab or "(tab with no name)")
        here = row["state"] == "running" and row["detail"].endswith("tab " + row["tab"])
        lines.append(("  " + row["state"], short(row["note"] or row["line"]), "" if here else row["detail"]))
    table(lines)
    count = {}
    for row in rows:
        count[row["state"]] = count.get(row["state"], 0) + 1
    print("\n" + ", ".join("%d %s" % (n, state) for state, n in sorted(count.items())))


def read_workspace(name):
    if name == "-":
        return sys.stdin.read()
    path = workspace_path(name)
    if not os.path.exists(path):
        path = history_path(name)
    if not os.path.exists(path):
        names = ", ".join(item["name"] for item in list_workspaces() if not item["earlier"])
        sys.exit("rwm: no workspace has the name %r. Saved: %s" % (name, names or "none"))
    return read_text(path)


def cmd_open(args):
    try:
        tabs = parse_workspace(read_workspace(args.name))
    except ValueError as error:
        sys.exit("rwm: " + str(error))
    os.makedirs(HOME_DIR, exist_ok=True)
    with open(os.path.join(HOME_DIR, ".lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            sys.exit("rwm: another 'rwm open' is running. Try again when it ends.")
        live = gather()
        rows = plan_open(tabs, live, Saved())
        if not args.dry_run and any(row["state"] == "launch" for row in rows):
            launch(rows, live, args.new_window)
            confirm(rows, 0 if args.no_wait else 30)
            if live["focused"] and not args.new_window:
                terminal.focus(live["focused"])
    report(rows)
    return 3 if any(row["state"] in ATTENTION for row in rows) else 0


# ---------- status and sessions ----------

def cmd_status(args):
    live = gather()
    if args.json:
        json.dump({"tabs": live["tabs"], "tmux": live["tmux"],
                   "claude": [run for runs in live["claude"].values() for run in runs]},
                  sys.stdout, indent=2)
        print()
        return 0
    rows = []

    def claude_row(run, where, indent="  "):
        rows.append((indent + "claude", short(run["name"] or "(no name)"), run["status"], where))

    def tmux_rows(name, state):
        panes = live["tmux"].get(name, {}).get("panes", [])
        workers = sum(pane["worker"] for pane in panes)
        rows.append(("  tmux", name + (" (%d swarm workers)" % workers if workers else ""), state,
                     place(panes[0]["cwd"]) if panes else ""))
        for pane in panes:
            if not pane["worker"] and pane["tty"] in live["claude_tty"]:
                claude_row(live["claude_tty"][pane["tty"]], place(pane["cwd"]), "    ")

    for tab in live["tabs"]:
        rows.append(tab["label"])
        for pane in tab["panes"]:
            what = pane["what"]
            if what["kind"] == "claude":
                claude_row(what["run"], place(what["run"]["cwd"]))
            elif what["kind"] == "tmux":
                tmux_rows(what["session"], "")
            else:
                rows.append(("  program" if what["command"] else "  shell", short(what["command"]), "",
                             place(pane["cwd"])))
    away = [run for runs in live["claude"].values() for run in runs if run["where"][0] == "elsewhere"]
    hidden = [name for name, session in live["tmux"].items() if not session["shown"]]
    if away or hidden:
        rows.append("not in a terminal pane")
    for run in away:
        claude_row(run, "%s, pid %d" % (run["kind"] or "process", run["pid"]))
    for name in hidden:
        tmux_rows(name, "detached")
    table(rows)
    return 0


def cmd_sessions(args):
    live = {run["id"]: run for run in agents.live_claude(agents.processes())}
    words = [word.lower() for word in args.words]
    found = []
    for item in Saved().all():
        run = live.get(item["id"])
        name = item["name"] or (run["name"] if run else "")
        text = " ".join([name, item["id"], item["folder"]]).lower()
        if all(word in text for word in words):
            flags = run["flags"] if run else agents.DEFAULT_FLAGS + ["--chrome"] * item["chrome"]
            found.append({"id": item["id"], "name": name, "folder": item["folder"], "mtime": item["mtime"],
                          "last_used": time.strftime("%Y-%m-%d %H:%M", time.localtime(item["mtime"])),
                          "live": "%s %s" % (run["kind"], run["status"]) if run else "",
                          "line": agents.resume_line(item["id"], item["folder"], flags)})
    if not args.all:
        found = found[:15]
    if args.json:
        json.dump(found, sys.stdout, indent=2)
        print()
        return 0
    if not found:
        print("no saved session matches: " + " ".join(args.words))
        return 0
    table([("LAST USED", "", "NAME", "FOLDER", "ID")] + [
        (when(item["mtime"]), "live" if item["live"] else "", short(item["name"] or "(no name)"),
         place(item["folder"]), item["id"][:8]) for item in found])
    print("\n" + (found[0]["line"] if len(found) == 1 else "Get the resume line for one: rwm sessions <id>"))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rwm", description="Save and open terminal workspaces.")
    commands = parser.add_subparsers(dest="command", required=True)
    lister = commands.add_parser("list", help="show the saved workspaces")
    lister.add_argument("--all", action="store_true", help="show earlier versions too")
    lister.add_argument("--json", action="store_true")
    lister.set_defaults(run=cmd_list)
    save = commands.add_parser("save", help="write the open tabs and sessions to a workspace file")
    save.add_argument("name", nargs="?", default="main")
    save.add_argument("--dry-run", action="store_true", help="print the workspace; write nothing")
    save.add_argument("--force", action="store_true",
                      help="save also when sessions of the saved workspace run now and are not in the layout")
    save.set_defaults(run=cmd_save)
    remove = commands.add_parser("remove", help="move a workspace or an earlier version to the Trash")
    remove.add_argument("names", nargs="+", help="names from: rwm list --all")
    remove.add_argument("--yes", action="store_true",
                        help="also remove a current workspace; the user must approve first")
    remove.set_defaults(run=cmd_remove)
    opener = commands.add_parser("open", help="open the tabs and sessions that are not open")
    opener.add_argument("name", nargs="?", default="main", help="workspace name, file, or - for stdin")
    opener.add_argument("--dry-run", action="store_true", help="show the result for each pane; start nothing")
    opener.add_argument("--new-window", action="store_true", help="put new tabs in a new window")
    opener.add_argument("--no-wait", action="store_true", help="do not wait for sessions to start")
    opener.set_defaults(run=cmd_open)
    status = commands.add_parser("status", help="show open tabs, panes and sessions")
    status.add_argument("--json", action="store_true")
    status.set_defaults(run=cmd_status)
    sessions = commands.add_parser("sessions", help="search saved Claude sessions")
    sessions.add_argument("words", nargs="*")
    sessions.add_argument("--all", action="store_true", help="show every match, not the newest 15")
    sessions.add_argument("--json", action="store_true")
    sessions.set_defaults(run=cmd_sessions)
    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except RuntimeError as error:
        sys.exit("rwm: " + str(error))


if __name__ == "__main__":
    sys.exit(main())
