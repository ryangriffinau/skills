"""Ghostty adapter for rwm (macOS, Ghostty 1.4 or later, AppleScript).

A terminal adapter gives rwm these functions:

    snapshot()                                  -> {"front_window", "focused", "panes": [...]}
    open_tab(name, lines, window, new_window)   -> {"window", "tab", "terminals"}
    add_panes(pane_ids, lines)                  -> {"terminals"}
    focus(pane_id)

Each pane in a snapshot is a dict with the keys window, tab, tab_index,
tab_name, id, tty and cwd. Nothing here closes a pane, stops a program, or
types into a pane that already exists.
"""
from __future__ import annotations

import subprocess

FS = "\x1f"

_SNAPSHOT = r'''
on txt(v)
	if v is missing value then return ""
	return v as text
end txt
on run argv
	set fs to character id 31
	tell application "Ghostty"
		set frontWin to ""
		set focusId to ""
		try
			set frontWin to id of front window
			set focusId to id of focused terminal of selected tab of front window
		end try
		set out to "F" & fs & frontWin & fs & focusId & linefeed
		repeat with w in windows
			set wid to id of w
			repeat with tb in tabs of w
				set tid to id of tb
				set tindex to index of tb
				set tname to my txt(name override of tb)
				repeat with t in terminals of tb
					set out to out & "P" & fs & wid & fs & tid & fs & tindex & fs & tname & fs & (id of t) & fs & my txt(tty of t) & fs & my txt(working directory of t) & linefeed
				end repeat
			end repeat
		end repeat
	end tell
	return out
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


def _osascript(script, *args):
    try:
        done = subprocess.run(["osascript", "-", *args], input=script, text=True,
                              capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError("cannot run osascript (rwm needs macOS and Ghostty): %s" % error)
    if done.returncode != 0:
        raise RuntimeError("Ghostty AppleScript failed: " + done.stderr.strip())
    return done.stdout.rstrip("\n")


def parse_snapshot(text):
    snap = {"front_window": "", "focused": "", "panes": []}
    for row in text.split("\n"):
        cell = row.split(FS)
        if cell[0] == "F" and len(cell) >= 3:
            snap["front_window"], snap["focused"] = cell[1], cell[2]
        elif cell[0] == "P" and len(cell) >= 8:
            snap["panes"].append({
                "window": cell[1], "tab": cell[2], "tab_index": int(cell[3] or 0),
                "tab_name": cell[4], "id": cell[5],
                "tty": cell[6].replace("/dev/", ""), "cwd": cell[7]})
    return snap


def snapshot():
    return parse_snapshot(_osascript(_SNAPSHOT))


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
    out = _osascript(_OPEN, "window" if new_window else "tab", window, name, lines[0],
                     *_triples(layout(len(lines)), lines[1:])).split(FS)
    return {"window": out[0], "tab": out[1], "terminals": out[2:]}


def add_panes(pane_ids, lines):
    out = _osascript(_OPEN, "add", "", "", pane_ids[-1],
                     *_triples(add_ops(len(pane_ids), len(lines)), lines)).split(FS)
    return {"terminals": [t for t in out[2:] if t]}


def focus(pane_id):
    _osascript(_FOCUS, pane_id)


if __name__ == "__main__":
    import json
    print(json.dumps(snapshot(), indent=2))
