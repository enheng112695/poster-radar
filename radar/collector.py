from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, unquote, urlparse
from urllib.robotparser import RobotFileParser

from .image_utils import (
    Candidate,
    extract_candidates,
    filter_candidates,
    page_metadata,
    passes_asset_filter,
    sniff_image,
)
from .store import Store, utc_now


UA_TOKEN = "PosterRadar/1.0"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36 "
    f"{UA_TOKEN}"
)
MAX_PAGE_BYTES = 12 * 1024 * 1024
MAX_ROBOTS_BYTES = 512 * 1024


class FetchError(RuntimeError):
    pass


class RobotsCache:
    def __init__(self, timeout: float) -> None:
        self.timeout = timeout
        self._cache: dict[str, RobotFileParser | None] = {}

    def _origin(self, url: str) -> str:
        parts = urlparse(url)
        return f"{parts.scheme}://{parts.netloc}"

    def _load(self, url: str) -> RobotFileParser | None:
        origin = self._origin(url)
        if origin in self._cache:
            return self._cache[origin]
        robots_url = origin + "/robots.txt"
        request = urllib.request.Request(
            robots_url,
            headers={"User-Agent": USER_AGENT, "Accept": "text/plain,*/*;q=0.5"},
        )
        parser = RobotFileParser()
        parser.set_url(robots_url)
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=min(self.timeout, 10)) as response:
                    raw = response.read(MAX_ROBOTS_BYTES + 1)
                    if len(raw) > MAX_ROBOTS_BYTES:
                        raw = raw[:MAX_ROBOTS_BYTES]
                    text = raw.decode("utf-8", errors="replace")
                parser.parse(text.splitlines())
                self._cache[origin] = parser
                return parser
            except urllib.error.HTTPError as exc:
                if 400 <= exc.code < 500 and exc.code != 429:
                    parser.parse([])
                    self._cache[origin] = parser
                    return parser
                if attempt < 2:
                    time.sleep(0.45 * (2 ** attempt))
                    continue
                self._cache[origin] = None
                return None
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt < 2:
                    time.sleep(0.45 * (2 ** attempt))
                    continue
                self._cache[origin] = None
                return None
        self._cache[origin] = None
        return None

    def can_fetch(self, url: str) -> bool:
        parser = self._load(url)
        if parser is None:
            return False
        try:
            return parser.can_fetch(UA_TOKEN, url)
        except Exception:
            return False


@dataclass
class FetchResult:
    data: bytes
    final_url: str
    content_type: str
    charset: str | None


class Fetcher:
    def __init__(self, timeout: float = 18) -> None:
        self.timeout = timeout
        self.robots = RobotsCache(timeout)
        self._last_request: dict[str, float] = {}

    def _polite_wait(self, url: str) -> None:
        host = urlparse(url).netloc
        elapsed = time.monotonic() - self._last_request.get(host, 0.0)
        if elapsed < 0.12:
            time.sleep(0.12 - elapsed)
        self._last_request[host] = time.monotonic()

    def _get(
        self,
        url: str,
        *,
        accept: str,
        limit: int,
        check_robots: bool = True,
    ) -> FetchResult:
        if not re.match(r"^https?://", url, re.I):
            raise FetchError("仅支持 http/https 地址")
        if check_robots and not self.robots.can_fetch(url):
            raise FetchError("robots.txt 不允许抓取，或规则文件暂时不可用")
        for attempt in range(3):
            self._polite_wait(url)
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": accept,
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5",
                    "Accept-Encoding": "identity",
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    final_url = response.geturl()
                    if check_robots and final_url != url and not self.robots.can_fetch(final_url):
                        raise FetchError("重定向目标不被 robots.txt 允许")
                    headers = response.headers
                    content_type = headers.get_content_type().lower()
                    charset = headers.get_content_charset()
                    declared = headers.get("Content-Length")
                    if declared and declared.isdigit() and int(declared) > limit:
                        raise FetchError(f"响应超过大小上限（{int(declared) // 1024} KB）")
                    data = response.read(limit + 1)
                    if len(data) > limit:
                        raise FetchError("响应超过大小上限")
                    return FetchResult(
                        data=data,
                        final_url=final_url,
                        content_type=content_type,
                        charset=charset,
                    )
            except urllib.error.HTTPError as exc:
                retryable = exc.code in (429, 500, 502, 503, 504)
                if retryable and attempt < 2:
                    time.sleep(0.45 * (2 ** attempt))
                    continue
                raise FetchError(f"HTTP {exc.code}") from exc
            except urllib.error.URLError as exc:
                if attempt < 2:
                    time.sleep(0.45 * (2 ** attempt))
                    continue
                reason = getattr(exc, "reason", exc)
                raise FetchError(f"网络错误：{str(reason)[:100]}") from exc
            except TimeoutError as exc:
                if attempt < 2:
                    time.sleep(0.45 * (2 ** attempt))
                    continue
                raise FetchError("请求超时") from exc
            except OSError as exc:
                if attempt < 2:
                    time.sleep(0.45 * (2 ** attempt))
                    continue
                raise FetchError(f"网络错误：{exc}") from exc
        raise FetchError("网络请求重试失败")

    def fetch_page(self, url: str) -> tuple[str, str]:
        result = self._get(
            url,
            accept="text/html,application/xhtml+xml,application/json;q=0.7,*/*;q=0.3",
            limit=MAX_PAGE_BYTES,
        )
        if result.content_type and not (
            result.content_type.startswith("text/")
            or result.content_type in ("application/xhtml+xml", "application/json")
        ):
            raise FetchError(f"页面返回了非文本类型：{result.content_type}")
        text: str | None = None
        for encoding in filter(None, (result.charset, "utf-8", "gb18030")):
            try:
                text = result.data.decode(encoding)
                break
            except (LookupError, UnicodeDecodeError):
                continue
        if text is None:
            text = result.data.decode("utf-8", errors="replace")
        return text, result.final_url

    def fetch_image(self, url: str, max_bytes: int) -> FetchResult:
        result = self._get(
            url,
            accept="image/avif,image/webp,image/png,image/jpeg,image/*,*/*;q=0.5",
            limit=max_bytes,
        )
        if result.content_type and not result.content_type.startswith("image/"):
            # Several Feishu assets use `.image`; inspect magic bytes below instead of
            # rejecting only when the server labels them generically.
            if result.content_type not in ("application/octet-stream", "binary/octet-stream"):
                sniffed = sniff_image(result.data[:64])
                if sniffed is None:
                    raise FetchError(f"响应不是图片：{result.content_type}")
        return result


def validate_config(config: dict[str, Any]) -> None:
    sources = config.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ValueError("sources.json 必须包含非空的 sources 数组")
    seen: set[str] = set()
    for source in sources:
        source_id = str(source.get("id", "")).strip()
        if not source_id or source_id in seen:
            raise ValueError(f"来源 id 为空或重复：{source_id!r}")
        seen.add(source_id)
        if not str(source.get("page_url", "")).startswith(("http://", "https://")):
            raise ValueError(f"来源 {source_id} 的 page_url 无效")
        for key in ("include_url", "exclude_url"):
            if source.get(key):
                re.compile(str(source[key]))
        for pattern in source.get("prefer_url", []):
            re.compile(str(pattern))


def load_config(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    config = json.loads(path.read_text(encoding="utf-8"))
    validate_config(config)
    return config


def merged_source(source: dict[str, Any], defaults: dict[str, Any]) -> dict[str, Any]:
    merged = dict(defaults)
    merged.update(source)
    for key in ("max_candidates", "max_items", "min_width", "min_height", "min_short_side", "min_long_side"):
        merged[key] = int(merged.get(key, 0))
    merged["priority"] = int(merged.get("priority", 50))
    for key in ("min_ratio", "max_ratio"):
        merged[key] = float(merged.get(key, 0))
    for key in ("request_timeout", "max_file_bytes", "min_file_bytes"):
        merged[key] = int(merged.get(key, 0))
    return merged


def _title_from_url(url: str) -> str:
    name = unquote(Path(urlparse(url).path).name)
    name = re.sub(r"\.(?:png|jpe?g|webp|avif|image)$", "", name, flags=re.I)
    name = re.sub(r"[-_][0-9a-f]{12,}.*$", "", name, flags=re.I)
    name = re.sub(r"^(?:tos(?:[_ -].*)?|Frame\s*\d+|image\d*)$", "", name, flags=re.I)
    name = re.sub(r"[_-]+", " ", name).strip()
    if name.lower() in {"img", "image", "picture", "banner", "cover", "tos"}:
        return ""
    compact = re.sub(r"\s+", "", name)
    if (
        len(compact) >= 16
        and not re.search(r"[\u3400-\u9fff]", compact)
        and re.search(r"[A-Z]", compact)
        and re.search(r"[a-z]", compact)
        and re.search(r"\d", compact)
    ):
        return ""
    if re.fullmatch(r"[0-9a-fA-F -]+", name):
        return ""
    digit_ratio = sum(char.isdigit() for char in compact) / max(len(compact), 1)
    if digit_ratio > 0.45 and len(compact) >= 8:
        return ""
    name = re.sub(r"^(\d+)(?=[A-Za-z\u3400-\u9fff]{3,})", "", name).strip()
    if 3 <= len(name) <= 46 and re.search(r"[\u3400-\u9fff A-Za-z]", name):
        return name
    return ""


def _asset_title(candidate: Candidate, source: dict[str, Any], index: int) -> str:
    alt = candidate.alt.strip()
    if not source.get("ignore_alt") and 3 <= len(alt) <= 100 and not re.match(
        r"^(?:image|img|banner|图片|配图|icon|logo)$", alt, re.I
    ):
        return alt
    if not source.get("ignore_alt"):
        inferred = _title_from_url(candidate.url)
        if inferred and not re.fullmatch(r"[0-9a-f]{12,}", inferred):
            return inferred
    campaign = str(source.get("campaign") or "").strip()
    if campaign:
        return f"{campaign} · {index:02d}"
    return f"{source.get('brand', source['id'])} · {index:02d}"


def _safe_error(exc: Exception) -> str:
    message = str(exc).replace("\n", " ").strip()
    return message[:300]


def prune_excess_posters(
    store: Store,
    sources: list[dict[str, Any]],
    assets_dir: Path,
) -> int:
    """Keep each source's library within its configured total capacity."""
    removed = 0
    paths_to_check: set[str] = set()
    for source in sources:
        source_id = str(source["id"])
        capacity = max(0, int(source.get("max_items", 12)))
        excess = store.query_all(
            """
            SELECT id, local_path FROM posters
            WHERE source_id = ?
            ORDER BY id ASC
            LIMIT -1 OFFSET ?
            """,
            (source_id, capacity),
        )
        for poster in excess:
            poster_id = int(poster["id"])
            with store.transaction() as conn:
                other = conn.execute(
                    """
                    SELECT h.source_id, h.page_url, h.image_url, h.alt,
                           s.brand, s.category, s.campaign
                    FROM poster_hits h
                    JOIN sources s ON s.id = h.source_id
                    WHERE h.poster_id = ? AND h.source_id <> ?
                    ORDER BY h.first_seen_at ASC, h.source_id ASC
                    LIMIT 1
                    """,
                    (poster_id, source_id),
                ).fetchone()
                if other:
                    conn.execute(
                        """
                        UPDATE posters
                        SET source_id = ?, brand = ?, category = ?, campaign = ?,
                            page_url = ?, image_url = ?,
                            alt = CASE WHEN ? <> '' THEN ? ELSE alt END
                        WHERE id = ?
                        """,
                        (
                            other["source_id"],
                            other["brand"],
                            other["category"],
                            other["campaign"],
                            other["page_url"],
                            other["image_url"],
                            other["alt"],
                            other["alt"],
                            poster_id,
                        ),
                    )
                else:
                    conn.execute("DELETE FROM posters WHERE id = ?", (poster_id,))
                    paths_to_check.add(str(poster["local_path"]))
            removed += 1
    for relative_path in paths_to_check:
        still_used = store.query_one(
            "SELECT 1 AS used FROM posters WHERE local_path = ? LIMIT 1",
            (relative_path,),
        )
        if not still_used:
            candidate = assets_dir.parent.parent / relative_path
            # local_path is relative to public/, e.g. assets/posters/<hash>.png
            try:
                candidate.resolve().relative_to(assets_dir.parent.parent.resolve())
            except ValueError:
                continue
            if candidate.is_file():
                candidate.unlink()
    return removed


def collect(
    root: str | Path,
    config: dict[str, Any],
    *,
    source_ids: list[str] | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    validate_config(config)
    root = Path(root)
    db_path = root / "data" / "posters.sqlite3"
    assets_dir = root / "public" / "assets" / "posters"
    assets_dir.mkdir(parents=True, exist_ok=True)

    defaults = dict(config.get("defaults", {}))
    configured_sources = [merged_source(source, defaults) for source in config["sources"]]
    store = Store(db_path)
    store.sync_sources(configured_sources)
    prune_excess_posters(store, configured_sources, assets_dir)
    selected = configured_sources
    if source_ids:
        wanted = set(source_ids)
        selected = [source for source in configured_sources if source["id"] in wanted]
        missing = wanted - {source["id"] for source in selected}
        if missing:
            store.close()
            raise ValueError("未知来源：" + ", ".join(sorted(missing)))

    run_id, started_at = store.start_run(len(selected))
    totals = {
        "run_id": run_id,
        "started_at": started_at,
        "sources": len(selected),
        "ok_sources": 0,
        "failed_sources": 0,
        "new_items": 0,
        "existing_items": 0,
        "skipped_items": 0,
        "errors": [],
    }

    def emit(message: str) -> None:
        if progress:
            progress(message)

    try:
        for position, source in enumerate(selected, start=1):
            emit(f"[{position}/{len(selected)}] {source['brand']} · {source.get('campaign', '')}")
            fetcher = Fetcher(timeout=float(source.get("request_timeout", 18)))
            found_candidates = 0
            new_items = 0
            existing_items = 0
            skipped_items = 0
            duplicates = 0
            skipped_reasons: dict[str, int] = {}
            status = "ok"
            error = ""
            details: dict[str, Any] = {}
            try:
                page_html, _final_page_url = fetcher.fetch_page(str(source["page_url"]))
                _page_title, _description = page_metadata(page_html)
                candidates = extract_candidates(page_html, str(source["page_url"]))
                candidates = filter_candidates(
                    candidates,
                    include_pattern=str(source.get("include_url", "")),
                    exclude_pattern=str(source.get("exclude_url", "")),
                    prefer_patterns=source.get("prefer_url", []),
                )
                max_candidates = int(source.get("max_candidates", 48))
                candidates = candidates[:max_candidates]
                found_candidates = len(candidates)
                details["page_title"] = _page_title
                details["candidate_count_before_limit"] = found_candidates

                if not candidates:
                    status = "empty"
                    error = "页面可访问，但没有提取到符合规则的图片链接"
                else:
                    known = store.known_urls(source["id"])
                    max_items = int(source.get("max_items", 12))
                    max_bytes = int(source.get("max_file_bytes", 6 * 1024 * 1024))
                    processed_urls: set[str] = set()
                    existing_primary = store.query_one(
                        "SELECT COUNT(*) AS count FROM posters WHERE source_id = ?",
                        (source["id"],),
                    )["count"]

                    for candidate in candidates:
                        image_url = candidate.url
                        if source.get("proxy_url_prefix"):
                            image_url = (
                                str(source["proxy_url_prefix"])
                                + quote(candidate.url, safe="")
                                + str(source.get("proxy_url_suffix", ""))
                            )
                        if image_url in processed_urls:
                            continue
                        processed_urls.add(image_url)
                        now = utc_now()

                        if image_url in known:
                            store.touch_hit(known[image_url], source["id"], image_url, now)
                            existing_items += 1
                            continue
                        if existing_primary + new_items >= max_items:
                            continue

                        try:
                            fetched = fetcher.fetch_image(image_url, max_bytes)
                        except FetchError as exc:
                            skipped_items += 1
                            reason = _safe_error(exc)
                            skipped_reasons[reason] = skipped_reasons.get(reason, 0) + 1
                            continue

                        data = fetched.data
                        info = sniff_image(data)
                        passed, reason = passes_asset_filter(info, len(data), source)
                        if not passed or info is None:
                            skipped_items += 1
                            skipped_reasons[reason] = skipped_reasons.get(reason, 0) + 1
                            continue

                        digest = hashlib.sha256(data).hexdigest()
                        alt = candidate.alt.strip()
                        existing_asset = store.query_one(
                            "SELECT id, local_path FROM posters WHERE sha256 = ?",
                            (digest,),
                        )
                        if existing_asset:
                            _poster_id, was_new = store.add_asset(
                                source=source,
                                sha256=digest,
                                local_path=existing_asset["local_path"],
                                image_url=image_url,
                                width=info.width,
                                height=info.height,
                                fmt=info.format,
                                size_bytes=len(data),
                                title=_asset_title(candidate, source, new_items + 1),
                                alt=alt,
                                now=now,
                            )
                            if not was_new:
                                duplicates += 1
                                existing_items += 1
                                continue

                        title = _asset_title(candidate, source, new_items + 1)
                        filename = f"{digest[:20]}.{info.extension}"
                        destination = assets_dir / filename
                        relative_path = f"assets/posters/{filename}"
                        if not destination.exists():
                            temp_path = assets_dir / f".{filename}.{uuid.uuid4().hex}.part"
                            temp_path.write_bytes(data)
                            os.replace(temp_path, destination)
                        _poster_id, was_new = store.add_asset(
                            source=source,
                            sha256=digest,
                            local_path=relative_path,
                            image_url=image_url,
                            width=info.width,
                            height=info.height,
                            fmt=info.format,
                            size_bytes=len(data),
                            title=title,
                            alt=alt,
                            now=now,
                        )
                        if not was_new:
                            duplicates += 1
                            existing_items += 1
                            continue
                        new_items += 1
                        emit(
                            f"    + {title} ({info.width}×{info.height}, "
                            f"{len(data) // 1024} KB)"
                        )

                    if new_items == 0 and existing_items == 0 and found_candidates > 0:
                        status = "empty"
                        error = "候选图片均未通过尺寸、格式或下载校验"

                details["skipped_reasons"] = skipped_reasons
                details["duplicates"] = duplicates
                details["found_candidates"] = found_candidates
            except Exception as exc:
                status = "error"
                error = _safe_error(exc)
                totals["failed_sources"] += 1
                totals["errors"].append(f"{source['brand']} / {source.get('campaign', '')}：{error}")
                emit(f"    ! {error}")
            else:
                if status == "ok":
                    totals["ok_sources"] += 1
                else:
                    totals["failed_sources"] += 1
                    totals["errors"].append(
                        f"{source['brand']} / {source.get('campaign', '')}：{error}"
                    )
                    emit(f"    ! {error}")

            store.record_source_run(
                run_id,
                source,
                status=status,
                found_candidates=found_candidates,
                new_items=new_items,
                existing_items=existing_items,
                skipped_items=skipped_items,
                error=error,
                details=details,
            )
            totals["new_items"] += new_items
            totals["existing_items"] += existing_items
            totals["skipped_items"] += skipped_items
            emit(
                f"    完成：新增 {new_items}，已收录 {existing_items}，跳过 {skipped_items}"
            )

        if totals["failed_sources"] == 0:
            run_status = "success"
        elif totals["ok_sources"] > 0:
            run_status = "partial"
        else:
            run_status = "failed"
        store.finish_run(
            run_id,
            status=run_status,
            ok_sources=totals["ok_sources"],
            failed_sources=totals["failed_sources"],
            new_items=totals["new_items"],
            existing_items=totals["existing_items"],
            skipped_items=totals["skipped_items"],
            error="; ".join(totals["errors"])[:1000],
        )
        totals["status"] = run_status
        totals["finished_at"] = utc_now()
        store.set_meta("last_collect_summary", json.dumps(totals, ensure_ascii=False))
        return totals
    except Exception as exc:
        error = _safe_error(exc)
        store.finish_run(
            run_id,
            status="failed",
            ok_sources=totals["ok_sources"],
            failed_sources=totals["failed_sources"],
            new_items=totals["new_items"],
            existing_items=totals["existing_items"],
            skipped_items=totals["skipped_items"],
            error=error,
        )
        raise
    finally:
        store.close()
