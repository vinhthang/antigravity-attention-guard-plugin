import os
import sqlite3
import time
from contextlib import closing

SCHEMA_VERSION = 3


class LedgerConnection(sqlite3.Connection):
    def execute(self, sql, *args):
        clean = sql.strip().rstrip(";").lower()
        if clean == "pragma case_sensitive_like":
            cur = super().execute("SELECT ('a' LIKE 'A')")
            row = cur.fetchone()
            val = 1 if (row and row[0] == 0) else 0
            return super().execute(f"SELECT {val}")
        return super().execute(sql, *args)


class Ledger:
    def __init__(self, db_path=None):
        if db_path is None:
            base_dir = os.environ.get("AGY_APP_DATA_DIR") or os.path.expanduser("~/.gemini/antigravity")
            self.db_path = os.path.join(base_dir, "attention_guard.db")
        else:
            self.db_path = db_path
        dir_name = os.path.dirname(self.db_path)
        if dir_name:
            os.makedirs(dir_name, exist_ok=True)
        self._init_db()

    def _get_connection(self):
        conn = sqlite3.connect(self.db_path, timeout=5.0, factory=LedgerConnection)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA case_sensitive_like = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _init_db(self):
        with closing(self._get_connection()) as conn, conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version >= SCHEMA_VERSION and conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'"
            ).fetchone():
                return

            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS events (
                    event_id TEXT PRIMARY KEY,
                    type TEXT,
                    payload TEXT,
                    created_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_events_type_created ON events(type, created_at);
                CREATE INDEX IF NOT EXISTS idx_events_created_at ON events(created_at);
                """
            )
            if version < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def prune(self, retention_seconds: float = 7 * 86400, transient_retention_seconds: float = 86400) -> dict:
        now = time.time()
        with closing(self._get_connection()) as conn, conn:
            cur1 = conn.execute(
                "DELETE FROM events WHERE type IN ('SUBAGENT_COMMAND', 'SUBAGENT_FILE_EDIT') AND created_at < ?",
                (now - transient_retention_seconds,),
            )
            cur2 = conn.execute(
                "DELETE FROM events WHERE created_at < ?",
                (now - retention_seconds,),
            )
            tokens_deleted = 0
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tokens'").fetchone():
                tokens_deleted = conn.execute(
                    "DELETE FROM tokens WHERE created_at < ?",
                    (now - retention_seconds,),
                ).rowcount
            return {
                "events_deleted": cur1.rowcount + cur2.rowcount,
                "tokens_deleted": tokens_deleted,
            }

    def _prune_opportunistically(self, min_interval_seconds: float = 3600.0):
        marker = f"{self.db_path}.last_prune"
        try:
            if os.path.exists(marker):
                mtime = os.path.getmtime(marker)
                if (time.time() - mtime) < min_interval_seconds:
                    return
            self.prune()
            with open(marker, "w", encoding="utf-8") as f:
                f.write(str(time.time()))
        except (OSError, sqlite3.Error):
            return

    def insert_event(self, actor_id, turn_id, hook_type, execution_idx, work_id, event_type, payload=""):
        self._prune_opportunistically()
        event_id = f"{actor_id}_{turn_id}_{hook_type}_{execution_idx}_{work_id}_{event_type}"
        now = time.time()
        with closing(self._get_connection()) as conn, conn:
            try:
                conn.execute(
                    "INSERT INTO events (event_id, type, payload, created_at) VALUES (?, ?, ?, ?)",
                    (event_id, event_type, payload, now),
                )
                return True
            except sqlite3.IntegrityError:
                return False
