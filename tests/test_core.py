from __future__ import annotations

import hashlib
import struct
import tempfile
import unittest
from pathlib import Path

from radar.exporter import build_dataset
from radar.collector import prune_excess_posters
from radar.image_utils import (
    Candidate,
    extract_candidates,
    filter_candidates,
    passes_asset_filter,
    sniff_image,
)
from radar.store import Store, utc_now


def png_header(width: int, height: int) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", width, height)


class ImageUtilTests(unittest.TestCase):
    def test_png_dimensions_and_filter(self) -> None:
        info = sniff_image(png_header(1080, 1440) + b"\x00" * 7000)
        self.assertIsNotNone(info)
        self.assertEqual((info.width, info.height, info.format), (1080, 1440, "png"))
        passed, _reason = passes_asset_filter(info, 7024, {
            "min_width": 600,
            "min_height": 420,
            "min_short_side": 360,
            "min_long_side": 700,
            "min_ratio": 0.42,
            "max_ratio": 2.35,
            "min_file_bytes": 6000,
            "max_file_bytes": 6_000_000,
        })
        self.assertTrue(passed)

    def test_extracts_escaped_json_and_img_alt(self) -> None:
        markup = r'''
        <html><head><title>飞书发布会</title></head><body>
        <img src="//cdn.example.com/a.png?x=1&amp;y=2" alt="秋季发布会主视觉">
        <script>window.data = {"cover":"https:\/\/p1-hera.feishucdn.com\/abc~tplv-x-image:0:0.image"};</script>
        <script src="/app.js"></script>
        </body></html>
        '''
        candidates = extract_candidates(markup, "https://www.feishu.cn/news/test")
        urls = [item.url for item in candidates]
        self.assertIn("https://cdn.example.com/a.png?x=1&y=2", urls)
        self.assertIn(
            "https://p1-hera.feishucdn.com/abc~tplv-x-image:0:0.image",
            urls,
        )
        cover = next(item for item in candidates if item.url.endswith(".image"))
        self.assertEqual(cover.source, "raw")

    def test_filters_and_prefers(self) -> None:
        items = [
            Candidate("https://cdn.example.com/icon.png", order=0),
            Candidate("https://cdn.example.com/poster-a.png", order=1),
            Candidate("https://cdn.example.com/key-poster-b.png", order=2),
        ]
        filtered = filter_candidates(
            items,
            include_pattern=r"\.png$",
            exclude_pattern=r"icon",
            prefer_patterns=[r"key-poster"],
        )
        self.assertEqual(
            [item.url for item in filtered],
            [
                "https://cdn.example.com/key-poster-b.png",
                "https://cdn.example.com/poster-a.png",
            ],
        )


class StoreTests(unittest.TestCase):
    def test_hash_deduplication_and_dataset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "data" / "posters.sqlite3"
            source_a = {
                "id": "a", "brand": "品牌甲", "category": "云平台",
                "campaign": "大会", "page_url": "https://example.com/a",
            }
            source_b = {
                "id": "b", "brand": "品牌乙", "category": "协同办公",
                "campaign": "发布会", "page_url": "https://example.com/b",
            }
            with Store(db_path) as store:
                store.sync_sources([source_a, source_b])
                digest = hashlib.sha256(b"same-bytes").hexdigest()
                now = utc_now()
                first_id, first_new = store.add_asset(
                    source=source_a, sha256=digest, local_path="assets/posters/a.png",
                    image_url="https://cdn.example.com/a.png", width=1080, height=1440,
                    fmt="png", size_bytes=120000, title="tos", alt="", now=now,
                )
                second_id, second_new = store.add_asset(
                    source=source_b, sha256=digest, local_path="assets/posters/a.png",
                    image_url="https://cdn.example.com/b.png", width=1080, height=1440,
                    fmt="png", size_bytes=120000, title="B", alt="", now=now,
                )
                self.assertTrue(first_new)
                self.assertFalse(second_new)
                self.assertEqual(first_id, second_id)
                dataset = build_dataset(store)
                self.assertEqual(dataset["summary"]["total"], 1)
                self.assertEqual(dataset["summary"]["new_7d"], 1)
                self.assertEqual(dataset["posters"][0]["hit_count"], 2)
                self.assertTrue(dataset["posters"][0]["is_new"])
                self.assertIn("大会 · 活动视觉", dataset["posters"][0]["title"])

    def test_capacity_prunes_or_reassigns_duplicate_hits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assets_dir = root / "public" / "assets" / "posters"
            assets_dir.mkdir(parents=True)
            source_a = {
                "id": "a", "brand": "品牌甲", "category": "云平台",
                "campaign": "大会", "page_url": "https://example.com/a",
                "priority": 90, "max_items": 1,
            }
            source_b = {
                "id": "b", "brand": "品牌乙", "category": "协同办公",
                "campaign": "发布会", "page_url": "https://example.com/b",
                "priority": 80, "max_items": 1,
            }
            with Store(root / "data" / "posters.sqlite3") as store:
                store.sync_sources([source_a, source_b])
                now = utc_now()
                for index, sha in enumerate(("a" * 64, "b" * 64), start=1):
                    path = f"assets/posters/{index}.png"
                    (assets_dir / f"{index}.png").write_bytes(b"x")
                    store.add_asset(
                        source=source_a, sha256=sha, local_path=path,
                        image_url=f"https://cdn.example.com/{index}.png",
                        width=1080, height=1440, fmt="png", size_bytes=100_000,
                        title=f"素材 {index}", alt="", now=now,
                    )
                # Add a second-source hit for asset 2 so pruning reassigns rather than deletes it.
                store.add_asset(
                    source=source_b, sha256="b" * 64, local_path="assets/posters/2.png",
                    image_url="https://cdn.example.com/b-2.png",
                    width=1080, height=1440, fmt="png", size_bytes=100_000,
                    title="素材 2", alt="", now=now,
                )
                removed = prune_excess_posters(store, [source_a, source_b], assets_dir)
                self.assertEqual(removed, 1)
                dataset = build_dataset(store)
                self.assertEqual(dataset["summary"]["total"], 2)
                self.assertEqual(
                    sorted(poster["source_id"] for poster in dataset["posters"]),
                    ["a", "b"],
                )
                self.assertTrue((assets_dir / "1.png").exists())
                self.assertTrue((assets_dir / "2.png").exists())


if __name__ == "__main__":
    unittest.main()
