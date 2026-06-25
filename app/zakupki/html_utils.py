from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse


BASE_URL = "https://zakupki.gov.ru"
MAX_SAFE_WINDOWS_PATH = 240


def clean_text(value: str) -> str:
    value = html.unescape(value or "")
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def normalize_url(url: str, base_url: str = BASE_URL) -> str:
    url = (url or "").strip()
    url = url.replace("&amp;", "&")
    # zakupki.gov.ru sometimes emits raw query separators before names like
    # noticeGuid/regNumber. HTML parsers may interpret "&not" or "&reg" as
    # character references even without a semicolon, corrupting the URL.
    url = url.replace("¬iceGuid", "&noticeGuid")
    url = url.replace("®Number", "&regNumber")
    url = re.sub(r"&#(\d+);", lambda match: chr(int(match.group(1))), url)
    url = re.sub(r"&#x([0-9a-fA-F]+);", lambda match: chr(int(match.group(1), 16)), url)
    if not url:
        return ""
    return urljoin(base_url, url)


def sanitize_filename(value: str, fallback: str = "file", max_length: int = 180) -> str:
    value = clean_text(value) or fallback
    value = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", value)
    value = re.sub(r"\s+", " ", value).strip(" .")
    if not value:
        value = fallback
    return truncate_filename(value, max_length)


def truncate_filename(value: str, max_length: int) -> str:
    if len(value) <= max_length:
        return value
    suffix = Path(value).suffix
    if suffix and 1 < len(suffix) <= 12 and len(suffix) < max_length - 8:
        stem = value[: -len(suffix)].rstrip(" .")
        return (stem[: max_length - len(suffix)].rstrip(" .") + suffix)[:max_length]
    return value[:max_length].rstrip(" .")


def safe_child_path(parent: Path, preferred_name: str, fallback: str = "document") -> Path:
    parent_text = str(parent)
    remaining = MAX_SAFE_WINDOWS_PATH - len(parent_text) - 1
    max_name_length = max(32, min(140, remaining))
    return parent / sanitize_filename(preferred_name, fallback=fallback, max_length=max_name_length)


def dedupe_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    for index in range(2, 1000):
        candidate = parent / f"{stem} ({index}){suffix}"
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"Too many duplicate filenames for {path}")


class VisibleTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tokens: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript"}:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        value = clean_text(data)
        if value:
            self.tokens.append(value)


def visible_tokens(markup: str) -> list[str]:
    parser = VisibleTextParser()
    parser.feed(markup or "")
    return parser.tokens


def visible_text(markup: str) -> str:
    return "\n".join(visible_tokens(markup))


class Anchor:
    def __init__(self, href: str, attrs: dict[str, str], text: str = "") -> None:
        self.href = href
        self.attrs = attrs
        self.text = text


class AnchorParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.anchors: list[Anchor] = []
        self._current: dict[str, str] | None = None
        self._text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        attr_map = {key: value or "" for key, value in attrs}
        href = attr_map.get("href", "")
        self._current = attr_map | {"href": href}
        self._text_parts = []

    def handle_endtag(self, tag: str) -> None:
        if tag != "a" or self._current is None:
            return
        text = clean_text(" ".join(self._text_parts))
        self.anchors.append(Anchor(self._current.get("href", ""), self._current, text))
        self._current = None
        self._text_parts = []

    def handle_data(self, data: str) -> None:
        if self._current is not None:
            self._text_parts.append(data)


def extract_anchors(markup: str, base_url: str = BASE_URL) -> list[Anchor]:
    parser = AnchorParser()
    parser.feed(markup or "")
    for anchor in parser.anchors:
        anchor.href = normalize_url(anchor.href, base_url)
    return parser.anchors


def token_after(tokens: list[str], labels: list[str], max_scan: int = 12) -> str:
    label_lowers = [label.lower() for label in labels]
    for index, token in enumerate(tokens):
        token_lower = token.lower()
        if not any(label in token_lower for label in label_lowers):
            continue
        for candidate in tokens[index + 1 : index + 1 + max_scan]:
            if _is_value_candidate(candidate, label_lowers):
                return candidate
    return ""


def _is_value_candidate(value: str, labels: list[str]) -> bool:
    lowered = value.lower()
    if len(value) <= 1:
        return False
    if any(label in lowered for label in labels):
        return False
    if lowered in {"рублей", "₽", "информация отсутствует"}:
        return False
    return True


def basename_from_url(url: str) -> str:
    path = urlparse(url).path
    name = Path(path).name
    return sanitize_filename(name or "document")
