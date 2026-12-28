from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY,
    brand TEXT NOT NULL,
    category TEXT NOT NULL,
    campaign TEXT NOT NULL,
    page_url TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 50,
    config_order INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_run_at TEXT,
    last_status TEXT,
    last_error TEXT,
    last_found_candidates INTEGER NOT NULL DEFAULT 0,
    last_new_items INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS posters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sha256 TEXT NOT NULL UNIQUE,
    source_id TEXT NOT NULL,
    brand TEXT NOT NULL,
    category TEXT NOT NULL,
    campaign TEXT NOT NULL,
    page_url TEXT NOT NULL,
    image_url TEXT NOT NULL,
    local_path TEXT NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    format TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    title TEXT NOT NULL,
    alt TEXT NOT NULL DEFAULT '',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_posters_source ON posters(source_id);
CREATE INDEX IF NOT EXISTS idx_posters_brand ON posters(brand);
CREATE INDEX IF NOT EXISTS idx_posters_first_seen ON posters(first_seen_at);

CREATE TABLE IF NOT EXISTS poster_hits (
    poster_id INTEGER NOT NULL,
    source_id TEXT NOT NULL,
    page_url TEXT NOT NULL,
    image_url TEXT NOT NULL,
    alt TEXT NOT NULL DEFAULT '',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY (poster_id, source_id, image_url),
    FOREIGN KEY (poster_id) REFERENCES posters(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_hits_source_url ON poster_hits(source_id, image_url);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    source_count INTEGER NOT NULL DEFAULT 0,
    ok_sources INTEGER NOT NULL DEFAULT 0,
    failed_sources INTEGER NOT NULL DEFAULT 0,
    new_items INTEGER NOT NULL DEFAULT 0,
    existing_items INTEGER NOT NULL DEFAULT 0,
    skipped_items INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS source_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    source_id TEXT NOT NULL,
    status TEXT NOT NULL,
    found_candidates INTEGER NOT NULL DEFAULT 0,
    new_items INTEGER NOT NULL DEFAULT 0,
    existing_items INTEGER NOT NULL DEFAULT 0,
    skipped_items INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    details_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_source_runs_run ON source_runs(run_id);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class Store:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=30000")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        columns = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(sources)").fetchall()
        }
        if "priority" not in columns:
            self.conn.execute(
                "ALTER TABLE sources ADD COLUMN priority INTEGER NOT NULL DEFAULT 50"
            )

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            yield self.conn
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def sync_sources(self, sources: list[dict[str, Any]]) -> None:
        with self.transaction() as conn:
            conn.execute("UPDATE sources SET enabled = 0")
            for order, source in enumerate(sources):
                conn.execute(
                    """
                    INSERT INTO sources
                        (id, brand, category, campaign, page_url, priority, config_order, enabled)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                    ON CONFLICT(id) DO UPDATE SET
                        brand = excluded.brand,
                        category = excluded.category,
                        campaign = excluded.campaign,
                        page_url = excluded.page_url,
                        priority = excluded.priority,
                        config_order = excluded.config_order,
                        enabled = 1
                    """,
                    (
                        source["id"],
                        source.get("brand", source["id"]),
                        source.get("category", "未分类"),
                        source.get("campaign", ""),
                        source["page_url"],
                        int(source.get("priority", 50)),
                        order,
                    ),
                )

    def start_run(self, source_count: int) -> tuple[int, str]:
        started = utc_now()
        with self.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO runs(started_at, status, source_count) VALUES (?, 'running', ?)",
                (started, source_count),
            )
            return int(cursor.lastrowid), started

    def finish_run(
        self,
        run_id: int,
        *,
        status: str,
        ok_sources: int,
        failed_sources: int,
        new_items: int,
        existing_items: int,
        skipped_items: int,
        error: str = "",
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE runs SET finished_at = ?, status = ?, ok_sources = ?,
                    failed_sources = ?, new_items = ?, existing_items = ?,
                    skipped_items = ?, error = ?
                WHERE id = ?
                """,
                (
                    utc_now(),
                    status,
                    ok_sources,
                    failed_sources,
                    new_items,
                    existing_items,
                    skipped_items,
                    error[:1000],
                    run_id,
                ),
            )

    def record_source_run(
        self,
        run_id: int,
        source: dict[str, Any],
        *,
        status: str,
        found_candidates: int,
        new_items: int,
        existing_items: int,
        skipped_items: int,
        error: str = "",
        details: dict[str, Any] | None = None,
    ) -> None:
        finished = utc_now()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO source_runs
                    (run_id, source_id, status, found_candidates, new_items,
                     existing_items, skipped_items, error, details_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    source["id"],
                    status,
                    found_candidates,
                    new_items,
                    existing_items,
                    skipped_items,
                    error[:1000],
                    json.dumps(details or {}, ensure_ascii=False),
                ),
            )
            conn.execute(
                """
                UPDATE sources SET last_run_at = ?, last_status = ?, last_error = ?,
                    last_found_candidates = ?, last_new_items = ?
                WHERE id = ?
                """,
                (
                    finished,
                    status,
                    error[:1000],
                    found_candidates,
                    new_items,
                    source["id"],
                ),
            )

    def known_urls(self, source_id: str) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT image_url, poster_id FROM poster_hits WHERE source_id = ?",
            (source_id,),
        ).fetchall()
        return {row["image_url"]: int(row["poster_id"]) for row in rows}

    def touch_hit(self, poster_id: int, source_id: str, image_url: str, now: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE poster_hits SET last_seen_at = ?
                WHERE poster_id = ? AND source_id = ? AND image_url = ?
                """,
                (now, poster_id, source_id, image_url),
            )
            conn.execute(
                "UPDATE posters SET last_seen_at = MAX(last_seen_at, ?) WHERE id = ?",
                (now, poster_id),
            )

    def add_asset(
        self,
        *,
        source: dict[str, Any],
        sha256: str,
        local_path: str,
        image_url: str,
        width: int,
        height: int,
        fmt: str,
        size_bytes: int,
        title: str,
        alt: str,
        now: str,
    ) -> tuple[int, bool]:
        """Insert a poster or attach a new hit when the content hash already exists."""
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT id, last_seen_at FROM posters WHERE sha256 = ?",
                (sha256,),
            ).fetchone()
            if existing:
                poster_id = int(existing["id"])
                conn.execute(
                    "UPDATE posters SET last_seen_at = MAX(last_seen_at, ?) WHERE id = ?",
                    (now, poster_id),
                )
                conn.execute(
                    """
                    INSERT INTO poster_hits
                        (poster_id, source_id, page_url, image_url, alt, first_seen_at, last_seen_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(poster_id, source_id, image_url) DO UPDATE SET
                        last_seen_at = excluded.last_seen_at,
                        alt = CASE WHEN excluded.alt <> '' THEN excluded.alt ELSE poster_hits.alt END
                    """,
                    (
                        poster_id,
                        source["id"],
                        source["page_url"],
                        image_url,
                        alt,
                        now,
                        now,
                    ),
                )
                return poster_id, False

            cursor = conn.execute(
                """
                INSERT INTO posters
                    (sha256, source_id, brand, category, campaign, page_url, image_url,
                     local_path, width, height, format, bytes, title, alt,
                     first_seen_at, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sha256,
                    source["id"],
                    source.get("brand", source["id"]),
                    source.get("category", "未分类"),
                    source.get("campaign", ""),
                    source["page_url"],
                    image_url,
                    local_path,
                    width,
                    height,
                    fmt,
                    size_bytes,
                    title,
                    alt,
                    now,
                    now,
                ),
            )
            poster_id = int(cursor.lastrowid)
            conn.execute(
                """
                INSERT INTO poster_hits
                    (poster_id, source_id, page_url, image_url, alt, first_seen_at, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (poster_id, source["id"], source["page_url"], image_url, alt, now, now),
            )
            return poster_id, True

    def set_meta(self, key: str, value: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def query_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return [dict(row) for row in self.conn.execute(sql, params).fetchall()]

    def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        row = self.conn.execute(sql, params).fetchone()
        return dict(row) if row else None
