"""Find agent sessions for rwm: live Claude Code processes, saved Claude
transcripts, and tmux panes (with ntm swarm workers marked). No terminal code."""
from __future__ import annotations

import glob
import json
import mmap
import os
import re
import shlex
import subprocess

HOME = os.path.expanduser("~")
CLAUDE_HOME = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude")
CACHE = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(HOME, ".cache"),
                     "rwm", "sessions.json")
UUID = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
SHELLS = {"zsh", "bash", "fish", "sh", "nu", "login"}
# Flags every resume line gets, and flags kept when the live process has them.
DEFAULT_FLAGS = shlex.split(os.environ.get("RWM_CLAUDE_FLAGS", "--dangerously-skip-permissions"))
KEPT_FLAGS = ("--dangerously-skip-permissions", "--chrome", "--no-chrome")
KEPT_OPTIONS = ("--model",)
_TITLE = b'"type":"custom-title"'
_CHROME = b'"name":"mcp__claude-in-chrome__'
_CWD = re.compile(rb'"cwd":"((?:[^"\\]|\\.)*)"')
_SAFE = re.compile(r"^[A-Za-z0-9_@%+:,./-][A-Za-z0-9_@%+=:,./-]*$")


def run(args, env=None):
    """Output of a command, or "" when it fails or is not installed."""
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=20,
                              env={**os.environ, **(env or {})})
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout if done.returncode == 0 else ""


def quote(text):
    """Shell text for one word. A word that starts with = or ~ is quoted,
    because zsh expands both."""
    return text if _SAFE.match(text) else "'" + text.replace("'", "'\"'\"'") + "'"


def shpath(path):
    """A folder as shell text, with the home folder written as ~."""
    if path == HOME:
        return "~"
    if path.startswith(HOME + "/") and _SAFE.match(path[len(HOME) + 1:]):
        return "~/" + path[len(HOME) + 1:]
    return quote(path)


# ---------- processes ----------

def parse_ps(text):
    """pid -> {pid, pgid, tpgid, tty, start, command} from
    `ps -axo pid=,pgid=,tpgid=,tty=,lstart=,command=` run with LC_ALL=C TZ=UTC."""
    procs = {}
    for row in text.splitlines():
        cell = row.split(None, 9)
        if len(cell) < 9 or not cell[0].isdigit():
            continue
        procs[int(cell[0])] = {
            "pid": int(cell[0]), "pgid": int(cell[1]), "tpgid": int(cell[2]),
            "tty": cell[3], "start": " ".join(cell[4:9]),
            "command": cell[9] if len(cell) > 9 else ""}
    return procs


def processes():
    return parse_ps(run(["ps", "-axo", "pid=,pgid=,tpgid=,tty=,lstart=,command="],
                        {"LC_ALL": "C", "TZ": "UTC"}))


def program(command):
    """Program name of a command line: "/bin/zsh -l" and "-zsh" both give "zsh"."""
    first = command.split(None, 1)[0] if command.strip() else ""
    return os.path.basename(first).lstrip("-")


def foreground(procs, tty):
    """The process in front on a terminal, or None."""
    for proc in procs.values():
        if proc["tty"] == tty and proc["pid"] == proc["tpgid"]:
            return proc
    return None


# ---------- live Claude sessions ----------

def claude_flags(command):
    """Resume flags for a live Claude process: the default flags, then the kept
    flags that its command line has."""
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    flags = list(DEFAULT_FLAGS)
    for n, word in enumerate(words):
        if word in KEPT_FLAGS and word not in flags:
            flags.append(word)
        elif word in KEPT_OPTIONS and n + 1 < len(words):
            flags += [word, words[n + 1]]
        elif word.split("=", 1)[0] in KEPT_OPTIONS and "=" in word:
            flags.append(word)
    return flags


def resume_ref(command):
    """The session that a Claude command line resumes: the words after -r or
    --resume, up to the next option. "" when it resumes none. The process list
    has no quotes, so a name with spaces comes as more than one word."""
    words = command.split()
    for n, word in enumerate(words):
        if word.startswith("--resume="):
            return word.split("=", 1)[1]
        if word in ("-r", "--resume"):
            rest = words[n + 1:]
            return " ".join(rest[:next((i for i, w in enumerate(rest) if w.startswith("-")), len(rest))])
    return ""


def live_claude(procs, sessions_dir=None):
    """Live Claude sessions: [{id, name, cwd, kind, status, pid, tty, flags, resume}].

    A session file is used only when its process is still the same one: the
    process runs claude and started at the time the file records. Process IDs
    are reused after a restart, so the file alone is not proof.
    """
    live = []
    pattern = os.path.join(sessions_dir or os.path.join(CLAUDE_HOME, "sessions"), "*.json")
    for path in sorted(glob.glob(pattern)):
        try:
            with open(path) as handle:
                meta = json.load(handle)
        except (OSError, ValueError):
            continue
        proc = procs.get(meta.get("pid"))
        # The desktop app runs claude from a path that has spaces, so look at the whole line.
        if not proc or not meta.get("sessionId") or not re.search(r"(^|/)claude(\s|$)", proc["command"]):
            continue
        started = " ".join(str(meta.get("procStart") or "").split())
        if started and started != proc["start"]:
            continue
        live.append({
            "id": meta["sessionId"], "name": meta.get("name") or "",
            "cwd": meta.get("cwd") or "", "kind": meta.get("kind") or "",
            "status": meta.get("status") or "", "pid": proc["pid"],
            "tty": proc["tty"], "flags": claude_flags(proc["command"]),
            "resume": resume_ref(proc["command"])})
    return live


# ---------- tmux and ntm ----------

def parse_tmux(clients_text, panes_text):
    """({client tty: session}, [{session, pane, tty, cwd, title, worker}]).

    ntm titles each pane of a swarm <session>__<type>_<number>. Type "user" is
    the pane the swarm was started from, so it holds the conductor. Each other
    type (cc, cod, ...) is a swarm worker. A pane without such a title is not one.
    """
    clients = {}
    for row in clients_text.splitlines():
        cell = row.split("\t")
        if len(cell) == 2:
            clients[cell[0].replace("/dev/", "")] = cell[1]
    panes = []
    for row in panes_text.splitlines():
        cell = row.split("\t", 4)
        if len(cell) < 5:
            continue
        worker = re.match(re.escape(cell[0]) + r"__(?!user_)[A-Za-z]+_\d+", cell[4]) is not None
        panes.append({"session": cell[0], "pane": cell[1], "tty": cell[2].replace("/dev/", ""),
                      "cwd": cell[3], "title": cell[4], "worker": worker})
    return clients, panes


def tmux_state():
    clients = run(["tmux", "list-clients", "-F", "#{client_tty}\t#{session_name}"])
    panes = run(["tmux", "list-panes", "-a", "-F",
                 "#{session_name}\t#{window_index}.#{pane_index}\t#{pane_tty}"
                 "\t#{pane_current_path}\t#{pane_title}"])
    return parse_tmux(clients, panes)


# ---------- saved Claude transcripts ----------

def slug(path):
    """Claude's project folder name for a working folder."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def unslug(name, base="/"):
    """The real folder for a project folder name, or "" when it is gone."""
    if not name:
        return base
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return ""
    for entry in entries:
        part = "-" + slug(entry)
        rest = name[len(part):]
        if name.startswith(part) and rest[:1] in ("", "-") and os.path.isdir(os.path.join(base, entry)):
            found = unslug(rest, os.path.join(base, entry))
            if found:
                return found
    return ""


def read_transcript(path):
    """(name, folder, chrome) of a transcript. The name is its last custom
    title. The folder is the working folder that matches its project folder.
    chrome is True when the session called a Chrome browser tool."""
    name, seen, chrome = "", [], False
    try:
        with open(path, "rb") as handle:
            if os.fstat(handle.fileno()).st_size == 0:
                return "", "", False
            with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
                chrome = data.find(_CHROME) >= 0
                at = data.rfind(_TITLE)
                if at >= 0:
                    start = data.rfind(b"\n", 0, at) + 1
                    end = data.find(b"\n", at)
                    try:
                        name = json.loads(data[start:end if end >= 0 else len(data)]).get("customTitle") or ""
                    except ValueError:
                        name = ""
                for found in _CWD.finditer(data[:262144]):
                    try:
                        seen.append(json.loads(b'"' + found.group(1) + b'"'))
                    except ValueError:
                        pass
    except (OSError, ValueError):
        return "", "", False
    project = os.path.basename(os.path.dirname(path))
    for folder in seen:
        if slug(folder) == project and os.path.isdir(folder):
            return name, folder, chrome
    return name, unslug(project) or (seen[0] if seen else ""), chrome


def transcript_path(session_id, projects=None):
    """Path of a session's transcript, or "" when it does not exist."""
    if not UUID.match(session_id):
        return ""
    found = glob.glob(os.path.join(projects or os.path.join(CLAUDE_HOME, "projects"),
                                   "*", session_id + ".jsonl"))
    return found[0] if found else ""


def index(projects=None, cache=CACHE):
    """All saved sessions, newest first: [{id, name, folder, chrome, mtime, path}].

    Results are kept in a cache file, and a transcript is read again only when
    its size or change time is different.
    """
    try:
        with open(cache) as handle:
            known = json.load(handle)
    except (OSError, ValueError):
        known = {}
    fresh, sessions = {}, []
    for path in glob.glob(os.path.join(projects or os.path.join(CLAUDE_HOME, "projects"),
                                       "*", "*.jsonl")):
        try:
            stat = os.stat(path)
        except OSError:
            continue
        stamp = [stat.st_mtime_ns, stat.st_size]
        entry = known.get(path)
        if not entry or len(entry) != 5 or entry[:2] != stamp:
            entry = stamp + list(read_transcript(path))
        fresh[path] = entry
        sessions.append({"id": os.path.basename(path)[:-6], "name": entry[2], "folder": entry[3],
                         "chrome": entry[4], "mtime": stat.st_mtime, "path": path})
    if fresh != known:
        try:
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            with open(cache + ".tmp", "w") as handle:
                json.dump(fresh, handle)
            os.replace(cache + ".tmp", cache)
        except OSError:
            pass
    return sorted(sessions, key=lambda item: -item["mtime"])


def resume_line(session_id, folder, flags=None):
    """The shell line that resumes a Claude session in its folder. With no
    session ID, the line starts a new session."""
    words = ["claude"] + (["-r", session_id] if session_id else []) + list(
        DEFAULT_FLAGS if flags is None else flags)
    line = " ".join(quote(word) for word in words)
    return "cd %s && %s" % (shpath(folder), line) if folder else line
