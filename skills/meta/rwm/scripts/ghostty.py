"""Ghostty adapter for rwm (macOS, Ghostty 1.4 or later).

A terminal adapter gives rwm these functions:

    snapshot()                                  -> {"front_window", "focused", "panes": [...]}
    open_tab(name, lines, window, new_window)   -> {"window", "tab", "terminals"}
    add_panes(pane_ids, lines)                  -> {"terminals"}
    focus(pane_id)

Each pane in a snapshot is a dict with the keys window, tab, tab_index,
tab_name, id, tty and cwd. Nothing here closes a pane, stops a program, or
types into a pane that already exists.

More than one Ghostty app can run at one time (an agent can start a second one
from the binary). A script that names "Ghostty" then reaches one of them, and
not always the one the user works in. So:

- snapshot() reads one Ghostty process by its process ID (Scripting Bridge).
  That process is the Ghostty that rwm runs in, or the oldest Ghostty when rwm
  runs outside Ghostty or inside tmux.
- open_tab(), add_panes() and focus() use AppleScript, which goes by name.
  Before the first one, the adapter checks that AppleScript reaches the same
  process, and stops when it does not.
"""
from __future__ import annotations

import json
import os
import subprocess
import time

FS = "\x1f"

# argv: process ID of the Ghostty app to read.
_SNAPSHOT = r'''
ObjC.import("ScriptingBridge");
function text(value) {
  var v = ObjC.unwrap(value);
  return v === undefined || v === null ? "" : String(v);
}
function each(list, fn) {
  var n = list.count;
  for (var i = 0; i < n; i++) fn(list.objectAtIndex(i));
}
function run(argv) {
  var app = $.SBApplication.applicationWithProcessIdentifier(parseInt(argv[0], 10));
  var front = app.valueForKey("frontWindow");
  var snap = {
    front_window: text(front.valueForKey("id")),
    focused: text(front.valueForKey("selectedTab").valueForKey("focusedTerminal").valueForKey("id")),
    panes: []};
  each(app.valueForKey("windows"), function (w) {
    var wid = text(w.valueForKey("id"));
    each(w.valueForKey("tabs"), function (tb) {
      var tid = text(tb.valueForKey("id"));
      var index = Number(text(tb.valueForKey("index")));
      var name = text(tb.valueForKey("nameOverride"));
      each(tb.valueForKey("terminals"), function (t) {
        snap.panes.push({window: wid, tab: tid, tab_index: index, tab_name: name,
                         id: text(t.valueForKey("id")), tty: text(t.valueForKey("tty")),
                         cwd: text(t.valueForKey("workingDirectory"))});
      });
    });
  });
  return JSON.stringify(snap);
}
'''

_TERMINAL_IDS = r'''
on run argv
	set AppleScript's text item delimiters to character id 31
	tell application "Ghostty" to set found to id of every terminal
	return found as text
end run
'''

# argv: mode, window id, tab name, seed, then (source number, direction, line) triples.
# Mode "window" or "tab": seed is the first pane's line. Mode "add": seed is the
# id of an existing terminal, and every line goes into a new split.
_OPEN = r'''
on run argv
	set fs to character id 31
	set mode to item 1 of argv
	set winId to item 2 of argv
	set tabName to item 3 of argv
	set seed to item 4 of argv
	tell application "Ghostty"
		set created to {}
		set tabId to ""
		if mode is "add" then
			set terms to {first terminal whose id is seed}
		else
			if mode is "window" then
				set w to new window with configuration {initial input:seed & return}
				set tb to selected tab of w
			else if winId is "" then
				set w to front window
				set tb to new tab in w with configuration {initial input:seed & return}
			else
				set w to first window whose id is winId
				set tb to new tab in w with configuration {initial input:seed & return}
			end if
			set winId to id of w
			set tabId to id of tb
			if tabName is not "" then set name override of tb to tabName
			set terms to {focused terminal of tb}
			set created to {id of item 1 of terms}
		end if
		set i to 5
		repeat while i + 2 is less than or equal to (count of argv)
			set src to item ((item i of argv) as integer) of terms
			set cfg to {initial input:(item (i + 2) of argv) & return}
			if (item (i + 1) of argv) is "down" then
				set t to split src direction down with configuration cfg
			else
				set t to split src direction right with configuration cfg
			end if
			set end of terms to t
			set end of created to id of t
			set i to i + 3
		end repeat
		perform action "equalize_splits" on (item 1 of terms)
	end tell
	set AppleScript's text item delimiters to fs
	return winId & fs & tabId & fs & (created as text)
end run
'''

_FOCUS = r'''
on run argv
	tell application "Ghostty" to focus (first terminal whose id is (item 1 of argv))
end run
'''


def _osascript(script, *args, language="AppleScript"):
    try:
        done = subprocess.run(["osascript", "-l", language, "-", *args], input=script, text=True,
                              capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError("cannot run osascript (rwm needs macOS and Ghostty): %s" % error)
    if done.returncode != 0:
        raise RuntimeError("Ghostty script failed: " + done.stderr.strip())
    return done.stdout.rstrip("\n")


def parse_apps(text):
    """(Ghostty apps, oldest first, as [{pid, command}], {pid: parent pid}) from
    `ps -axo pid=,ppid=,lstart=,command=` run with LC_ALL=C."""
    apps, parents = [], {}
    for row in text.splitlines():
        cell = row.split(None, 7)
        if len(cell) < 8 or not cell[0].isdigit():
            continue
        parents[int(cell[0])] = int(cell[1])
        if cell[7].split(None, 1)[0].lower().endswith("/contents/macos/ghostty"):
            started = time.mktime(time.strptime(" ".join(cell[2:7]), "%a %b %d %H:%M:%S %Y"))
            apps.append({"pid": int(cell[0]), "command": cell[7], "started": started})
    return sorted(apps, key=lambda app: (app["started"], app["pid"])), parents


def choose_app(apps, parents, pid):
    """The Ghostty app that process `pid` runs in, or the oldest app. 0: none runs."""
    known, seen = {app["pid"] for app in apps}, set()
    while pid not in known and pid in parents and pid not in seen:
        seen.add(pid)
        pid = parents[pid]
    return pid if pid in known else apps[0]["pid"] if apps else 0


def _apps():
    try:
        done = subprocess.run(["ps", "-axo", "pid=,ppid=,lstart=,command="], text=True,
                              capture_output=True, timeout=20, check=False,
                              env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError("cannot list the running processes: %s" % error)
    apps, parents = parse_apps(done.stdout)
    if not apps:
        raise RuntimeError("Ghostty is not running")
    return apps, choose_app(apps, parents, os.getpid())


def parse_snapshot(text):
    try:
        snap = json.loads(text)
    except ValueError as error:
        raise RuntimeError("cannot read the Ghostty snapshot: %s" % error)
    for pane in snap["panes"]:
        pane["tty"] = pane["tty"].replace("/dev/", "")
    return snap


def snapshot():
    return parse_snapshot(_osascript(_SNAPSHOT, str(_apps()[1]), language="JavaScript"))


_route = {}


def _check_route():
    """Stop when AppleScript would act on another Ghostty app than snapshot() reads."""
    if _route:
        return
    apps, pid = _apps()
    if len(apps) > 1:
        mine = {pane["id"] for pane in snapshot()["panes"]}
        reached = {found for found in _osascript(_TERMINAL_IDS).split(FS) if found}
        if not reached or not reached <= mine:
            raise RuntimeError(
                "%d Ghostty apps are running, and AppleScript reaches another one than this one "
                "(process %d). rwm cannot open tabs or panes now. Close the other Ghostty app, then "
                "run the command again. save, status and --dry-run work. Other Ghostty: %s" % (
                    len(apps), pid, "; ".join("process %d: %s" % (app["pid"], app["command"][:100])
                                              for app in apps if app["pid"] != pid)))
    _route["checked"] = True


def layout(count):
    """Splits that make `count` panes: up to 3 side by side, 4 or more in two rows.

    Returns (source pane number, direction) for pane 2 onward. Pane 1 is the
    pane that the new tab starts with.
    """
    cols = count if count <= 3 else (count + 1) // 2
    return ([(n, "right") for n in range(1, cols)]
            + [(n, "down") for n in range(1, count - cols + 1)])


def add_ops(existing, count):
    """Splits that add `count` panes to a tab that has `existing` panes.

    Source 1 is the tab's last pane. Each new pane splits from the pane before it.
    """
    return [(n + 1, "right" if existing + n < 3 else "down") for n in range(count)]


def _triples(ops, lines):
    args = []
    for (source, direction), line in zip(ops, lines):
        args += [str(source), direction, line]
    return args


def open_tab(name, lines, window="", new_window=False):
    _check_route()
    out = _osascript(_OPEN, "window" if new_window else "tab", window, name, lines[0],
                     *_triples(layout(len(lines)), lines[1:])).split(FS)
    return {"window": out[0], "tab": out[1], "terminals": out[2:]}


def add_panes(pane_ids, lines):
    _check_route()
    out = _osascript(_OPEN, "add", "", "", pane_ids[-1],
                     *_triples(add_ops(len(pane_ids), len(lines)), lines)).split(FS)
    return {"terminals": [t for t in out[2:] if t]}


def focus(pane_id):
    _check_route()
    _osascript(_FOCUS, pane_id)


if __name__ == "__main__":
    import json
    print(json.dumps(snapshot(), indent=2))
