# claude-export

Export a [Claude Code](https://claude.com/claude-code) session to Markdown that you can load into another agent, from whichever profile it lives in.

`claude-export` is a single Python script with no dependencies. It reads the JSONL transcripts Claude Code keeps for each session and writes one Markdown file per conversation. That file holds the prompts, Claude's replies and the tool calls, with likely secrets masked.

## Requirements

- Python 3.10 or newer
- Claude Code transcripts on the same machine

## Install

```sh
git clone https://github.com/quinnjr/claude-export.git
install -m 755 claude-export/claude-export ~/.local/bin/claude-export
```

Any directory on your `PATH` works in place of `~/.local/bin`.

## Usage

```sh
claude-export list                        # recent sessions, every profile
claude-export list -p work -n 50 -q auth  # filter by profile and text
claude-export                             # pick a session interactively
claude-export latest -o chat.md           # newest session to a file
claude-export 37aea414 --tools full       # by session-id prefix
claude-export path/to/session.jsonl --thinking
claude-export latest -o - | less          # to stdout
```

By default the file is written to `./<date>-<title>-<id>.md`. If `-o` names a directory, the file goes there under that name.

### Options

| Option | Effect |
|---|---|
| `-p, --profile NAME` | Search only this profile (`claude-export profiles` lists them) |
| `--root DIR` | Add a profile directory, or a directory of profiles |
| `-q, --query TEXT` | Filter `list`, `latest` or the picker by text in the title, prompt or project |
| `-n, --limit N` | Number of sessions to list (default 30) |
| `-o, --output PATH` | Output file or directory; `-` for stdout |
| `--tools none\|summary\|full` | Leave tool calls out, show one line each (default), or include their inputs and results |
| `--thinking` | Include Claude's thinking blocks |
| `--subagents` | Append the transcripts of subagents |
| `--since-compact` | Export only what follows the last compaction, led by its summary |
| `--timestamps` | Add a timestamp to each turn heading |
| `--max-output N` | Truncate tool inputs, results and notifications to N characters (default 4000; 0 = no limit) |
| `--keep-reminders` | Keep `<system-reminder>` blocks embedded in messages |
| `--no-redact` | Turn secret masking off |
| `-V, --version` | Print the version and exit |

## Profiles

Claude Code stores each session at `<config-dir>/projects/<encoded-cwd>/<session-id>.jsonl`. The tool treats each of these config directories as a profile and searches them all:

- `~/.claude`
- `~/.config/claude`
- `$CLAUDE_CONFIG_DIR`
- every directory under `~/.local/share/claude-profiles/`
- any directory passed with `--root`

## Secret masking

Masking is on by default. Values that look like API keys, tokens, passwords, private keys and credentials in URLs are replaced with `[REDACTED]`. Values a transcript names as secrets are also masked wherever they appear again. stderr reports how many places were masked; a secret that appears more than once is counted each time.

Masking is best-effort. It catches the common forms, but it can't promise that nothing slips through. Read the export before you share it.

## Damaged transcripts

A transcript can be cut short or lose lines, for example when a disk fills or the process is killed. When that happens, the tool rebuilds what it can from the copies of the conversation that Claude Code saved as it sent them to the model. The export marks each rebuilt part, and each part that couldn't be recovered, with a ⚠️ note.

## Tests

```sh
cd tests
python3 -m unittest test_redact test_export test_damage
```

The tests build synthetic transcripts. They never read your own sessions.

## License

[MIT](LICENSE)
