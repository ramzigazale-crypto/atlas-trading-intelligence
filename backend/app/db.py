"""SQLite memory layer (Phase 3): candle history store + decision tracker.

Stdlib ``sqlite3`` only — no new dependencies. Path from ATLAS_DB_PATH
(default ``data/atlas.db`` relative to the backend working directory;
``:memory:`` for tests). Render free has an ephemeral disk, so this DB
resets on redeploy/restart unless a persistent disk is attached; the
code tolerates that (and any unreadable/unwritable path) by degrading
to an explicit unavailable state instead of crashing requests. An
external Postgres via DATABASE_URL is documented in the README as a
future option; it is not implemented (SQLite is the supported store).

Tables:
- candles: every provider fetch is upserted here by the market layer
  (no extra credits), keyed (symbol, asset_class, interval, ts).
- decisions: every generated Decision Center report (analysis +
  scanner), deduplicated, with simulated outcome fields scored later
  from stored candles. Actual-trade fields exist but stay empty —
  ATLAS never executes and no actual trades are recorded.
- seed_log: history seeding idempotence (per symbol/interval).
- meta: small key/value ledger (e.g. seed credits spent per day).

Closed decision outcomes are never rewritten: outcome updates are
guarded by ``WHERE outcome = 'open'`` in SQL. If a correction were
ever needed it would be an append-only ``correction_note`` update, not
a rewrite of the scored fields (documented policy; no code path does
this today).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS candles (
    symbol TEXT NOT NULL,
    asset_class TEXT NOT NULL,
    interval TEXT NOT NULL,
    ts INTEGER NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL,
    complete INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (symbol, asset_class, interval, ts)
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key TEXT NOT NULL,
    symbol TEXT NOT NULL,
    asset_class TEXT NOT NULL,
    decision TEXT NOT NULL,
    direction TEXT,
    setup_type TEXT NOT NULL,
    setup_state TEXT,
    market_regime TEXT,
    source TEXT NOT NULL,
    simulated INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL,
    last_seen_at INTEGER NOT NULL,
    seen_count INTEGER NOT NULL DEFAULT 1,
    primary_timeframe TEXT,
    timeframes TEXT NOT NULL DEFAULT '[]',
    entry_low REAL,
    entry_high REAL,
    entry_reference REAL,
    stop_loss REAL,
    tp1 REAL,
    tp2 REAL,
    tp3 REAL,
    planned_net_rr_tp1 REAL,
    evidence_score INTEGER,
    evidence_summary TEXT,
    reviewer_verdict TEXT,
    data_freshness TEXT,
    outcome TEXT NOT NULL DEFAULT 'open',
    activated_at INTEGER,
    closed_at INTEGER,
    scoring_interval TEXT,
    candles_scored INTEGER,
    subsequent_return_pct REAL,
    mfe_r REAL,
    mae_r REAL,
    mfe_pct REAL,
    mae_pct REAL,
    tp1_hit INTEGER,
    tp2_hit INTEGER,
    tp3_hit INTEGER,
    sl_hit INTEGER,
    realized_r REAL,
    actual_entry REAL,
    actual_exit REAL,
    actual_pnl REAL,
    correction_note TEXT
);
CREATE INDEX IF NOT EXISTS idx_decisions_dedupe
    ON decisions (dedupe_key, created_at);
CREATE INDEX IF NOT EXISTS idx_decisions_symbol
    ON decisions (symbol, outcome);
CREATE TABLE IF NOT EXISTS seed_log (
    symbol TEXT NOT NULL,
    asset_class TEXT NOT NULL,
    interval TEXT NOT NULL,
    seeded_at INTEGER NOT NULL,
    candles_stored INTEGER NOT NULL DEFAULT 0,
    credits INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (symbol, asset_class, interval)
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_DECISION_COLUMNS = [
    "id", "dedupe_key", "symbol", "asset_class", "decision", "direction",
    "setup_type", "setup_state", "market_regime", "source", "simulated",
    "created_at", "last_seen_at", "seen_count", "primary_timeframe",
    "timeframes", "entry_low", "entry_high", "entry_reference",
    "stop_loss", "tp1", "tp2", "tp3", "planned_net_rr_tp1",
    "evidence_score", "evidence_summary", "reviewer_verdict",
    "data_freshness", "outcome", "activated_at", "closed_at",
    "scoring_interval", "candles_scored", "subsequent_return_pct",
    "mfe_r", "mae_r", "mfe_pct", "mae_pct", "tp1_hit", "tp2_hit",
    "tp3_hit", "sl_hit", "realized_r", "actual_entry", "actual_exit",
    "actual_pnl", "correction_note",
]


def _epoch(moment: datetime) -> int:
    return int(moment.timestamp())


def _dt(epoch: int | float | None) -> datetime | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, tz=timezone.utc)


class AtlasDB:
    """Thread-safe SQLite store; lazy connect so importing the app has
    no filesystem side effects. All methods degrade to empty/no-op
    when the DB cannot be opened (``available`` False + ``error``)."""

    def __init__(self, path: str | Path | None = "data/atlas.db"):
        self.path = str(path) if path else ":memory:"
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self.available = True
        self.error: str | None = None

    def _connect(self) -> sqlite3.Connection | None:
        if self._conn is not None:
            return self._conn
        if not self.available:
            return None
        try:
            if self.path != ":memory:":
                Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.executescript(_SCHEMA)
            conn.commit()
            self._conn = conn
            return conn
        except (OSError, sqlite3.Error) as exc:
            self.available = False
            self.error = f"{type(exc).__name__}: {exc}"
            return None

    def status(self) -> dict:
        with self._lock:
            conn = self._connect()
            counts = {}
            if conn is not None:
                try:
                    counts = {
                        "candles": conn.execute(
                            "SELECT COUNT(*) FROM candles").fetchone()[0],
                        "decisions": conn.execute(
                            "SELECT COUNT(*) FROM decisions").fetchone()[0],
                    }
                except sqlite3.Error:
                    counts = {}
            return {
                "available": conn is not None,
                "path": self.path,
                "error": self.error,
                "ephemeral_note": (
                    "SQLite on the local disk; on Render free the disk "
                    "is ephemeral and this store resets on redeploy/"
                    "restart unless a persistent disk is attached."),
                **counts,
            }

    # -- candles ---------------------------------------------------------
    def upsert_candles(self, symbol: str, asset_class: str, interval: str,
                       candles: list[dict]) -> int:
        """Insert/update candles; returns rows written. Idempotent:
        re-fetching the same series updates in place, never duplicates."""
        if not candles:
            return 0
        rows = []
        for candle in candles:
            moment = candle["datetime"]
            rows.append((
                symbol.upper(), asset_class, interval, _epoch(moment),
                float(candle["open"]), float(candle["high"]),
                float(candle["low"]), float(candle["close"]),
                (float(candle["volume"])
                 if candle.get("volume") is not None else None),
                1 if candle.get("complete", True) else 0,
            ))
        with self._lock:
            conn = self._connect()
            if conn is None:
                return 0
            try:
                conn.executemany(
                    "INSERT INTO candles (symbol, asset_class, interval, "
                    "ts, open, high, low, close, volume, complete) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (symbol, asset_class, interval, ts) "
                    "DO UPDATE SET open=excluded.open, high=excluded.high, "
                    "low=excluded.low, close=excluded.close, "
                    "volume=excluded.volume, complete=excluded.complete",
                    rows)
                conn.commit()
                return len(rows)
            except sqlite3.Error:
                return 0

    def get_candles(self, symbol: str, asset_class: str, interval: str,
                    limit: int | None = None,
                    after: datetime | None = None) -> list[dict]:
        """Stored candles ascending. ``limit`` keeps the newest N."""
        with self._lock:
            conn = self._connect()
            if conn is None:
                return []
            query = ("SELECT ts, open, high, low, close, volume, complete "
                     "FROM candles WHERE symbol=? AND asset_class=? "
                     "AND interval=?")
            params: list = [symbol.upper(), asset_class, interval]
            if after is not None:
                query += " AND ts > ?"
                params.append(_epoch(after))
            query += " ORDER BY ts DESC"
            if limit is not None:
                query += " LIMIT ?"
                params.append(int(limit))
            try:
                rows = conn.execute(query, params).fetchall()
            except sqlite3.Error:
                return []
        candles = [{
            "datetime": _dt(row["ts"]), "open": row["open"],
            "high": row["high"], "low": row["low"], "close": row["close"],
            "volume": row["volume"], "complete": bool(row["complete"]),
        } for row in rows]
        candles.reverse()
        return candles

    def candle_stats(self, symbol: str, asset_class: str,
                     interval: str) -> dict:
        with self._lock:
            conn = self._connect()
            if conn is None:
                return {"count": 0, "earliest_at": None, "latest_at": None}
            try:
                row = conn.execute(
                    "SELECT COUNT(*) AS n, MIN(ts) AS lo, MAX(ts) AS hi "
                    "FROM candles WHERE symbol=? AND asset_class=? "
                    "AND interval=?",
                    (symbol.upper(), asset_class, interval)).fetchone()
            except sqlite3.Error:
                return {"count": 0, "earliest_at": None, "latest_at": None}
        return {"count": row["n"], "earliest_at": _dt(row["lo"]),
                "latest_at": _dt(row["hi"])}

    def stored_intervals(self, symbol: str, asset_class: str) -> dict:
        """{interval: count} for everything stored for an asset."""
        with self._lock:
            conn = self._connect()
            if conn is None:
                return {}
            try:
                rows = conn.execute(
                    "SELECT interval, COUNT(*) AS n FROM candles "
                    "WHERE symbol=? AND asset_class=? GROUP BY interval",
                    (symbol.upper(), asset_class)).fetchall()
            except sqlite3.Error:
                return {}
        return {row["interval"]: row["n"] for row in rows}

    # -- seed log / meta ---------------------------------------------------
    def seed_state(self, symbol: str, asset_class: str,
                   interval: str) -> dict | None:
        with self._lock:
            conn = self._connect()
            if conn is None:
                return None
            try:
                row = conn.execute(
                    "SELECT seeded_at, candles_stored, credits FROM "
                    "seed_log WHERE symbol=? AND asset_class=? AND "
                    "interval=?",
                    (symbol.upper(), asset_class, interval)).fetchone()
            except sqlite3.Error:
                return None
        if row is None:
            return None
        return {"seeded_at": _dt(row["seeded_at"]),
                "candles_stored": row["candles_stored"],
                "credits": row["credits"]}

    def record_seed(self, symbol: str, asset_class: str, interval: str,
                    seeded_at: datetime, candles_stored: int,
                    credits: int) -> None:
        with self._lock:
            conn = self._connect()
            if conn is None:
                return
            try:
                conn.execute(
                    "INSERT INTO seed_log (symbol, asset_class, interval, "
                    "seeded_at, candles_stored, credits) "
                    "VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (symbol, asset_class, interval) DO UPDATE "
                    "SET seeded_at=excluded.seeded_at, "
                    "candles_stored=excluded.candles_stored, "
                    "credits=excluded.credits",
                    (symbol.upper(), asset_class, interval,
                     _epoch(seeded_at), candles_stored, credits))
                conn.commit()
            except sqlite3.Error:
                pass

    def meta_get(self, key: str) -> str | None:
        with self._lock:
            conn = self._connect()
            if conn is None:
                return None
            try:
                row = conn.execute("SELECT value FROM meta WHERE key=?",
                                   (key,)).fetchone()
            except sqlite3.Error:
                return None
        return row["value"] if row else None

    def meta_set(self, key: str, value: str) -> None:
        with self._lock:
            conn = self._connect()
            if conn is None:
                return
            try:
                conn.execute(
                    "INSERT INTO meta (key, value) VALUES (?, ?) "
                    "ON CONFLICT (key) DO UPDATE SET value=excluded.value",
                    (key, value))
                conn.commit()
            except sqlite3.Error:
                pass

    # -- decisions ---------------------------------------------------------
    def record_decision(self, record: dict, dedupe_window_seconds: float,
                        now: datetime) -> dict:
        """Insert a decision, or touch last_seen/seen_count when the
        same dedupe_key was already recorded within the window and is
        still open/not_scored (a closed setup that re-forms is a new
        row). Returns {id, deduplicated}."""
        with self._lock:
            conn = self._connect()
            if conn is None:
                return {"id": None, "deduplicated": False,
                        "available": False}
            try:
                row = conn.execute(
                    "SELECT id, created_at, outcome FROM decisions "
                    "WHERE dedupe_key=? ORDER BY created_at DESC LIMIT 1",
                    (record["dedupe_key"],)).fetchone()
                if row is not None \
                        and row["outcome"] in ("open", "not_scored") \
                        and _epoch(now) - row["created_at"] \
                        <= dedupe_window_seconds:
                    conn.execute(
                        "UPDATE decisions SET last_seen_at=?, "
                        "seen_count=seen_count+1 WHERE id=?",
                        (_epoch(now), row["id"]))
                    conn.commit()
                    return {"id": row["id"], "deduplicated": True,
                            "available": True}
                columns = [c for c in _DECISION_COLUMNS
                           if c != "id" and c in record]
                placeholders = ", ".join("?" for _ in columns)
                cursor = conn.execute(
                    f"INSERT INTO decisions ({', '.join(columns)}) "
                    f"VALUES ({placeholders})",
                    [record[c] for c in columns])
                conn.commit()
                return {"id": cursor.lastrowid, "deduplicated": False,
                        "available": True}
            except sqlite3.Error:
                return {"id": None, "deduplicated": False,
                        "available": False}

    def list_decisions(self, symbol: str | None = None,
                       outcome: str | None = None,
                       limit: int | None = None) -> list[dict]:
        with self._lock:
            conn = self._connect()
            if conn is None:
                return []
            query = f"SELECT {', '.join(_DECISION_COLUMNS)} FROM decisions"
            clauses, params = [], []
            if symbol:
                clauses.append("symbol=?")
                params.append(symbol.upper())
            if outcome:
                clauses.append("outcome=?")
                params.append(outcome)
            if clauses:
                query += " WHERE " + " AND ".join(clauses)
            query += " ORDER BY created_at DESC, id DESC"
            if limit is not None:
                query += " LIMIT ?"
                params.append(int(limit))
            try:
                rows = conn.execute(query, params).fetchall()
            except sqlite3.Error:
                return []
        return [self._decision_dict(row) for row in rows]

    @staticmethod
    def _decision_dict(row: sqlite3.Row) -> dict:
        item = {column: row[column] for column in _DECISION_COLUMNS}
        item["simulated"] = bool(item["simulated"])
        for field in ("created_at", "last_seen_at", "activated_at",
                      "closed_at"):
            item[field] = _dt(item[field])
        for field in ("tp1_hit", "tp2_hit", "tp3_hit", "sl_hit"):
            item[field] = (None if item[field] is None
                           else bool(item[field]))
        try:
            item["timeframes"] = json.loads(item["timeframes"] or "[]")
        except ValueError:
            item["timeframes"] = []
        return item

    def update_outcome(self, decision_id: int, fields: dict) -> bool:
        """Score an open decision. The WHERE outcome='open' guard makes
        closed outcomes immutable (never rewritten)."""
        allowed = {
            "outcome", "activated_at", "closed_at", "scoring_interval",
            "candles_scored", "subsequent_return_pct", "mfe_r", "mae_r",
            "mfe_pct", "mae_pct", "tp1_hit", "tp2_hit", "tp3_hit",
            "sl_hit", "realized_r",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return False
        for field in ("activated_at", "closed_at"):
            if isinstance(updates.get(field), datetime):
                updates[field] = _epoch(updates[field])
        for field in ("tp1_hit", "tp2_hit", "tp3_hit", "sl_hit"):
            if updates.get(field) is not None:
                updates[field] = 1 if updates[field] else 0
        assignments = ", ".join(f"{k}=?" for k in updates)
        with self._lock:
            conn = self._connect()
            if conn is None:
                return False
            try:
                cursor = conn.execute(
                    f"UPDATE decisions SET {assignments} "
                    "WHERE id=? AND outcome='open'",
                    [*updates.values(), decision_id])
                conn.commit()
                return cursor.rowcount > 0
            except sqlite3.Error:
                return False
