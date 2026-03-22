# OpenCode Memory Review

`opencode_memory_review.py` scans local OpenCode conversations, extracts durable agent-memory insights from user feedback, and turns them into reviewable diffs for `AGENTS.md` files or new OpenCode skills.

## What it does

- scans recent OpenCode conversations from the active local OpenCode SQLite database
- focuses on new user feedback plus nearby assistant context, not whole transcripts
- stores per-conversation progress markers in its own cache DB so continued conversations are processed incrementally
- infers the nearest relevant `AGENTS.md` from recent tool activity when possible
- opens a dark-mode Tk review window with git-style diff colors
- lets you accept or reject each proposed diff, and caches those decisions
- replans later proposals for the same target file after an earlier accept updates that file

## Requirements

- Python 3.10+
- local `opencode` CLI available on `PATH`
- Tk support for Python (`tkinter`)
- a local OpenCode installation using the standard SQLite conversation store

## Files and local state

- cache DB: `~/.local/share/opencode-memory-review/state.db`
- desktop env export: `~/.config/opencode-memory-review/desktop-env.sh`
- wrapper command: `~/.local/bin/opencode-memory-review`

No progress markers or review metadata are written back into the OpenCode conversation database.

## Usage

Run a bounded scan over the last 24 hours without opening the review window:

```bash
python opencode_memory_review.py scan --no-notify --hours 24
```

Open the review window for pending insights:

```bash
python opencode_memory_review.py review
```

Show queue status:

```bash
python opencode_memory_review.py status
```

## Cron install

Install a daily user cron entry for `14:00`:

```bash
python opencode_memory_review.py install-cron
```

The cron-installed scan is bounded by default so it can surface the review window quickly instead of trying to complete a full backlog in one run.

## Tests

```bash
pytest -q tests/test_opencode_memory_review.py
```
