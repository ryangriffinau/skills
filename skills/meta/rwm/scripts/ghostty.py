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
not always the one the user works in. So every function goes to one Ghostty
process by its process ID: the Ghostty that rwm runs in, or the oldest Ghostty
when rwm runs outside Ghostty or inside tmux.

- snapshot() reads that process with Scripting Bridge.
- open_tab(), add_panes() and focus() send Apple events to that process. The
  four-letter codes in the scripts are from Ghostty.sdef, the scripting
  dictionary inside Ghostty.app.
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

# Apple events to one process. send() returns the result of a command; get()
# returns a property. An object in a result is a reference that the next event
# can use.
_EVENTS = r'''
ObjC.import("Foundation");
var D = $.NSAppleEventDescriptor;
function code(s) {
  return ((s.charCodeAt(0) << 24) | (s.charCodeAt(1) << 16) | (s.charCodeAt(2) << 8) | s.charCodeAt(3)) >>> 0;
}
function text(s) { return D.descriptorWithString(s); }
function str(descriptor) { return ObjC.unwrap(descriptor.stringValue); }
function spec(want, form, key, from) {
  var rec = D.recordDescriptor;
  rec.setDescriptorForKeyword(D.descriptorWithTypeCode(code(want)), code("want"));
  rec.setDescriptorForKeyword(D.descriptorWithEnumCode(code(form)), code("form"));
  rec.setDescriptorForKeyword(key, code("seld"));
  rec.setDescriptorForKeyword(from || D.nullDescriptor, code("from"));
  return rec.coerceToDescriptorType(code("obj "));
}
function prop(name, from) { return spec("prop", "prop", D.descriptorWithTypeCode(code(name)), from); }
function byId(kind, id) { return spec(kind, "ID  ", text(id), null); }
function send(pid, suite, command, params) {
  var event = D.appleEventWithEventClassEventIDTargetDescriptorReturnIDTransactionID(
    code(suite), code(command), D.descriptorWithProcessIdentifier(pid), -1, 0);
  Object.keys(params).forEach(function (key) { event.setParamDescriptorForKeyword(params[key], code(key)); });
  var error = Ref();
  var reply = event.sendEventWithOptionsTimeoutError(3, 30, error);  // 3: wait for the reply
  if (reply.isNil()) throw new Error("no answer from process " + pid + ": " + str(error[0].localizedDescription));
  var number = reply.paramDescriptorForKeyword(code("errn"));
  if (!number.isNil() && number.int32Value !== 0) {
    var message = reply.paramDescriptorForKeyword(code("errs"));
    throw new Error(suite + command + " failed (" + number.int32Value + ") " + (message.isNil() ? "" : str(message)));
  }
  return reply.paramDescriptorForKeyword(code("----"));
}
function get(pid, what) { return send(pid, "core", "getd", {"----": what}); }
'''

# argv: process ID, mode, window id, tab name, seed, then (source number,
# direction, line) triples. Mode "window" or "tab": seed is the first pane's
# line. Mode "add": seed is the id of an existing terminal, and every line goes
# into a new split.
_OPEN = r'''
function run(argv) {
  var pid = Number(argv[0]), mode = argv[1], winId = argv[2], tabName = argv[3], seed = argv[4];
  function config(line) {  // surface configuration: initial input
    var rec = D.recordDescriptor;
    rec.setDescriptorForKeyword(text(line + "\r"), code("GScI"));
    return rec;
  }
  var terms = [], created = [], tabId = "";
  if (mode === "add") {
    terms = [byId("Gtrm", seed)];
  } else {
    var tab;
    if (mode === "window") {
      winId = str(get(pid, prop("ID  ", send(pid, "Ghst", "NWin", {GNwS: config(seed)}))));
      tab = get(pid, prop("GWsT", byId("Gwnd", winId)));  // selected tab
    } else {
      if (!winId) winId = str(get(pid, prop("ID  ", get(pid, prop("GFWn")))));  // front window
      tab = send(pid, "Ghst", "NTab", {GNtW: byId("Gwnd", winId), GNtS: config(seed)});
    }
    tabId = str(get(pid, prop("ID  ", tab)));
    if (tabName) send(pid, "core", "setd", {"----": prop("GTno", tab), data: text(tabName)});  // name override
    created = [str(get(pid, prop("ID  ", get(pid, prop("GTfT", tab)))))];  // focused terminal
    terms = [byId("Gtrm", created[0])];
  }
  for (var i = 5; i + 2 < argv.length; i += 3) {
    var made = send(pid, "Ghst", "Splt", {
      "----": terms[Number(argv[i]) - 1],
      GSpd: D.descriptorWithEnumCode(code(argv[i + 1] === "down" ? "GSdn" : "GSrt")),
      GSpS: config(argv[i + 2])});
    created.push(str(get(pid, prop("ID  ", made))));
    terms.push(byId("Gtrm", created[created.length - 1]));
  }
  send(pid, "Ghst", "PfAc", {"----": text("equalize_splits"), GonT: terms[0]});
  return [winId, tabId].concat(created).join("\x1f");
}
'''

# argv: process ID, terminal id.
_FOCUS = r'''
function run(argv) {
  send(Number(argv[0]), "Ghst", "Fcus", {"----": byId("Gtrm", argv[1])});
}
'''


def _osascript(script, *args):
    try:
        done = subprocess.run(["osascript", "-l", "JavaScript", "-", *args], input=script, text=True,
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


def _app():
    """The process ID, as text, of the Ghostty app that every function goes to."""
    try:
        done = subprocess.run(["ps", "-axo", "pid=,ppid=,lstart=,command="], text=True,
                              capture_output=True, timeout=20, check=False,
                              env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError("cannot list the running processes: %s" % error)
    apps, parents = parse_apps(done.stdout)
    if not apps:
        raise RuntimeError("Ghostty is not running")
    return str(choose_app(apps, parents, os.getpid()))


def parse_snapshot(text):
    try:
        snap = json.loads(text)
    except ValueError as error:
        raise RuntimeError("cannot read the Ghostty snapshot: %s" % error)
    for pane in snap["panes"]:
        pane["tty"] = pane["tty"].replace("/dev/", "")
    return snap


def snapshot():
    return parse_snapshot(_osascript(_SNAPSHOT, _app()))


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
    out = _osascript(_EVENTS + _OPEN, _app(), "window" if new_window else "tab", window, name, lines[0],
                     *_triples(layout(len(lines)), lines[1:])).split(FS)
    return {"window": out[0], "tab": out[1], "terminals": out[2:]}


def add_panes(pane_ids, lines):
    out = _osascript(_EVENTS + _OPEN, _app(), "add", "", "", pane_ids[-1],
                     *_triples(add_ops(len(pane_ids), len(lines)), lines)).split(FS)
    return {"terminals": [t for t in out[2:] if t]}


def focus(pane_id):
    _osascript(_EVENTS + _FOCUS, _app(), pane_id)


if __name__ == "__main__":
    print(json.dumps(snapshot(), indent=2))
