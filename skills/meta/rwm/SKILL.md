---
name: rwm
status: drafting
version: 0.3.0
tags: [terminal, ghostty, claude-code, tmux, sessions]
updated: 2026-12-30
description: >-
  Save and reopen a terminal workspace with rwm (Ryan Workspace Manager): named
  Ghostty tabs, split panes, and the Claude Code session, tmux or ntm session,
  or program in each pane. Use when the user asks to save their terminal layout,
  to get tabs and agent sessions back after a restart, or to open named sessions
  in new tabs ("open the api and docs sessions in a tab called site, and htop in
  a util tab"). Needs macOS and Ghostty 1.4 or later.
---

# rwm

rwm writes the open terminal tabs to a text file, and opens a file's tabs again. It starts only what is not open. It never stops a program, closes a pane, or types into a pane that exists.

Run it from this skill's folder with `python3 scripts/rwm.py <command>` (Python 3.9 or later, no packages). Use `rwm <command>` when the user has that alias.

| Command | Result |
|---|---|
| `rwm list` | The saved workspaces: name, time, tabs. `--all` adds the earlier versions |
| `rwm save [name]` | Writes the open layout to `~/.config/rwm/<name>.txt`. The default name is `main` |
| `rwm open [name]` | Opens the tabs and panes of a workspace that are not open. The default name is `main` |
| `rwm open -` | Does the same for workspace text on standard input |
| `rwm status` | What is open now: the tabs, their panes, and the session in each pane |
| `rwm sessions [words]` | Searches saved Claude Code sessions by name, folder or ID, newest first. One match also prints its resume line |
| `rwm remove <name>...` | Moves a workspace or an earlier version to the Trash. A current workspace needs `--yes` |

Add `--dry-run` to `save` or `open` to see the result and change nothing. Add `--json` to `list`, `status` or `sessions` for full IDs, names and paths; the text output shortens them.

## Save the layout

1. Run `rwm save --dry-run` (or `rwm save <name> --dry-run`) and read the result. It must show the tabs that the user has open.
2. Run `rwm save` (or `rwm save <name>`). It prints the tabs that were added and removed since the last save.
3. Tell the user each warning. A tab with no name is saved with no name line, and `open` then names it after the folder of its first pane.
4. Read the file once after the first save. A plain program is saved from the process list, so quotes in its arguments are lost. Correct those lines in the file.

A second save with the same name replaces the workspace. The one before it is kept in `~/.config/rwm/history/`, named for the day it was saved: `rwm open main-2026-12-16a` opens it.

`save` stops with `not saved` when a session of the saved workspace runs now and is not in the tabs that rwm reads. A session of a tab that the user closed has ended, so it does not stop a save. A session that still runs is in a place that rwm does not read: another terminal app or window, a detached tmux session, or a background job. Find it with `rwm status` and tell the user. Add `--force` only after the user agrees to save without it.

A Claude session is saved by its session ID. The time that it was idle makes no difference: a session that was open and idle for weeks is saved the same as a busy one. A session that has no history under its ID (no prompt was sent since it started) gets the session that its process was started with, and `save` prints a warning.

## Remove a workspace

1. Run `rwm list --all` to see the names.
2. Run `rwm remove <name>` for each earlier version that is not necessary. No approval is necessary for an earlier version.
3. For a current workspace, such as `main`, `rwm remove` stops and exits with 3. Ask the user. Add `--yes` only after the user approves that name.

`remove` moves each file to the Trash, so the user can put it back. When one name needs approval or is not found, nothing is removed.

## Open a saved workspace

1. Run `rwm open` (or `rwm open <name>`). It prints one row for each pane, then waits up to 30 seconds for the sessions to start.
2. Act on each row that is not `running` or `launched`. See "Results".

## Open what the user describes

1. Find each session: `rwm sessions <words> --json`. Each match has a ready `line`. When more than one session matches, choose by name, folder and last use. Ask the user when the choice is not clear.
2. Write the tabs as workspace text and send it to `rwm open -`:

   ```bash
   printf '%s\n' \
     'site:' \
     'cd ~/code/site && claude -r 0b6f6c1e-58a0-4c0f-9a4b-2f1f0d0c9a11 --dangerously-skip-permissions' \
     'cd ~/code/docs && claude -r "docs rewrite"' \
     '' \
     'util:' \
     'cd ~ && htop' | rwm open -
   ```

3. To keep the new tabs, run `rwm save` after they are open.

A tab that is open (same name) gets the missing panes. A tab that is not open is made, up to 3 panes side by side and 4 or more in two rows. Add `--new-window` to put new tabs in a new window.

## Workspace file

```
site:
# api refactor
cd ~/code/site && claude -r 0b6f6c1e-58a0-4c0f-9a4b-2f1f0d0c9a11 --dangerously-skip-permissions

util:
cd ~ && htop
```

- A blank line ends a tab. The first line of a tab is its name when it ends with `:`.
- Each other line is one pane. rwm types the line into a new login shell, so any shell command is valid.
- A line that starts with `#` is a note for the next pane. `save` puts the session name there.
- `claude -r` takes a session ID or a session name in quotes. `open` changes a name to its ID before it types the line, and adds `cd <folder>` when the line has none.
- A tmux line attaches to the tmux session when it exists. When it is gone, the line makes it again with its Claude panes.

## Results

| State | Meaning | What to do |
|---|---|---|
| `running` | Open in a pane, or in a tmux session that a pane shows | Nothing |
| `launched` | rwm started it | Nothing |
| `unconfirmed` | Started, but the session was not live after 30 seconds | Tell the user to look at that pane. Claude can wait there for an answer |
| `detached` | Live in a tmux session that no pane shows | Add the printed `tmux attach` line to the workspace and open again |
| `elsewhere` | Live outside the terminal: a background job or another terminal app | Do not resume it a second time. Ask the user. For a background job use a pane line `claude attach <id>`, or stop it with `claude stop <id>` after the user agrees, then open again |
| `unknown` | No saved session has that ID or name | Search with `rwm sessions`. If the transcript is gone, look for a copy (for example a cass mirror), then ask the user |
| `ambiguous` | More than one session has that name | Use the session ID. Choose by folder and last use, or ask |
| `occupied` | The tab has a pane that runs a different program | Tell the user. rwm does not start a second copy |
| `duplicate` | The file lists the same session twice | Remove one line |

`rwm open` exits with 3 when a row needs one of these actions. With `--dry-run`, `launch` marks each pane that rwm would start.

## Rules

- Never resume a session that is live in another process. Two processes would then write to one transcript.
- Ask the user before you stop any process or close any pane. rwm does neither.
- Add `--yes` to `remove`, or `--force` to `save`, only after the user approves it for that workspace.
- Keep `--dangerously-skip-permissions` on a line only when the user wants it. rwm adds the flags in `RWM_CLAUDE_FLAGS` (default `--dangerously-skip-permissions`) to the lines it writes, and keeps `--chrome` and `--model` from the live process.

## tmux and ntm

For a pane that shows a tmux session, `save` writes one tmux line. ntm swarm worker panes (title `<session>__<type>_<number>`, for example `site__cc_1`) are left out. The conductor (`<session>__user_<number>`) and each other pane that runs a Claude session are kept. After a restart the line makes the tmux session again with those panes only, and the conductor starts a new swarm when the user asks.

## Limits

- macOS and Ghostty only. `scripts/ghostty.py` is the one file that knows Ghostty. Another terminal needs a file with the same `snapshot`, `open_tab`, `add_panes` and `focus` functions.
- Two Ghostty apps can run at one time, for example when an agent starts a second one from the binary. Every command reads and changes only the Ghostty that rwm runs in (the oldest one when rwm runs outside Ghostty or inside tmux). Tabs in the other Ghostty app are not saved, and its sessions show as `elsewhere`.
- Codex and agy panes are saved as plain commands. `codex resume <id>` comes back only when the ID is in the command line of the pane.
- Pane sizes and window positions are not saved.
- Not tested on a live system: a `codex resume` line, and a session that runs as a background job.
