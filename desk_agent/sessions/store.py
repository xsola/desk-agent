import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from desk_agent.contracts import Message

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, workspace TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
    titled INTEGER NOT NULL DEFAULT 0, updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    summary TEXT NOT NULL DEFAULT '', summary_through INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
    status TEXT NOT NULL, started TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    ended TEXT, detail TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS messages (
    seq INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
    run_id TEXT NOT NULL REFERENCES runs(id), payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_by_session ON messages(session_id, seq);
CREATE INDEX IF NOT EXISTS runs_by_session ON runs(session_id, started);
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
    content TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS history_archives (
    id INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
    through_seq INTEGER NOT NULL, summary TEXT NOT NULL, inputs TEXT NOT NULL,
    UNIQUE(session_id, through_seq)
);
CREATE TABLE IF NOT EXISTS history_chunks (
    archive_id INTEGER NOT NULL REFERENCES history_archives(id), content TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run_controls (
    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
    kind TEXT NOT NULL, content TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS controls_by_run ON run_controls(run_id, id);
CREATE TABLE IF NOT EXISTS dispatched_calls (
    run_id TEXT NOT NULL REFERENCES runs(id), call_id TEXT NOT NULL,
    PRIMARY KEY(run_id, call_id)
);
CREATE TABLE IF NOT EXISTS tracked_runs (run_id TEXT PRIMARY KEY REFERENCES runs(id));
"""


class SessionBusy(Exception):
    pass


class SessionStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_dir = path.parent / "locks"
        self.lock_dir.mkdir(exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript(SCHEMA)
        with self.db:
            self.db.execute("CREATE INDEX IF NOT EXISTS messages_by_run ON messages(run_id, seq)")
            if self.db.execute("PRAGMA user_version").fetchone()[0] == 0:
                for row in self.db.execute(
                    "SELECT session_id, id, status FROM runs WHERE ended IS NOT NULL"
                ):
                    self._archive_outcome(row["session_id"], row["id"], row["status"])
                self.db.execute("PRAGMA user_version = 1")

    def close(self) -> None:
        self.db.close()

    def create(self, workspace: Path) -> str:
        session_id = uuid4().hex[:12]
        with self.db:
            self.db.execute(
                "INSERT INTO sessions(id, workspace) VALUES (?, ?)", (session_id, str(workspace))
            )
        return session_id

    def get(self, session_id: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()

    def list_sessions(self) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM sessions ORDER BY updated DESC, rowid DESC"
        ).fetchall()

    @contextmanager
    def hold(self, session_id: str):
        # Keep the file in place so every process locks the same underlying file.
        with (self.lock_dir / f"{session_id}.lock").open("ab+") as handle:
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise SessionBusy("This session is open in another process.") from None
            yield

    def start_run(self, session_id: str, request: str, *, track_dispatch: bool = False) -> str:
        run_id = uuid4().hex
        with self.db:
            self.db.execute(
                "INSERT INTO runs(id, session_id, status) VALUES (?, ?, 'running')",
                (run_id, session_id),
            )
            if track_dispatch:
                self.db.execute("INSERT INTO tracked_runs VALUES (?)", (run_id,))
            self._insert(session_id, run_id, {"role": "user", "content": request})
            self.db.execute(
                "UPDATE sessions SET updated = CURRENT_TIMESTAMP, "
                "title = CASE WHEN title = '' THEN ? ELSE title END WHERE id = ?",
                (" ".join(request.split())[:45], session_id),
            )
        return run_id

    def _insert(self, session_id: str, run_id: str, message: Message) -> None:
        self.db.execute(
            "INSERT INTO messages(session_id, run_id, payload) VALUES (?, ?, ?)",
            (session_id, run_id, json.dumps(message, ensure_ascii=False)),
        )

    def append(self, session_id: str, run_id: str, message: Message) -> None:
        with self.db:
            self._insert(session_id, run_id, message)

    def mark_dispatched(self, run_id: str, call_id: str) -> None:
        with self.db:
            self.db.execute("INSERT INTO dispatched_calls VALUES (?, ?)", (run_id, call_id))

    def submit_control(self, session_id: str, kind: str, content: str) -> bool:
        with self.db:
            result = self.db.execute(
                "INSERT INTO run_controls(run_id, kind, content) "
                "SELECT id, ?, ? FROM runs WHERE session_id = ? AND status = 'running' "
                "ORDER BY rowid DESC LIMIT 1",
                (kind, content, session_id),
            )
        return result.rowcount == 1

    def controls(self, run_id: str, after: int) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT id, kind, content FROM run_controls WHERE run_id = ? AND id > ? ORDER BY id",
            (run_id, after),
        ).fetchall()

    def seal_run(self, run_id: str, after: int) -> bool:
        with self.db:
            result = self.db.execute(
                "UPDATE runs SET status = 'finishing' WHERE id = ? AND status = 'running' "
                "AND NOT EXISTS (SELECT 1 FROM run_controls WHERE run_id = ? AND id > ?)",
                (run_id, run_id, after),
            )
        return result.rowcount == 1

    def run_messages(self, run_id: str) -> list[Message]:
        rows = self.db.execute(
            "SELECT payload FROM messages WHERE run_id = ? ORDER BY seq",
            (run_id,),
        )
        return [json.loads(row["payload"]) for row in rows]

    def history(self, session_id: str, after: int = 0) -> list[tuple[int, Message]]:
        rows = self.db.execute(
            "SELECT seq, payload FROM messages WHERE session_id = ? AND seq > ? ORDER BY seq",
            (session_id, after),
        )
        return [(row["seq"], json.loads(row["payload"])) for row in rows]

    def latest_request(self, session_id: str) -> tuple[int, Message] | None:
        row = self.db.execute(
            "SELECT seq, payload FROM messages WHERE session_id = ? "
            "AND json_extract(payload, '$.role') = 'user' ORDER BY seq DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        return (row["seq"], json.loads(row["payload"])) if row else None

    def recent_conversation(self, session_id: str) -> list[Message]:
        rows = self.db.execute(
            "SELECT payload FROM messages WHERE session_id = ? AND ("
            "json_extract(payload, '$.role') = 'user' OR "
            "(json_extract(payload, '$.role') = 'assistant' "
            "AND json_type(payload, '$.tool_calls') IS NULL)) ORDER BY seq DESC LIMIT 4",
            (session_id,),
        ).fetchall()
        return [json.loads(row["payload"]) for row in reversed(rows)]

    def finish(
        self,
        session_id: str,
        run_id: str,
        status: str,
        detail: str = "",
        answer: Message | None = None,
    ) -> None:
        with self.db:
            if answer is not None:
                self._insert(session_id, run_id, answer)
            self.db.execute(
                "UPDATE runs SET status = ?, detail = ?, ended = CURRENT_TIMESTAMP WHERE id = ?",
                (status, detail, run_id),
            )
            self.db.execute(
                "UPDATE sessions SET updated = CURRENT_TIMESTAMP WHERE id = ?", (session_id,)
            )

            if answer is not None:
                self._archive_outcome(session_id, run_id, status)

    def _archive_outcome(self, session_id: str, run_id: str, status: str) -> None:
        last = self.db.execute(
            "SELECT seq, payload FROM messages WHERE run_id = ? ORDER BY seq DESC LIMIT 1",
            (run_id,),
        ).fetchone()
        if last is None or status not in {"completed", "incomplete", "timeout"}:
            return
        answer = json.loads(last["payload"])
        if answer["role"] != "assistant" or answer.get("tool_calls") or not answer.get("content"):
            return
        inputs = [
            row[0]
            for row in self.db.execute(
                "SELECT json_extract(payload, '$.content') FROM messages WHERE run_id = ? "
                "AND json_extract(payload, '$.role') = 'user' ORDER BY seq",
                (run_id,),
            )
        ]
        # Negative keys distinguish final outcomes from compaction checkpoints at the same seq.
        self._archive(session_id, -last["seq"], f"{status}: {answer['content']}", inputs)

    def run_count(self, session_id: str) -> int:
        return self.db.execute(
            "SELECT COUNT(*) FROM runs WHERE session_id = ?", (session_id,)
        ).fetchone()[0]

    def last_run(self, session_id: str) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT * FROM runs WHERE session_id = ? ORDER BY rowid DESC LIMIT 1",
            (session_id,),
        ).fetchone()

    def recover(self, session_id: str) -> str | None:
        run = self.last_run(session_id)
        if run is None or run["status"] not in {"running", "finishing"}:
            return None
        detail = "Previous run was interrupted. Inspect state before repeating actions."
        self.close_pending_calls(session_id, run["id"], detail)
        self.finish(session_id, run["id"], "interrupted", detail)
        return detail

    def close_pending_calls(self, session_id: str, run_id: str, reason: str) -> None:
        pending: dict[str, str] = {}
        rows = self.db.execute(
            "SELECT payload FROM messages WHERE run_id = ? ORDER BY seq", (run_id,)
        )
        for row in rows:
            message = json.loads(row["payload"])
            for call in message.get("tool_calls", []):
                pending[call["id"]] = call["function"]["name"]
            if message["role"] == "tool":
                pending.pop(message["tool_call_id"], None)
        tracked = self.db.execute(
            "SELECT 1 FROM tracked_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        dispatched = {
            row["call_id"]
            for row in self.db.execute(
                "SELECT call_id FROM dispatched_calls WHERE run_id = ?", (run_id,)
            )
        }
        with self.db:
            for call_id, name in pending.items():
                self._insert(
                    session_id,
                    run_id,
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": json.dumps(
                            {
                                "tool": name,
                                "status": (
                                    "outcome_unknown"
                                    if not tracked or call_id in dispatched
                                    else "not_executed"
                                ),
                                "message": reason,
                            }
                        ),
                    },
                )

    def save_summary(
        self, session_id: str, through: int, summary: str, inputs: list[str] | None = None
    ) -> None:
        with self.db:
            self.db.execute(
                "UPDATE sessions SET summary = ?, summary_through = ? WHERE id = ?",
                (summary, through, session_id),
            )
            if inputs is not None:
                self._archive(session_id, through, summary, inputs)

    def _archive(self, session_id: str, through: int, summary: str, inputs: list[str]) -> None:
        archive = self.db.execute(
            "INSERT OR IGNORE INTO history_archives(session_id, through_seq, summary, "
            "inputs) VALUES (?, ?, ?, ?)",
            (session_id, through, summary, json.dumps(inputs, ensure_ascii=False)),
        )
        if archive.rowcount:
            self.db.executemany(
                "INSERT INTO history_chunks VALUES (?, ?)",
                (
                    (archive.lastrowid, text[i : i + 560])
                    for text in [summary, *inputs]
                    for i in range(0, len(text), 480)
                ),
            )

    def archive_chunks(self, exclude: str) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT a.id, c.content FROM history_chunks c "
            "JOIN history_archives a ON a.id = c.archive_id WHERE a.session_id != ? "
            "ORDER BY c.rowid DESC LIMIT 3000",
            (exclude,),
        ).fetchall()

    def archive(self, archive_id: int) -> sqlite3.Row:
        return self.db.execute(
            "SELECT * FROM history_archives WHERE id = ?", (archive_id,)
        ).fetchone()

    def save_title(self, session_id: str, title: str) -> None:
        with self.db:
            self.db.execute(
                "UPDATE sessions SET title = ?, titled = 1 WHERE id = ? AND titled = 0",
                (title, session_id),
            )

    def remember(self, session_id: str, content: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO memories(session_id, content) VALUES (?, ?)",
                (session_id, content),
            )

    def memory_rows(self, exclude: str, limit: int = 500) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT id, session_id, content FROM memories WHERE session_id != ? "
            "ORDER BY id DESC LIMIT ?",
            (exclude, limit),
        ).fetchall()
