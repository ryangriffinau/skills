# rwm (Ryan Workspace Manager): plan

Status: reviewed 2026-12-16 by one Claude reviewer and one Codex reviewer, then
built as `skills/meta/rwm` version 0.1.0. Owner: Ryan.

## Goal

After a restart, the user gets their terminal workspace back with one command
or one sentence to an agent. A workspace is a set of named terminal tabs. Each
tab has panes. Each pane runs an agent session (Claude Code, Codex), an ntm
tmux session, or a plain program.

Two pathways:

- **save**: record what is open now in a small text file.
- **open**: bring a saved workspace back, or open tabs and sessions that the
  user describes loosely ("a tab called site with the api and docs sessions,
  and htop in a util tab").

Not in scope for version 0.1: agy session resume, finding the session ID of a
live Codex pane, window positions, pane sizes, terminals other than Ghostty,
Linux.

## Facts checked on macOS with Ghostty 1.4.0 (2026-12-16)

- Ghostty has an AppleScript dictionary. Tested: `new window`, `new tab in
  <window>`, `split <terminal> direction right|down`, each `with configuration
  {initial input:"..." & return}`; `perform action "equalize_splits"`; setting
  `name override` of a tab; finding a window or terminal by `id`; `focus`;
  reading `tty` and `working directory` of a terminal. No permission prompt
  appeared when an agent inside Ghostty ran `osascript`.
- `initial input` goes to a login shell and runs. `input text` to a pane that
  exists is a paste: the shell does not run it until Enter is sent.
- The shell is zsh, and zsh expands a bare `=word`. A tmux exact-match target
  must be quoted: `-t '=name'`.
- Ghostty, `ps` and tmux each report a TTY for a pane. A live Claude process is
  joined to its pane by TTY.
- `~/.claude/sessions/<pid>.json` gives `sessionId`, `name`, `cwd`, `kind`
  (`interactive` or `bg`), `status` (`idle` or `busy`) and `procStart` (UTC) for
  each live Claude process. The file can outlive its process, and process IDs
  are reused after a restart.
- A session name is the last `custom-title` entry in its transcript
  (`~/.claude/projects/<project>/<id>.jsonl`). Most names contain spaces, and
  some names are on more than one transcript. Resume keeps the session ID.
- The project folder name is the working folder with each character that is
  not a letter or digit changed to `-`. Some transcripts sit in a project
  folder that does not match their recorded working folder, because the
  repository was moved.
- `claude attach <id>` opens a background session and `claude stop <id>` stops
  one.
- ntm titles each pane of a swarm `<session>__<type>_<number>`. Type `user` is
  the pane the swarm was started from: the conductor. Other types are workers.

## Design

One package, `skills/meta/rwm/`, with three small Python modules (standard
library only, Python 3.9 or later) and a `SKILL.md`:

| File | Job | Knows about Ghostty? |
|---|---|---|
| `scripts/rwm.py` | Command line, workspace file, compare saved with live, decide actions | No |
| `scripts/agents.py` | Find live and saved Claude sessions and tmux panes, mark ntm workers, build resume lines | No |
| `scripts/ghostty.py` | Adapter: read tabs and panes, open tabs, split panes, name tabs, return focus | Yes |

The adapter has four functions: `snapshot()`, `open_tab(name, lines, window,
new_window)`, `add_panes(pane_ids, lines)` and `focus(pane_id)`. `rwm.py` calls
only these. A later `ghosttywm` is `ghostty.py` moved to its own package. A
second terminal needs a second adapter file with the same four functions.

The scripts do the mechanical steps and never stop a process, close a pane or
type into a pane that exists. The agent that reads `SKILL.md` makes the
judgement calls and asks the user when a rule says to ask.

### Workspace file

`~/.config/rwm/<name>.txt`, default name `main`:

```
site:
# api refactor
cd ~/code/site && claude -r 0b6f6c1e-58a0-4c0f-9a4b-2f1f0d0c9a11 --dangerously-skip-permissions --chrome

util:
cd ~ && htop
```

- Blocks are separated by blank lines. One block is one tab.
- The first line of a block names the tab when it matches
  `^[A-Za-z0-9][A-Za-z0-9 ._+-]*:$`. A block with no name line gets the folder
  name of its first pane.
- Two blocks with the same tab name are an error.
- A line that starts with `#` is a note. `save` writes the session name there.
- Every other line is one pane. `open` types the line into a new login shell.
- A hand-written line can use a session name: `claude -r "docs rewrite"`. `open`
  resolves the name to one session ID, types the ID, and adds `cd <folder>`
  when the line has none. A name that matches no session, or more than one, is
  reported and not launched.
- `save` copies the previous file to `~/.config/rwm/history/`, named for the day
  it was saved (`main-2026-12-16a`), before it writes,
  and replaces the file in one step. It never deletes a file.

### Commands

| Command | What it does |
|---|---|
| `rwm list [--all] [--json]` | Show the saved workspaces. `--all` adds earlier versions, which `open` takes by name |
| `rwm save [name] [--dry-run]` | Write the live layout to the workspace file (default `main`) |
| `rwm open [name \| file \| -] [--dry-run] [--new-window] [--no-wait]` | Compare the workspace with what is open, start what is missing, print the result for each pane. `-` reads a workspace from standard input |
| `rwm status [--json]` | Show live tabs, panes and the session in each pane |
| `rwm sessions [words] [--all] [--json]` | Search saved Claude sessions by name, folder or ID. Shows last use, whether each one is live, and a ready resume line |

Loose requests work like this: the agent runs `rwm sessions <words>` to find
each session, writes a few workspace lines, and pipes them to `rwm open -`.

`rwm sessions` keeps an index in `~/.cache/rwm/sessions.json`. A transcript is
read again only when its size or change time is different. A resume line gets
`--chrome` when the transcript has a Chrome browser tool call.

### save: one line for each pane

| Pane runs | Line written |
|---|---|
| Claude session | `cd <folder> && claude -r <id> <flags>`, with the name on a note line above |
| tmux client | `cd <folder> && if tmux has-session -t '=<s>' 2>/dev/null; then tmux attach -t '=<s>'; else tmux new-session -s <s> -c <folder> '<resume>; exec "$SHELL" -l' \; split-window -h -c <folder> '<resume>; exec "$SHELL" -l'; fi` |
| Other program | `cd <folder> && <its command line>` |
| Shell only | `cd <folder>` |

- `<folder>` for a Claude session is the working folder that matches the
  transcript's project folder, so resume finds it. When the recorded folder
  does not match, the real folder is found from the project folder name.
- `<flags>` are the flags in `RWM_CLAUDE_FLAGS` (default
  `--dangerously-skip-permissions`), then `--chrome`, `--no-chrome` and
  `--model` when the live process has them.
- For a tmux pane, the swarm workers are skipped. Every other pane that runs a
  Claude session is written into the tmux line, in pane order.
- All generated arguments are shell-quoted.
- `save` prints a warning for a tab with no name.

### open: compare, then act

A Claude session file is trusted only when its process runs `claude` and
started at the file's `procStart` time.

| Saved line | State of the session | Result | Action by rwm |
|---|---|---|---|
| Claude session | Not live | `launched` | Start it |
| | Live in a terminal pane, or in a tmux session that a pane shows | `running` | None |
| | Live in a tmux session that no pane shows | `detached` | None. Print the `tmux attach` command |
| | Live elsewhere (background job, other terminal app) | `elsewhere` | None. Print kind, status and process ID |
| | No transcript, or no session with that name | `unknown` | None |
| | More than one session with that name | `ambiguous` | None. Print the IDs |
| tmux line | Session shown in a pane | `running` | None |
| | Session exists, not shown | `launched` | Start the line, which attaches |
| | Session missing | `launched` | Start the line, unless a Claude session in it is live (`elsewhere`) or has no transcript (`unknown`) |
| Plain line | Tab is not open | `launched` | Start it |
| | Tab is open, a pane runs the same program | `running` | None |
| | Tab is open, a spare pane runs another program | `occupied` | None |
| | Tab is open, no spare pane | `launched` | Add a pane |
| Any | Same session listed twice | `duplicate` | Start it once |

Safety rules:

- One `open` at a time (a lock file).
- After launching, `open` waits until each launched Claude session is live (up
  to 30 seconds) and reports `unconfirmed` for any that is not.
- `open` twice in a row changes nothing the second time.
- `open` exits with 3 when a row needs an action from the agent or the user.

Layout: up to 3 panes side by side. 4 or more panes use two rows. Focus returns
to the pane that was in front before `open` ran.

## Review outcome

Both reviewers said: build with changes. Changes taken:

| Finding | Source | Change |
|---|---|---|
| Names are not shell-safe (most have spaces) and can repeat | Both | Save the session ID in the command and the name in a note. Quote every generated argument |
| SIGTERM take-over could hit an unrelated process after a restart | Both | Removed `--take-over`. The script never stops a process. `claude stop` and `claude attach` are in the skill text for the agent to use after the user agrees |
| Two opens, or a slow start, could run one session twice | Both | Lock file, duplicate keys dropped, wait until launched sessions are live |
| A tmux line kept only the first Claude pane | Codex | Every non-worker Claude pane is in the tmux line, and each one is checked before launch |
| Plain commands cannot be matched by text alone | Both | Match by tab, then by program, then by pane count |
| No way to map a live Codex pane to a session ID | Both | Codex is a plain command in this version |
| Typing `/rename` into a live pane can hit the wrong program | Both | Removed. No typing into panes that exist |
| A join of panes to sessions by process ID breaks under a wrapper | Claude | Join by TTY |
| Session files can be stale | Claude | Check the process name and start time |
| Tab name rule too loose; partial writes | Codex | Name only at block start, strict pattern, one-step replace after backup |
| "Last workspace" default adds state | Claude | Default is always `main` |

Not taken: `ntm sessions save/resume` in place of the tmux line. The swarm
panes are not wanted back, only the conductor and other user panes.

Changed during the build:

- ntm worker panes are found by the pane title rule alone. `ntm --robot-snapshot`
  uses the same rule for workers, and its heuristic for other panes could mark
  a conductor that runs Claude as an agent pane.
- The first tmux line used a bare `-t =name` target. zsh expanded it and the
  line did nothing. The target is now quoted.

Changed in 0.2.0, after the first day of use:

- The conductor was left out of saved ntm sessions. ntm titles that pane
  `<session>__user_<number>`, and the worker rule matched it. Type `user` is now
  excluded, and the test fixture uses the titles of a real swarm.
- Added `rwm list`, earlier versions by name, and aligned text output with no
  full IDs. `--json` has the full values.

Changed in 0.2.1 (2026-12-30):

- `save` wrote the wrong layout when two Ghostty apps ran. An agent had started
  a second Ghostty from the binary, and AppleScript `tell application "Ghostty"`
  reached that one. JavaScript for Automation reached the first one, also for
  `Application(<process ID>)`, so neither goes by process ID.
- Scripting Bridge does: `SBApplication.applicationWithProcessIdentifier`, called
  from `osascript -l JavaScript`, with properties read by `valueForKey`.
  `snapshot()` now reads the Ghostty that rwm runs in, by process ID.
- Commands (new tab, split, focus) stay in AppleScript. Before the first one,
  the adapter compares the terminal IDs that AppleScript reaches with the
  snapshot, and stops when they are from another app.

Changed in 0.3.0 (2026-12-30):

- `open` now works when two Ghostty apps run. New tab, split, name and focus
  are Apple events sent to one process ID (`NSAppleEventDescriptor` with
  `descriptorWithProcessIdentifier`, from `osascript -l JavaScript`), with the
  four-letter codes of `Ghostty.sdef`. Ghostty finds a window and a terminal by
  ID. No script names the app, so the check from 0.2.1 is gone.
- `save` stops when a session of the saved workspace runs now and is not in
  the layout that rwm reads. That is the evidence that rwm reads the wrong
  place. A pane count is not: a user can close most tabs and save. `--force`
  saves anyway. `save` also prints the tabs added and removed.
- `rwm remove` moves a workspace or an earlier version to the Trash. An
  earlier version needs no approval. A current workspace needs `--yes`.
- A session is saved by ID when the ID has a transcript, at any idle time. For
  an ID with no transcript, the line resumes the session that the process was
  started with (`-r` in its command line), else it starts a new session. Before
  this, such a pane was saved as an ID that `open` reported as `unknown`.
- A Claude session of the desktop app was not seen as live, because the path
  of its program has spaces. It now shows under "not in a terminal pane".

Open unknowns: what `claude -r <id>` does when that session is live in another
process (rwm avoids this case); `status` values other than `idle` and `busy`.

## Tests

1. Unit tests with fixtures and no terminal (`tests/rwm.test.sh`): file parse
   and write, line kinds, name lookup, stale session files, live-state join,
   save lines, the open table, layout.
2. Live, read-only: `rwm status`, `rwm save --dry-run` and `rwm open --dry-run`
   against 3 open tabs with 8 Claude sessions. Every pane came back `running`.
3. Live, harmless: `rwm open --new-window` on a workspace of `sleep` panes (4
   panes and 1 pane). A second `open` started nothing. A third `open` with 2
   more lines added 2 panes. Focus returned to the first pane.
4. Live tmux: a tmux session with an idle Claude pane and a pane titled like a
   swarm worker. States seen: `detached`, then `launched` (attach), then
   `running`. `save` wrote the tmux line with the Claude pane only. A tmux line
   for a missing session made the session with 2 panes.
5. Live resume of one real saved session in a new tab, confirmed live.

6. Live, read-only: `rwm save --dry-run` with two real ntm swarms open. Each tmux
   line has the conductor and no worker.

7. Live, read-only, with two Ghostty apps open: `status` and `save --dry-run`
   showed the 12 tabs of the app that rwm ran in, and the check before `open`
   stopped with the other app named.

8. Live with two Ghostty apps (0.3.0): `rwm open --new-window` made a tab of 2
   `sleep` panes in the Ghostty that rwm ran in, and a second `open` added 1
   pane. The other Ghostty app kept its 1 tab. Focus returned to the first
   pane. `rwm save` on a throwaway workspace stopped for a session of the
   desktop app and a detached tmux session. `rwm remove` moved a throwaway
   earlier version to the Trash and refused `main` without `--yes`.

Not tested on a live system: a `codex resume` line, a session that runs as a
background job, and making an ntm session again after a restart.
