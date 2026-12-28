from __future__ import annotations

import html
import re
import struct
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Iterable
from urllib.parse import quote, urljoin, urlparse, urlunparse


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".avif", ".gif", ".image"}
SIZE_SUFFIX_RE = re.compile(r"(?:tps-|_)(\d{2,5})[-x_](\d{2,5})(?:[._/-]|$)", re.I)
DEFAULT_EXCLUDE_RE = re.compile(
    r"(?:^|[._/-])(?:favicon|sprite|avatar|spinner|placeholder|loading|shareicon|qrcode)"
    r"(?:[._/-]|$)|\.(?:svg|ico|gif|js|css|mjs|mp4|webm|woff2?|ttf|eot|json|xml)"
    r"(?:$|[?#])",
    re.I,
)
IMAGE_HINT_RE = re.compile(
    r"(?:\.(?:png|jpe?g|webp|avif|gif|image)(?:$|[?#])|"
    r"imageView|imageMogr|imageslim|imgextra|/common/image/|/image/|/images?/|"
    r"tplv-[^/]+-image|/upload(?:er)?/|\.image(?:$|\?))",
    re.I,
)
EXT_RE = re.compile(r"\.(png|jpe?g|webp|avif|gif)(?:$|\?)", re.I)
CSS_URL_RE = re.compile(r"url\(\s*(['\"]?)(.*?)\1\s*\)", re.I | re.S)
RAW_URL_RE = re.compile(r"https?://[^\s\"'<>\\]+", re.I)
TITLE_RE = re.compile(r"<title\b[^>]*>(.*?)</title>", re.I | re.S)
META_RE = re.compile(r"<meta\b[^>]+>", re.I | re.S)
ATTR_RE = re.compile(r"([\w:-]+)\s*=\s*(['\"])(.*?)\2", re.I | re.S)


@dataclass(frozen=True)
class Candidate:
    url: str
    alt: str = ""
    source: str = "page"
    order: int = 0


@dataclass(frozen=True)
class ImageInfo:
    format: str
    extension: str
    width: int
    height: int


def normalize_markup(text: str) -> str:
    """Decode the JSON-in-HTML escaping used by several marketing sites."""
    text = text.replace("\\u002F", "/").replace("\\u002f", "/")
    text = text.replace("\\u003A", ":").replace("\\u003a", ":")
    text = text.replace("\\u0026", "&").replace("\\/", "/")
    text = text.replace('\\"', '"').replace("\\'", "'")
    return html.unescape(text)


def _clean_url(raw: str, page_url: str) -> str | None:
    value = html.unescape((raw or "").strip())
    value = value.replace("\\/", "/").replace("\\u002F", "/").replace("\\u002f", "/")
    value = value.strip("\"'`")
    value = value.rstrip("\\")
    value = value.rstrip("),;]} ")
    if not value or value.lower().startswith(("data:", "blob:", "javascript:", "mailto:", "#")):
        return None
    if value.startswith("//"):
        value = "https:" + value
    elif value.startswith("/"):
        value = urljoin(page_url, value)
    elif not re.match(r"^https?://", value, re.I):
        value = urljoin(page_url, value)
    try:
        parts = urlparse(value)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    path = quote(parts.path, safe="/%:@!$&'()*+,;=-._~")
    query = quote(parts.query, safe="=&?/:;+,%@[]!$'()*-._~")
    params = quote(parts.params, safe="=+-._~")
    return urlunparse((parts.scheme, parts.netloc, path, params, query, ""))


class _AssetParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[tuple[str, str]] = []
        self.title_chunks: list[str] = []
        self._in_title = False
        self.meta_title = ""
        self.description = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key.lower(): (value or "") for key, value in attrs}
        tag = tag.lower()
        if tag == "title":
            self._in_title = True
        if tag == "meta":
            key = (values.get("property") or values.get("name") or "").lower()
            content = values.get("content", "")
            if key in ("og:image", "twitter:image", "og:image:url", "og:image:secure_url"):
                self.items.append((content, "meta"))
            elif key in ("og:title", "twitter:title") and not self.meta_title:
                self.meta_title = content.strip()
            elif key in ("description", "og:description") and not self.description:
                self.description = content.strip()
            return

        alt = (values.get("alt") or values.get("title") or "").strip()
        if tag in ("img", "input"):
            for key in ("src", "data-src", "data-original", "data-lazy-src", "data-url", "data-image"):
                if values.get(key):
                    self.items.append((values[key], alt or f"{tag}:{key}"))
            for key in ("srcset", "data-srcset"):
                if values.get(key):
                    first = values[key].split(",")[0].strip().split(" ")[0]
                    if first:
                        self.items.append((first, alt or f"{tag}:{key}"))

        if tag in ("source", "video", "audio"):
            for key in ("src", "poster"):
                if values.get(key):
                    self.items.append((values[key], f"{tag}:{key}"))

        for key in ("style", "data-background", "data-bg"):
            style = values.get(key, "")
            for match in CSS_URL_RE.finditer(style):
                self.items.append((match.group(2), f"{tag}:{key}"))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_chunks.append(data)

    @property
    def title(self) -> str:
        raw = self.meta_title or "".join(self.title_chunks)
        return " ".join(html.unescape(raw).split())


def page_metadata(markup: str) -> tuple[str, str]:
    normalized = normalize_markup(markup)
    title_match = TITLE_RE.search(normalized)
    title = (
        " ".join(html.unescape(title_match.group(1)).split())
        if title_match
        else ""
    )
    description = ""
    for raw_tag in META_RE.findall(normalized):
        attrs = {k.lower(): v for k, _, v in ATTR_RE.findall(raw_tag)}
        key = (attrs.get("property") or attrs.get("name") or "").lower()
        if key in ("og:title", "twitter:title") and not title:
            title = html.unescape(attrs.get("content", "")).strip()
        if key in ("og:description", "description"):
            description = html.unescape(attrs.get("content", "")).strip()
            break
    return title, description


def extract_candidates(markup: str, page_url: str) -> list[Candidate]:
    normalized = normalize_markup(markup)
    parser = _AssetParser()
    try:
        parser.feed(normalized)
        parser.close()
    except Exception:
        # Malformed inline JS should never prevent URL extraction.
        pass

    raw_items: list[tuple[str, str, str]] = [
        (url, _alt_for(source), source) for url, source in parser.items
    ]
    for match in CSS_URL_RE.finditer(normalized):
        raw_items.append((match.group(2), "", "css"))
    for match in RAW_URL_RE.finditer(normalized):
        raw = match.group(0)
        if IMAGE_HINT_RE.search(raw):
            raw_items.append((raw, "", "raw"))

    candidates: list[Candidate] = []
    seen: set[str] = set()
    for raw, alt, source in raw_items:
        url = _clean_url(raw, page_url)
        if not url or url in seen:
            continue
        path = urlparse(url).path.lower()
        suffix = next((ext for ext in IMAGE_EXTENSIONS if path.endswith(ext)), "")
        if not suffix and not IMAGE_HINT_RE.search(url):
            continue
        if DEFAULT_EXCLUDE_RE.search(path) or DEFAULT_EXCLUDE_RE.search(url):
            continue
        seen.add(url)
        candidates.append(Candidate(url=url, alt=_clean_alt(alt), source=source, order=len(candidates)))
    return candidates


def _alt_for(value: str) -> str:
    # Parser source labels are not captions.
    if re.fullmatch(
        r"(?:img|input|source|video|audio|meta|css|raw)(?::[a-z0-9_-]+)?",
        value,
        re.I,
    ):
        return ""
    if re.fullmatch(r"[a-z0-9_-]+:[a-z0-9_-]+", value, re.I):
        return ""
    if value.lower() in {"meta", "css", "raw"}:
        return ""
    return value.strip()


def _clean_alt(value: str) -> str:
    value = " ".join(html.unescape(value or "").split())
    if re.fullmatch(r"[a-z0-9_-]+:[a-z0-9_-]+", value, re.I):
        return ""
    if value.lower() in {"img", "image", "picture", "banner", "cover", "meta", "css", "raw"}:
        return ""
    if len(value) > 160:
        value = value[:157].rstrip() + "..."
    return value


def filter_candidates(
    candidates: Iterable[Candidate],
    include_pattern: str = "",
    exclude_pattern: str = "",
    prefer_patterns: Iterable[str] = (),
) -> list[Candidate]:
    include_re = re.compile(include_pattern, re.I) if include_pattern else None
    exclude_re = re.compile(exclude_pattern, re.I) if exclude_pattern else None
    prefer_res = [re.compile(pattern, re.I) for pattern in prefer_patterns]

    kept: list[Candidate] = []
    for candidate in candidates:
        if include_re and not include_re.search(candidate.url):
            continue
        if exclude_re and exclude_re.search(candidate.url):
            continue
        kept.append(candidate)

    if not prefer_res:
        return kept

    def score(candidate: Candidate) -> tuple[int, int]:
        points = sum(100 for pattern in prefer_res if pattern.search(candidate.url))
        return points, -candidate.order

    return sorted(kept, key=score, reverse=True)


def sniff_image(data: bytes) -> ImageInfo | None:
    if len(data) < 12:
        return None
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        width, height = struct.unpack(">II", data[16:24])
        return _info("png", "png", width, height)
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        width, height = struct.unpack("<HH", data[6:10])
        return _info("gif", "gif", width, height)
    if data[:2] == b"\xff\xd8":
        size = _jpeg_size(data)
        if size:
            return _info("jpeg", "jpg", *size)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        chunk = data[12:16]
        if chunk == b"VP8X" and len(data) >= 30:
            width = 1 + int.from_bytes(data[24:27], "little")
            height = 1 + int.from_bytes(data[27:30], "little")
            return _info("webp", "webp", width, height)
        if chunk == b"VP8 " and len(data) >= 30:
            width = struct.unpack("<H", data[26:28])[0] & 0x3FFF
            height = struct.unpack("<H", data[28:30])[0] & 0x3FFF
            return _info("webp", "webp", width, height)
        if chunk == b"VP8L" and len(data) >= 25:
            bits = int.from_bytes(data[21:25], "little")
            width = (bits & 0x3FFF) + 1
            height = ((bits >> 14) & 0x3FFF) + 1
            return _info("webp", "webp", width, height)
    if len(data) >= 16 and data[4:8] == b"ftyp" and data[8:12] in (b"avif", b"avis"):
        return ImageInfo(format="avif", extension="avif", width=0, height=0)
    return None


def _info(fmt: str, ext: str, width: int, height: int) -> ImageInfo | None:
    if width <= 0 or height <= 0 or width > 30000 or height > 30000:
        return None
    return ImageInfo(format=fmt, extension=ext, width=width, height=height)


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    i = 2
    sof_markers = {
        0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
        0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
    }
    while i + 9 < len(data):
        while i < len(data) and data[i] == 0xFF:
            i += 1
        if i >= len(data):
            return None
        marker = data[i]
        i += 1
        if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
            continue
        if i + 1 >= len(data):
            return None
        length = struct.unpack(">H", data[i:i + 2])[0]
        if length < 2 or i + length > len(data):
            return None
        if marker in sof_markers:
            if i + 7 > len(data):
                return None
            height, width = struct.unpack(">HH", data[i + 3:i + 7])
            return width, height
        i += length
    return None


def passes_asset_filter(info: ImageInfo | None, data_size: int, cfg: dict) -> tuple[bool, str]:
    if info is None:
        return False, "无法识别图片格式"
    if info.format == "gif":
        return False, "跳过 GIF"
    if info.format == "avif" or not info.width or not info.height:
        return False, "暂不支持 AVIF 尺寸解析"
    if data_size < int(cfg.get("min_file_bytes", 6000)):
        return False, "文件过小"
    if data_size > int(cfg.get("max_file_bytes", 6 * 1024 * 1024)):
        return False, "超过单文件大小上限"
    if info.width < int(cfg.get("min_width", 600)):
        return False, "宽度不足"
    if info.height < int(cfg.get("min_height", 420)):
        return False, "高度不足"
    if min(info.width, info.height) < int(cfg.get("min_short_side", 360)):
        return False, "短边不足"
    if max(info.width, info.height) < int(cfg.get("min_long_side", 700)):
        return False, "长边不足"
    ratio = info.width / info.height
    if ratio < float(cfg.get("min_ratio", 0.42)) or ratio > float(cfg.get("max_ratio", 2.35)):
        return False, "画面比例不在海报范围"
    return True, ""


def infer_dimensions_from_url(url: str) -> tuple[int, int] | None:
    """Fallback used only for tests and diagnostics; real filtering uses image bytes."""
    match = SIZE_SUFFIX_RE.search(url)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))
