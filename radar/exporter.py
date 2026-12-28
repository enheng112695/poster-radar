from __future__ import annotations

import csv
import io
import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .store import Store, utc_now


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _display_title(row: dict[str, Any]) -> str:
    title = str(row.get("title") or "").strip()
    compact = re.sub(r"\s+", "", title)
    opaque_media_name = bool(
        (
            re.fullmatch(r"[A-Za-z0-9._-]{10,}", title)
            and re.search(r"\d", title)
        )
        or (
            len(compact) >= 12
            and not re.search(r"[\u3400-\u9fff]", compact)
            and re.search(r"[A-Z]", compact)
            and re.search(r"[a-z]", compact)
            and re.search(r"\d", compact)
        )
        or (
            re.fullmatch(r"[a-z]{12,}", compact)
            and not re.search(r"\s", title)
        )
        or re.fullmatch(r"(?:img|bg)\d+\s+[0-9a-f]{6,}", title, re.I)
    )
    looks_like_hash = bool(
        compact
        and (
            re.fullmatch(r"[0-9a-fA-F]+", compact)
            or (
                len(compact) >= 12
                and sum(char.isdigit() for char in compact) / len(compact) > 0.45
            )
        )
    )
    looks_generic = bool(
        re.fullmatch(
            r"(?:tos|image|img|picture|banner|cover|untitled|file|[a-z0-9_-]+:[a-z0-9_-]+)",
            compact,
            re.I,
        )
    )
    if not looks_like_hash and not looks_generic and not opaque_media_name:
        return title
    campaign = str(row.get("campaign") or row.get("brand") or "品牌视觉").strip()
    return f"{campaign} · 活动视觉 {int(row.get('id', 0)):03d}"


def build_dataset(store: Store) -> dict[str, Any]:
    generated_at = utc_now()
    threshold = datetime.now(timezone.utc) - timedelta(days=7)
    poster_rows = store.query_all(
        """
        SELECT p.id, p.sha256, p.source_id, p.brand, p.category, p.campaign,
               p.page_url, p.image_url, p.local_path, p.width, p.height,
               p.format, p.bytes, p.title, p.alt, p.first_seen_at, p.last_seen_at,
               COUNT(h.poster_id) AS hit_count,
               COALESCE(s.priority, 50) AS source_priority
        FROM posters p
        LEFT JOIN poster_hits h ON h.poster_id = p.id
        LEFT JOIN sources s ON s.id = p.source_id
        GROUP BY p.id
        ORDER BY p.first_seen_at DESC, p.id DESC
        """
    )
    posters: list[dict[str, Any]] = []
    for row in poster_rows:
        first_seen = _parse_time(row["first_seen_at"])
        posters.append(
            {
                "id": row["id"],
                "sha256": row["sha256"],
                "source_id": row["source_id"],
                "brand": row["brand"],
                "category": row["category"],
                "campaign": row["campaign"],
                "page_url": row["page_url"],
                "image_url": row["image_url"],
                "image": row["local_path"],
                "width": row["width"],
                "height": row["height"],
                "format": row["format"],
                "bytes": row["bytes"],
                "title": _display_title(row),
                "alt": row["alt"],
                "first_seen_at": row["first_seen_at"],
                "last_seen_at": row["last_seen_at"],
                "hit_count": row["hit_count"],
                "priority": row["source_priority"],
                "is_new": bool(first_seen and first_seen >= threshold),
            }
        )

    sources = store.query_all(
        """
        SELECT s.id, s.brand, s.category, s.campaign, s.page_url, s.enabled, s.priority,
               s.last_run_at, s.last_status, s.last_error,
               s.last_found_candidates, s.last_new_items,
               COUNT(DISTINCT p.id) AS poster_count
        FROM sources s
        LEFT JOIN posters p ON p.source_id = s.id
        GROUP BY s.id
        ORDER BY s.enabled DESC, s.config_order ASC
        """
    )
    runs = store.query_all(
        """
        SELECT id, started_at, finished_at, status, source_count, ok_sources,
               failed_sources, new_items, existing_items, skipped_items, error
        FROM runs
        ORDER BY id DESC
        LIMIT 10
        """
    )
    brand_counts = Counter(p["brand"] for p in posters)
    category_counts = Counter(p["category"] for p in posters)
    orientation_counts = Counter(
        "portrait" if p["height"] > p["width"] * 1.08
        else "landscape" if p["width"] > p["height"] * 1.08
        else "square"
        for p in posters
    )
    last_success = next(
        (run for run in runs if run["status"] in ("success", "partial")),
        None,
    )
    summary = {
        "total": len(posters),
        "new_7d": sum(1 for p in posters if p["is_new"]),
        "brands": len(brand_counts),
        "categories": len(category_counts),
        "sources_total": sum(1 for s in sources if s["enabled"]),
        "sources_ok": sum(1 for s in sources if s["enabled"] and s["last_status"] == "ok"),
        "storage_bytes": sum(p["bytes"] for p in posters),
        "last_success_at": last_success["finished_at"] if last_success else None,
        "last_run_status": runs[0]["status"] if runs else None,
        "last_run_at": runs[0]["finished_at"] if runs else None,
    }
    dataset = {
        "schema_version": 1,
        "generated_at": generated_at,
        "summary": summary,
        "facets": {
            "brands": dict(brand_counts.most_common()),
            "categories": dict(category_counts.most_common()),
            "orientations": dict(orientation_counts),
        },
        "posters": posters,
        "sources": sources,
        "runs": runs,
    }
    return dataset


def export_all(root: str | Path) -> dict[str, Any]:
    root = Path(root)
    public_dir = root / "public"
    public_dir.mkdir(parents=True, exist_ok=True)
    with Store(root / "data" / "posters.sqlite3") as store:
        dataset = build_dataset(store)
    payload = json.dumps(dataset, ensure_ascii=False, separators=(",", ":"))
    (public_dir / "data.json").write_text(payload, encoding="utf-8")
    (public_dir / "data.js").write_text(
        "window.POSTER_RADAR_DATA = " + payload + ";\n",
        encoding="utf-8",
    )
    report = {
        "generated_at": dataset["generated_at"],
        "summary": dataset["summary"],
        "sources": [
            {
                "id": source["id"],
                "brand": source["brand"],
                "campaign": source["campaign"],
                "last_status": source["last_status"],
                "last_error": source["last_error"],
                "poster_count": source["poster_count"],
            }
            for source in dataset["sources"]
        ],
        "latest_run": dataset["runs"][0] if dataset["runs"] else None,
    }
    report_path = root / "data" / "latest_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return dataset


def poster_csv(dataset: dict[str, Any], poster_ids: set[int] | None = None) -> bytes:
    buffer = io.StringIO()
    fields = [
        "id", "title", "brand", "category", "campaign", "width", "height",
        "format", "bytes", "first_seen_at", "page_url", "image_url", "local_image",
    ]
    writer = csv.DictWriter(buffer, fieldnames=fields)
    writer.writeheader()
    for poster in dataset.get("posters", []):
        if poster_ids is not None and poster["id"] not in poster_ids:
            continue
        writer.writerow(
            {
                "id": poster["id"],
                "title": poster["title"],
                "brand": poster["brand"],
                "category": poster["category"],
                "campaign": poster["campaign"],
                "width": poster["width"],
                "height": poster["height"],
                "format": poster["format"],
                "bytes": poster["bytes"],
                "first_seen_at": poster["first_seen_at"],
                "page_url": poster["page_url"],
                "image_url": poster["image_url"],
                "local_image": f"public/{poster['image']}",
            }
        )
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def export_csv(root: str | Path, destination: str | Path | None = None) -> Path:
    root = Path(root)
    with Store(root / "data" / "posters.sqlite3") as store:
        dataset = build_dataset(store)
    destination = Path(destination) if destination else root / "data" / "posters.csv"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(poster_csv(dataset))
    return destination
