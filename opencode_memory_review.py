#!/usr/bin/env python3

from __future__ import annotations

import argparse
import dataclasses
import difflib
import hashlib
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from tkinter import BOTH, END, LEFT, RIGHT, TOP, Button, Frame, Label, StringVar, TclError, Tk, X, messagebox
from tkinter.scrolledtext import ScrolledText


HOME = Path.home()
ROOT = HOME
SCRIPT = Path(__file__).resolve()
CODE = SCRIPT.parent
CFG = ROOT / ".config" / "opencode-memory-review"
DATA = ROOT / ".local" / "share" / "opencode-memory-review"
STATE = DATA / "state.db"
ENV = CFG / "desktop-env.sh"
WRAP = ROOT / ".local" / "bin" / "opencode-memory-review"
OPEN = ROOT / ".local" / "bin" / "opencode"
OPEN_DIR = ROOT / ".local" / "share" / "opencode"
OPEN_DB = OPEN_DIR / "opencode.db"
OPEN_DB_LOCAL = OPEN_DIR / "opencode-local.db"
GLOBAL = ROOT / "AGENTS.md"
SKILLS = ROOT / ".config" / "opencode" / "skills"
REPOS = ROOT / "Repositories"
TITLE = "Agent Memory Review"
MARK_A = "# opencode-memory-review:start"
MARK_B = "# opencode-memory-review:end"
MAX_TXT = 28000
DEFAULT_HOURS = 24
DEFAULT_CRON = "0 14 * * *"
DEFAULT_PROCESS_LIMIT = 5
DEFAULT_TIME_BUDGET_SECONDS = 180
DEFAULT_MODEL_TIMEOUT_SECONDS = 90
DEFAULT_REVIEW_RETRY_ATTEMPTS = 12
DEFAULT_REVIEW_RETRY_INTERVAL_SECONDS = 300
KEYS = (
    "agents.md",
    " skill",
    "skills",
    "instruction",
    "workflow",
    "guardrail",
    "remember",
    "for future",
    "new skill",
    "next time",
    "you should",
    "do not",
    "don't",
    "not the right",
    "prefer",
    "instead",
    "feedback",
)


@dataclasses.dataclass
class Ses:
    id: str
    title: str
    dir: str
    updated: int


@dataclasses.dataclass
class Msg:
    id: str
    role: str
    created: int
    text: str


@dataclasses.dataclass
class Cand:
    kind: str
    title: str
    why: str
    instruction: str
    skill_name: str
    target_path: str


@dataclasses.dataclass
class Item:
    id: int
    fingerprint: str
    session_id: str
    kind: str
    title: str
    why: str
    target_path: str
    base: str
    body: str
    base_hash: str
    status: str
    instruction: str
    skill_name: str
    context_text: str
    repo_path: str


def now() -> int:
    return int(time.time() * 1000)


def sha(txt: str) -> str:
    return hashlib.sha256(txt.encode("utf-8")).hexdigest()


def slug(txt: str) -> str:
    val = re.sub(r"[^a-z0-9]+", "-", txt.lower()).strip("-")
    return val or "new-skill"


def clip(txt: str, lim: int = MAX_TXT) -> str:
    if len(txt) <= lim:
        return txt
    head = lim // 2
    tail = lim - head
    return txt[:head] + "\n\n[... transcript clipped ...]\n\n" + txt[-tail:]


def ensure() -> None:
    CFG.mkdir(parents=True, exist_ok=True)
    DATA.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(STATE) as db:
        db.executescript(
            """
            create table if not exists seen_session (
              session_id text primary key,
              time_updated integer not null,
              transcript_hash text not null,
              last_user_message_id text not null default '',
              last_user_time_created integer not null default 0,
              status text not null,
              note text not null,
              scanned_at integer not null
            );

            create table if not exists insight (
              id integer primary key autoincrement,
              fingerprint text not null unique,
              session_id text not null,
              kind text not null,
              title text not null,
              why text not null,
              instruction text not null default '',
              skill_name text not null default '',
              context_text text not null default '',
              repo_path text not null default '',
              target_path text not null,
              base text not null,
              body text not null,
              base_hash text not null,
              status text not null,
              created_at integer not null,
              updated_at integer not null
            );

            create index if not exists insight_status_idx on insight(status, created_at);
            """
        )
        cols = {row[1] for row in db.execute("pragma table_info(seen_session)")}
        if "last_user_message_id" not in cols:
            db.execute("alter table seen_session add column last_user_message_id text not null default ''")
        if "last_user_time_created" not in cols:
            db.execute("alter table seen_session add column last_user_time_created integer not null default 0")
        insight_cols = {row[1] for row in db.execute("pragma table_info(insight)")}
        for col, kind in (
            ("instruction", "text not null default ''"),
            ("skill_name", "text not null default ''"),
            ("context_text", "text not null default ''"),
            ("repo_path", "text not null default ''"),
        ):
            if col not in insight_cols:
                db.execute(f"alter table insight add column {col} {kind}")


def state() -> sqlite3.Connection:
    db = sqlite3.connect(STATE)
    db.row_factory = sqlite3.Row
    return db


def opdb() -> sqlite3.Connection:
    db = sqlite3.connect(db_path())
    db.row_factory = sqlite3.Row
    return db


def db_path() -> Path:
    raw = os.environ.get("OPENCODE_MEMORY_REVIEW_DB")
    if raw:
        return Path(raw).expanduser()
    proc = subprocess.run([str(OPEN), "db", "path"], capture_output=True, text=True, check=False)
    txt = proc.stdout.strip()
    if proc.returncode == 0 and txt:
        return Path(txt)
    if OPEN_DB.exists():
        return OPEN_DB
    return OPEN_DB_LOCAL


def rows(db: sqlite3.Connection, sql: str, args: tuple[object, ...] = ()) -> list[sqlite3.Row]:
    cur = db.execute(sql, args)
    return list(cur.fetchall())


def one(db: sqlite3.Connection, sql: str, args: tuple[object, ...] = ()) -> sqlite3.Row | None:
    cur = db.execute(sql, args)
    return cur.fetchone()


def load(txt: str | bytes | None) -> dict[str, object]:
    if not txt:
        return {}
    try:
        val = json.loads(txt)
    except json.JSONDecodeError:
        return {}
    return val if isinstance(val, dict) else {}


def sessions(db: sqlite3.Connection) -> list[Ses]:
    out: list[Ses] = []
    for row in rows(
        db,
        """
        select id, title, directory, time_updated
        from session
        order by time_updated desc
        """,
    ):
        out.append(Ses(row["id"], row["title"], row["directory"], row["time_updated"]))
    return out


def recent(items: list[Ses], hours: int | None) -> list[Ses]:
    if hours is None or hours <= 0:
        return items
    cutoff = now() - hours * 60 * 60 * 1000
    return [item for item in items if item.updated >= cutoff]


def skip_ses(ses: Ses) -> bool:
    title = ses.title.lower()
    if title.startswith(TITLE.lower()):
        return True
    if title.startswith("agent memory review:"):
        return True
    return Path(ses.dir).resolve().is_relative_to(CODE.resolve())


def msgs(db: sqlite3.Connection, ses_id: str) -> list[Msg]:
    out: list[Msg] = []
    last = None
    role = ""
    created = 0
    buf: list[str] = []

    def flush() -> None:
        if not last:
            return
        txt = "\n".join(buf).strip()
        out.append(Msg(last, role, created, txt))

    for row in rows(
        db,
        """
        select m.id as message_id, m.time_created as message_time_created, m.data as message_data, p.data as part_data
        from message m
        left join part p on p.message_id = m.id
        where m.session_id = ?
        order by m.time_created asc, p.time_created asc, p.id asc
        """,
        (ses_id,),
    ):
        if row["message_id"] != last:
            flush()
            last = row["message_id"]
            role = str(load(row["message_data"]).get("role", "unknown"))
            created = int(row["message_time_created"] or 0)
            buf = []
        if not row["part_data"]:
            continue
        part = load(row["part_data"])
        if part.get("type") != "text":
            continue
        txt = str(part.get("text", "")).strip()
        if txt:
            buf.append(txt)
    flush()
    return out


def latest_user(items: list[Msg]) -> Msg | None:
    for item in reversed(items):
        if item.role == "user":
            return item
    return None


def is_new_user(item: Msg, row: sqlite3.Row | None) -> bool:
    if item.role != "user":
        return False
    if not row:
        return True
    created = int(row["last_user_time_created"] or 0)
    last_id = str(row["last_user_message_id"] or "")
    if item.created > created:
        return True
    if item.created < created:
        return False
    return bool(item.id and item.id > last_id)


def feedback(items: list[Msg], row: sqlite3.Row | None) -> str:
    out: list[str] = []
    prev = Msg("", "assistant", 0, "")
    for item in items:
        if item.role == "assistant" and item.text:
            prev = item
            continue
        if not is_new_user(item, row):
            continue
        if prev.text:
            out.append(f"ASSISTANT CONTEXT:\n{prev.text}")
        if item.text:
            out.append(f"USER FEEDBACK:\n{item.text}")
    return "\n\n".join(out)


def remember(txt: str) -> bool:
    low = f" {txt.lower()}"
    return any(key in low for key in KEYS)


def nearest(path: str) -> Path | None:
    cur = Path(path).resolve()
    if cur.is_file():
        cur = cur.parent
    for item in (cur, *cur.parents):
        file = item / "AGENTS.md"
        if file.exists():
            return file
        if item == HOME:
            return None
    return None


def path_strings(obj: object) -> list[str]:
    out: list[str] = []
    if isinstance(obj, dict):
        for key, val in obj.items():
            low = str(key).lower()
            if low in {"workdir", "cwd", "directory", "path", "filepath", "file_path"} and isinstance(val, str) and val.startswith("/"):
                out.append(val)
            out.extend(path_strings(val))
        return out
    if isinstance(obj, list):
        for item in obj:
            out.extend(path_strings(item))
    return out


def tool_paths(db: sqlite3.Connection, ses_id: str, row: sqlite3.Row | None) -> list[str]:
    out: list[str] = []
    cutoff = int(row["last_user_time_created"] or 0) if row else 0
    for hit in rows(
        db,
        """
        select m.time_created as message_time_created, p.data as part_data
        from message m
        join part p on p.message_id = m.id
        where m.session_id = ?
        order by m.time_created asc, p.time_created asc, p.id asc
        """,
        (ses_id,),
    ):
        if int(hit["message_time_created"] or 0) <= cutoff:
            continue
        part = load(hit["part_data"])
        if part.get("type") != "tool":
            continue
        state = part.get("state")
        if not isinstance(state, dict):
            continue
        out.extend(path_strings(state.get("input")))
    return out


def repo_hint(ses: Ses, paths: list[str]) -> Path | None:
    for item in reversed(paths):
        hit = nearest(item)
        if hit:
            return hit
    return nearest(ses.dir)


def skill_list() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if not SKILLS.exists():
        return out
    for file in sorted(SKILLS.glob("*/SKILL.md")):
        txt = file.read_text(encoding="utf-8")
        name = file.parent.name
        desc = ""
        hit = re.search(r"^description:\s*(.+)$", txt, flags=re.MULTILINE)
        if hit:
            desc = hit.group(1).strip()
        out.append((name, desc))
    return out


def refresh_desktop_env() -> bool:
    names = ("plasmashell", "startplasma", "kwin_wayland", "kwin_x11", "gnome-shell", "xfce4-session")
    for name in names:
        proc = subprocess.run(["pgrep", "-n", name], capture_output=True, text=True, check=False)
        pid = proc.stdout.strip()
        if not pid:
            continue
        env_file = Path(f"/proc/{pid}/environ")
        if not env_file.exists():
            continue
        try:
            data = env_file.read_bytes().split(b"\0")
        except OSError:
            continue
        found = False
        for item in data:
            if item.startswith(b"DISPLAY="):
                os.environ["DISPLAY"] = item.decode().split("=", 1)[1]
                found = True
            elif item.startswith(b"DBUS_SESSION_BUS_ADDRESS="):
                os.environ["DBUS_SESSION_BUS_ADDRESS"] = item.decode().split("=", 1)[1]
            elif item.startswith(b"XDG_RUNTIME_DIR="):
                os.environ["XDG_RUNTIME_DIR"] = item.decode().split("=", 1)[1]
            elif item.startswith(b"XAUTHORITY="):
                os.environ["XAUTHORITY"] = item.decode().split("=", 1)[1]
            elif item.startswith(b"WAYLAND_DISPLAY="):
                os.environ["WAYLAND_DISPLAY"] = item.decode().split("=", 1)[1]
        if found:
            return True
    return False


def review_running() -> bool:
    proc = subprocess.run(
        ["pgrep", "-f", f"python3 {re.escape(str(SCRIPT))} review($| )"],
        capture_output=True,
        text=True,
        check=False,
    )
    return bool(proc.stdout.strip())


def review_retry_running() -> bool:
    proc = subprocess.run(
        ["pgrep", "-f", f"python3 {re.escape(str(SCRIPT))} review-retry($| )"],
        capture_output=True,
        text=True,
        check=False,
    )
    return bool(proc.stdout.strip())


def display_ready() -> tuple[bool, str]:
    refresh_desktop_env()
    try:
        root = Tk()
        root.withdraw()
        root.destroy()
        return True, ""
    except TclError as err:
        return False, str(err)


def launch_review_background() -> bool:
    if review_running():
        return True
    ok, _ = display_ready()
    if not ok:
        return False
    subprocess.Popen(
        [sys.executable, str(SCRIPT), "review"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return True


def schedule_review_retry() -> None:
    if review_running() or review_retry_running():
        return
    subprocess.Popen(
        [
            sys.executable,
            str(SCRIPT),
            "review-retry",
            "--attempts",
            str(DEFAULT_REVIEW_RETRY_ATTEMPTS),
            "--interval-seconds",
            str(DEFAULT_REVIEW_RETRY_INTERVAL_SECONDS),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def read(path: Path) -> str:
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8")


def save_seen(db: sqlite3.Connection, ses: Ses, digest: str, last: Msg | None, status: str, note: str) -> None:
    db.execute(
        """
        insert into seen_session(
          session_id, time_updated, transcript_hash, last_user_message_id,
          last_user_time_created, status, note, scanned_at
        )
        values (?, ?, ?, ?, ?, ?, ?, ?)
        on conflict(session_id) do update set
          time_updated=excluded.time_updated,
          transcript_hash=excluded.transcript_hash,
          last_user_message_id=excluded.last_user_message_id,
          last_user_time_created=excluded.last_user_time_created,
          status=excluded.status,
          note=excluded.note,
          scanned_at=excluded.scanned_at
        """,
        (
            ses.id,
            ses.updated,
            digest,
            last.id if last else "",
            last.created if last else 0,
            status,
            note,
            now(),
        ),
    )
    db.commit()


def seen_row(db: sqlite3.Connection, ses: Ses) -> sqlite3.Row | None:
    return one(
        db,
        "select time_updated, transcript_hash, last_user_message_id, last_user_time_created from seen_session where session_id = ?",
        (ses.id,),
    )


def seen(row: sqlite3.Row | None, last: Msg | None) -> bool:
    if not row:
        return False
    if not last:
        return str(row["last_user_message_id"] or "") == ""
    return str(row["last_user_message_id"] or "") == last.id and int(row["last_user_time_created"] or 0) == last.created


def diff(path: str, base: str, body: str) -> str:
    src = "/dev/null" if not base else path
    dst = path
    return "\n".join(
        difflib.unified_diff(
            base.splitlines(),
            body.splitlines(),
            fromfile=src,
            tofile=dst,
            lineterm="",
        )
    )


def pick_json(txt: str) -> dict[str, object]:
    body = txt.strip()
    if body.startswith("```"):
        body = re.sub(r"^```[a-zA-Z0-9_-]*\n", "", body)
        body = re.sub(r"\n```$", "", body)
    hit = re.search(r"\{.*\}", body, flags=re.DOTALL)
    if not hit:
        raise ValueError("model did not return JSON")
    return json.loads(hit.group(0))


def run(prompt: str, title: str) -> dict[str, object]:
    cmd = [
        str(OPEN),
        "run",
        "--format",
        "json",
        "--dir",
        str(CODE),
        "--title",
        title,
        prompt,
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=DEFAULT_MODEL_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as err:
        raise RuntimeError(f"model timed out after {DEFAULT_MODEL_TIMEOUT_SECONDS}s") from err
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "opencode run failed")
    txt = ""
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("type") == "text":
            val = obj.get("text", "")
            if val:
                txt = str(val)
                continue
        part = obj.get("part")
        if isinstance(part, dict) and part.get("type") == "text":
            txt = str(part.get("text", ""))
    if not txt:
        raise RuntimeError("model returned no text")
    return pick_json(txt)


def ask_extract(ses: Ses, txt: str, repo: Path | None) -> list[Cand]:
    skills = "\n".join(f"- {name}: {desc}" for name, desc in skill_list()) or "- none"
    repo_path = str(repo) if repo else ""
    repo_body = read(repo) if repo else ""
    prompt = f"""
You review OpenCode conversations and extract durable local memory updates.

Focus primarily on the user's feedback, corrections, preferences, or process expectations.
Use the assistant context only to understand what behavior triggered that feedback.

Only suggest insights when they would be useful to save for future sessions in one of these targets:
1. the global AGENTS.md,
2. an existing repo AGENTS.md,
3. a brand new skill under ~/.config/opencode/skills.

Ignore one-off implementation details, task-specific notes, secrets, personal data, and anything already covered by the target files.

Return JSON only with this shape:
{{
  "insights": [
    {{
      "kind": "global_agents" | "repo_agents" | "new_skill",
      "title": "short title",
      "why": "why this should be remembered",
      "instruction": "the reusable instruction or skill idea",
      "skill_name": "required only for new_skill",
      "target_path": "required only for repo_agents"
    }}
  ]
}}

Session title: {ses.title}
Session directory: {ses.dir}
Nearest repo AGENTS path: {repo_path or 'none'}

Current global AGENTS.md:
<<<GLOBAL
{read(GLOBAL)}
GLOBAL

Current repo AGENTS.md:
<<<REPO
{repo_body}
REPO

Existing skills:
{skills}

Feedback transcript:
<<<TRANSCRIPT
{clip(txt)}
TRANSCRIPT
""".strip()
    data = run(prompt, f"{TITLE}: extract {ses.id}")
    raw = data.get("insights", [])
    if not isinstance(raw, list):
        return []
    out: list[Cand] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind", "")).strip()
        title = str(item.get("title", "")).strip()
        why = str(item.get("why", "")).strip()
        ins = str(item.get("instruction", "")).strip()
        skill_name = str(item.get("skill_name", "")).strip()
        target_path = str(item.get("target_path", "")).strip()
        if kind not in {"global_agents", "repo_agents", "new_skill"}:
            continue
        if kind == "global_agents" and repo and repo.resolve() != GLOBAL.resolve():
            kind = "repo_agents"
            target_path = str(repo)
        elif kind == "repo_agents" and not target_path and repo:
            target_path = str(repo)
        if not title or not why or not ins:
            continue
        out.append(Cand(kind, title, why, ins, skill_name, target_path))
    return out


def allowed(path: Path) -> bool:
    full = path.resolve()
    if full == GLOBAL.resolve():
        return True
    if full.name == "AGENTS.md" and full.is_relative_to(REPOS.resolve()):
        return True
    if full.name == "SKILL.md" and full.is_relative_to(SKILLS.resolve()):
        return True
    return False


def plan(cand: Cand, ses: Ses, txt: str, repo: Path | None) -> tuple[Path, str, str]:
    if cand.kind == "global_agents":
        path = GLOBAL
        base = read(path)
        prompt = f"""
Update the target AGENTS.md with one minimal durable improvement.

Keep all existing content unless the new instruction overlaps and needs consolidation.
Do not invent repo-specific details that are not grounded in the conversation.
Return JSON only with this shape:
{{"target_path":"{path}","title":"{cand.title}","why":"{cand.why}","content":"full file content"}}

Improvement request:
{cand.instruction}

Current target file:
<<<FILE
{base}
FILE

Feedback transcript:
<<<TRANSCRIPT
{clip(txt, 18000)}
TRANSCRIPT
""".strip()
        data = run(prompt, f"{TITLE}: plan {ses.id} global")
        return path, base, str(data.get("content", ""))
    if cand.kind == "repo_agents":
        raw = cand.target_path or (str(repo) if repo else "")
        if not raw:
            raise ValueError("missing repo AGENTS target")
        path = Path(raw).expanduser()
        base = read(path)
        prompt = f"""
Update the target repo AGENTS.md with one minimal durable improvement.

Keep all existing content unless the new instruction overlaps and needs consolidation.
Do not add global instructions to a repo file unless they are genuinely repo-specific.
Return JSON only with this shape:
{{"target_path":"{path}","title":"{cand.title}","why":"{cand.why}","content":"full file content"}}

Improvement request:
{cand.instruction}

Current target file:
<<<FILE
{base}
FILE

Feedback transcript:
<<<TRANSCRIPT
{clip(txt, 18000)}
TRANSCRIPT
""".strip()
        data = run(prompt, f"{TITLE}: plan {ses.id} repo")
        return path, base, str(data.get("content", ""))
    name = cand.skill_name or cand.title
    path = SKILLS / slug(name) / "SKILL.md"
    skills = "\n".join(f"- {item[0]}: {item[1]}" for item in skill_list()) or "- none"
    prompt = f"""
Write a brand new OpenCode skill file.

Return JSON only with this shape:
{{"target_path":"{path}","title":"{cand.title}","why":"{cand.why}","content":"full SKILL.md content"}}

The skill must:
- use frontmatter with name and description,
- be concise and actionable,
- describe when to use the skill,
- include a workflow or guardrails when useful,
- avoid secrets and one-off details.

Skill name: {name}
Skill idea:
{cand.instruction}

Existing skills:
{skills}

Feedback transcript:
<<<TRANSCRIPT
{clip(txt, 18000)}
TRANSCRIPT
""".strip()
    data = run(prompt, f"{TITLE}: plan {ses.id} skill")
    return path, "", str(data.get("content", ""))


def add(db: sqlite3.Connection, ses: Ses, cand: Cand, path: Path, base: str, body: str, context_text: str, repo: Path | None) -> bool:
    target = path.expanduser().resolve()
    if not allowed(target):
        return False
    body = body.strip() + "\n"
    base = base if not base or base.endswith("\n") else base + "\n"
    if body == base or not body.strip():
        return False
    fingerprint = sha("\n".join((cand.kind, str(target), body)))
    row = one(db, "select status from insight where fingerprint = ?", (fingerprint,))
    if row:
        return False
    stamp = now()
    db.execute(
        """
        insert into insight(
          fingerprint, session_id, kind, title, why, instruction, skill_name, context_text, repo_path, target_path,
          base, body, base_hash, status, created_at, updated_at
        ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
        """,
        (
            fingerprint,
            ses.id,
            cand.kind,
            cand.title,
            cand.why,
            cand.instruction,
            cand.skill_name,
            context_text,
            str(repo) if repo else "",
            str(target),
            base,
            body,
            sha(base),
            stamp,
            stamp,
        ),
    )
    db.commit()
    return True


def pending(db: sqlite3.Connection) -> list[Item]:
    out: list[Item] = []
    for row in rows(
        db,
        """
        select id, fingerprint, session_id, kind, title, why, target_path,
               base, body, base_hash, status, instruction, skill_name, context_text, repo_path
        from insight
        where status = 'pending'
        order by created_at asc, id asc
        """,
    ):
        out.append(
            Item(
                row["id"],
                row["fingerprint"],
                row["session_id"],
                row["kind"],
                row["title"],
                row["why"],
                row["target_path"],
                row["base"],
                row["body"],
                row["base_hash"],
                row["status"],
                row["instruction"],
                row["skill_name"],
                row["context_text"],
                row["repo_path"],
            )
        )
    return out


def mark(db: sqlite3.Connection, item_id: int, status: str) -> None:
    db.execute("update insight set status = ?, updated_at = ? where id = ?", (status, now(), item_id))
    db.commit()


def replan_item(db: sqlite3.Connection, item: Item) -> bool:
    repo = Path(item.repo_path).expanduser() if item.repo_path else None
    cand = Cand(item.kind, item.title, item.why, item.instruction, item.skill_name, item.target_path)
    ses = Ses(item.session_id, item.title, item.repo_path or str(HOME), 0)
    try:
        path, base, body = plan(cand, ses, item.context_text, repo)
    except Exception:
        return False
    body = body.strip() + "\n"
    base = base if not base or base.endswith("\n") else base + "\n"
    if not body.strip() or body == base:
        mark(db, item.id, "stale")
        return False
    fingerprint = sha("\n".join((cand.kind, str(path.expanduser().resolve()), body)))
    row = one(db, "select id from insight where fingerprint = ? and id != ?", (fingerprint, item.id))
    if row:
        mark(db, item.id, "stale")
        return False
    db.execute(
        """
        update insight
        set fingerprint = ?, target_path = ?, base = ?, body = ?, base_hash = ?, updated_at = ?
        where id = ?
        """,
        (fingerprint, str(path.expanduser().resolve()), base, body, sha(base), now(), item.id),
    )
    db.commit()
    return True


def refresh_target(db: sqlite3.Connection, target_path: str, exclude_id: int | None = None) -> None:
    sql = (
        "select id, fingerprint, session_id, kind, title, why, target_path, base, body, base_hash, status, "
        "instruction, skill_name, context_text, repo_path from insight where status = 'pending' and target_path = ?"
    )
    args: tuple[object, ...] = (target_path,)
    if exclude_id is not None:
        sql += " and id != ?"
        args = (target_path, exclude_id)
    sql += " order by id asc"
    for row in rows(db, sql, args):
        replan_item(
            db,
            Item(
                row["id"],
                row["fingerprint"],
                row["session_id"],
                row["kind"],
                row["title"],
                row["why"],
                row["target_path"],
                row["base"],
                row["body"],
                row["base_hash"],
                row["status"],
                row["instruction"],
                row["skill_name"],
                row["context_text"],
                row["repo_path"],
            ),
        )


def apply(db: sqlite3.Connection, item: Item) -> bool:
    path = Path(item.target_path)
    cur = read(path)
    cur = cur if not cur or cur.endswith("\n") else cur + "\n"
    if sha(cur) != item.base_hash:
        if item.instruction and replan_item(db, item):
            fresh = one(
                db,
                "select id, fingerprint, session_id, kind, title, why, target_path, base, body, base_hash, status, instruction, skill_name, context_text, repo_path from insight where id = ?",
                (item.id,),
            )
            if fresh:
                return apply(
                    db,
                    Item(
                        fresh["id"],
                        fresh["fingerprint"],
                        fresh["session_id"],
                        fresh["kind"],
                        fresh["title"],
                        fresh["why"],
                        fresh["target_path"],
                        fresh["base"],
                        fresh["body"],
                        fresh["base_hash"],
                        fresh["status"],
                        fresh["instruction"],
                        fresh["skill_name"],
                        fresh["context_text"],
                        fresh["repo_path"],
                    ),
                )
        mark(db, item.id, "stale")
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(item.body, encoding="utf-8")
    mark(db, item.id, "accepted")
    return True


def trigger_review_if_possible(has_pending: bool) -> None:
    if not has_pending:
        return
    if not launch_review_background():
        schedule_review_retry()


def scan(
    notify_user: bool = True,
    limit: int | None = None,
    hours: int | None = DEFAULT_HOURS,
    process_limit: int | None = DEFAULT_PROCESS_LIMIT,
    time_budget_seconds: int | None = DEFAULT_TIME_BUDGET_SECONDS,
) -> int:
    ensure()
    new = 0
    started = time.monotonic()
    with state() as mem, opdb() as src:
        if notify_user and pending(mem):
            trigger_review_if_possible(True)
        items = recent(sessions(src), hours)
        if limit is not None:
            items = items[:limit]
        analyzed = 0
        for ses in items:
            if time_budget_seconds and time.monotonic() - started >= time_budget_seconds:
                break
            if skip_ses(ses):
                continue
            row = seen_row(mem, ses)
            msgs_in_ses = msgs(src, ses.id)
            last = latest_user(msgs_in_ses)
            txt = feedback(msgs_in_ses, row)
            digest = sha(txt)
            if seen(row, last):
                continue
            if not last:
                save_seen(mem, ses, digest, None, "skipped", "no user messages")
                continue
            if not txt.strip():
                save_seen(mem, ses, digest, last, "skipped", "no new user feedback since last marker")
                continue
            if not remember(txt):
                save_seen(mem, ses, digest, last, "skipped", "no durable memory hints in new user feedback")
                continue
            analyzed += 1
            repo = repo_hint(ses, tool_paths(src, ses.id, row))
            try:
                cands = ask_extract(ses, txt, repo)
            except Exception as err:
                save_seen(mem, ses, digest, last, "error", str(err))
                continue
            added = 0
            for cand in cands:
                try:
                    path, base, body = plan(cand, ses, txt, repo)
                except Exception:
                    continue
                if add(mem, ses, cand, path, base, body, txt, repo):
                    added += 1
            note = f"{added} pending insight(s)" if added else "no new insights"
            save_seen(mem, ses, digest, last, "scanned", note)
            new += added
            if notify_user and pending(mem):
                trigger_review_if_possible(True)
            if process_limit and analyzed >= process_limit:
                break
        total = len(pending(mem))
    if notify_user and total:
        trigger_review_if_possible(True)
    return new


def draw_patch(text: ScrolledText, patch: str) -> None:
    text.configure(state="normal")
    text.delete("1.0", END)
    for line in (patch or "(no diff)").splitlines(True):
        tag = "plain"
        if line.startswith("+++") or line.startswith("---"):
            tag = "file"
        elif line.startswith("@@"):
            tag = "hunk"
        elif line.startswith("+"):
            tag = "add"
        elif line.startswith("-"):
            tag = "del"
        text.insert(END, line, tag)
    text.configure(state="disabled")


def review() -> int:
    ensure()
    refresh_desktop_env()
    with state() as db:
        if not pending(db):
            print("No pending insights.")
            return 0

        idx = {"n": 0}
        root = Tk()
        root.title(TITLE)
        root.geometry("1200x820")
        root.configure(bg="#111827")
        text = ScrolledText(
            root,
            wrap="none",
            font=("monospace", 11),
            bg="#0b1220",
            fg="#d1d5db",
            insertbackground="#d1d5db",
            selectbackground="#1f2937",
            selectforeground="#f9fafb",
            relief="flat",
            borderwidth=0,
        )
        text.pack(fill=BOTH, expand=True, side=TOP)
        text.tag_config("plain", foreground="#d1d5db")
        text.tag_config("file", foreground="#c084fc")
        text.tag_config("hunk", foreground="#60a5fa")
        text.tag_config("add", foreground="#86efac")
        text.tag_config("del", foreground="#fca5a5")
        note = StringVar()
        Label(
            root,
            textvariable=note,
            anchor="w",
            justify="left",
            bg="#111827",
            fg="#e5e7eb",
            padx=10,
            pady=10,
        ).pack(fill=X, padx=8, pady=8)

        def current_items() -> list[Item]:
            return pending(db)

        def draw() -> None:
            items = current_items()
            if idx["n"] >= len(items):
                messagebox.showinfo(TITLE, "Done. No more pending insights.")
                root.destroy()
                return
            item = items[idx["n"]]
            note.set(
                f"{idx['n'] + 1}/{len(items)}  {item.title}\n"
                f"target: {item.target_path}\n"
                f"why: {item.why}\n"
                f"session: {item.session_id}"
            )
            patch = diff(item.target_path, item.base, item.body)
            draw_patch(text, patch)

        def step(advance: bool = False) -> None:
            items = current_items()
            if advance:
                idx["n"] += 1
            if idx["n"] >= len(items) and idx["n"] > 0:
                idx["n"] = len(items) - 1
            draw()

        def accept() -> None:
            items = current_items()
            item = items[idx["n"]]
            if apply(db, item):
                refresh_target(db, item.target_path, item.id)
                step()
                return
            messagebox.showwarning(TITLE, f"Target changed since proposal creation. Marked stale:\n{item.target_path}")
            step()

        def reject() -> None:
            items = current_items()
            item = items[idx["n"]]
            mark(db, item.id, "rejected")
            step()

        def later() -> None:
            root.destroy()

        bar = Frame(root, bg="#111827")
        bar.pack(fill=X)
        btn = {
            "bg": "#1f2937",
            "fg": "#f9fafb",
            "activebackground": "#374151",
            "activeforeground": "#f9fafb",
            "relief": "flat",
            "padx": 14,
            "pady": 8,
        }
        Button(bar, text="Accept", command=accept, **btn).pack(side=LEFT, padx=8, pady=8)
        Button(bar, text="Reject", command=reject, **btn).pack(side=LEFT, padx=8, pady=8)
        Button(bar, text="Later", command=later, **btn).pack(side=RIGHT, padx=8, pady=8)
        root.bind("a", lambda _event: accept())
        root.bind("r", lambda _event: reject())
        root.bind("q", lambda _event: later())
        draw()
        root.mainloop()
    return 0


def review_retry(attempts: int, interval_seconds: int) -> int:
    ensure()
    for attempt in range(max(attempts, 1)):
        with state() as db:
            has_pending = bool(pending(db))
        if not has_pending or review_running():
            return 0
        if launch_review_background():
            return 0
        if attempt < attempts - 1:
            time.sleep(max(interval_seconds, 1))
    return 0


def install(spec: str) -> None:
    ensure()
    lines = ["# Generated by opencode-memory-review"]
    for key in ("DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "XAUTHORITY"):
        val = os.environ.get(key)
        if val:
            lines.append(f"export {key}={shlex.quote(val)}")
    ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")
    WRAP.write_text(
        f"#!/usr/bin/env bash\nset -euo pipefail\nexec python3 {shlex.quote(str(SCRIPT))} \"$@\"\n",
        encoding="utf-8",
    )
    WRAP.chmod(0o755)
    cur = subprocess.run(["crontab", "-l"], capture_output=True, text=True, check=False)
    body = cur.stdout if cur.returncode == 0 else ""
    kept: list[str] = []
    skip = False
    for line in body.splitlines():
        if line.strip() == MARK_A:
            skip = True
            continue
        if line.strip() == MARK_B:
            skip = False
            continue
        if not skip:
            kept.append(line)
    kept.extend(
        [
            MARK_A,
            f"PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:{HOME}/.local/bin:{HOME}/.bun/bin",
            f"{spec} . \"$HOME/.config/opencode-memory-review/desktop-env.sh\" && {shlex.quote(str(WRAP))} scan --hours {DEFAULT_HOURS} >> \"$HOME/.local/share/opencode-memory-review/cron.log\" 2>&1",
            MARK_B,
        ]
    )
    data = "\n".join(line for line in kept if line.strip() or line == "") + "\n"
    subprocess.run(["crontab", "-"], input=data, text=True, check=True)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Review durable AGENTS/skill insights from OpenCode sessions.")
    sub = p.add_subparsers(dest="cmd", required=True)

    scan_p = sub.add_parser("scan", help="scan new OpenCode sessions")
    scan_p.add_argument("--no-notify", action="store_true", help="do not open the review window after the scan")
    scan_p.add_argument("--limit", type=int, help="scan only the newest N sessions")
    scan_p.add_argument("--hours", type=int, default=DEFAULT_HOURS, help="only scan conversations updated in the last N hours; use 0 to scan all")
    scan_p.add_argument("--process-limit", type=int, default=DEFAULT_PROCESS_LIMIT, help="maximum number of feedback-bearing conversations to analyze per run; use 0 for no limit")
    scan_p.add_argument("--time-budget-seconds", type=int, default=DEFAULT_TIME_BUDGET_SECONDS, help="maximum scan runtime per run before yielding; use 0 for no limit")

    sub.add_parser("review", help="review pending insights")
    retry_p = sub.add_parser("review-retry", help="retry opening the review window later")
    retry_p.add_argument("--attempts", type=int, default=DEFAULT_REVIEW_RETRY_ATTEMPTS)
    retry_p.add_argument("--interval-seconds", type=int, default=DEFAULT_REVIEW_RETRY_INTERVAL_SECONDS)

    ins = sub.add_parser("install-cron", help="install the local cron entry")
    ins.add_argument("--spec", default=DEFAULT_CRON, help="cron schedule")

    sub.add_parser("status", help="show pending insight counts")
    return p


def status() -> int:
    ensure()
    with state() as db:
        vals = rows(db, "select status, count(*) as n from insight group by status order by status asc")
    if not vals:
        print("No insights recorded yet.")
        return 0
    for row in vals:
        print(f"{row['status']}: {row['n']}")
    return 0


def main(argv: list[str]) -> int:
    args = parser().parse_args(argv)
    if args.cmd == "scan":
        process_limit = None if args.process_limit == 0 else args.process_limit
        time_budget_seconds = None if args.time_budget_seconds == 0 else args.time_budget_seconds
        new = scan(not args.no_notify, args.limit, args.hours, process_limit, time_budget_seconds)
        print(f"New insights: {new}")
        return 0
    if args.cmd == "review":
        return review()
    if args.cmd == "review-retry":
        return review_retry(args.attempts, args.interval_seconds)
    if args.cmd == "install-cron":
        install(args.spec)
        print(f"Installed cron entry with schedule: {args.spec}")
        return 0
    if args.cmd == "status":
        return status()
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
