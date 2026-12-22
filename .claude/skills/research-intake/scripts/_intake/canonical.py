"""Conservative quote, URL and identifier canonicalization."""
from __future__ import annotations

import hashlib
import re
from datetime import date
from typing import Any
from urllib.parse import urlsplit, urlunsplit

_ARXIV = re.compile(r"(?P<base>(?:[0-9]{4}\.[0-9]{4,5}|[A-Za-z][A-Za-z0-9.-]*/[0-9]{7}))(?P<version>v[1-9][0-9]*)?")
_ARXIV_HOSTS = set({"arxiv.org", "export.arxiv.org", "ar5iv.labs.arxiv.org"})


def normalized_quote(text: str) -> str:
    return " ".join(text.split())


def quote_sha256(text: str) -> str:
    return hashlib.sha256(normalized_quote(text).encode("utf-8")).hexdigest()


def normalize_url(url: str) -> str:
    candidate = url.strip()
    parsed = urlsplit(candidate if "://" in candidate else "//" + candidate)
    host = parsed.netloc.lower().removeprefix("www.")
    scheme = parsed.scheme.lower()
    return urlunsplit((scheme if scheme not in {"http", "https"} else "", host,
                       parsed.path.rstrip("/"), parsed.query, parsed.fragment)).removeprefix("//")


def canonical_arxiv_id(raw: str) -> tuple[str, str | None] | None:
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    if "://" in value:
        return parse_arxiv_url(value)
    value = re.sub(r"^arxiv:", "", value, flags=re.I)
    value = re.sub(r"\.pdf$", "", value)
    match = _ARXIV.fullmatch(value)
    return (match["base"], match["version"]) if match else None


def parse_arxiv_url(url: str) -> tuple[str, str | None] | None:
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
        if (parsed.scheme.lower() not in {"http", "https"} or parsed.hostname not in _ARXIV_HOSTS
                or parsed.username is not None or parsed.password is not None):
            return None
        match = re.fullmatch(r"/(?:abs|pdf|html)/(.+)", parsed.path)
        return canonical_arxiv_id(match[1]) if match else None
    except ValueError:
        return None


def is_valid_iso_date(val: Any) -> bool:
    if not isinstance(val, str) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", val) is None:
        return False
    try:
        date.fromisoformat(val)
        return True
    except ValueError:
        return False


def safe_id_filename(entry_id: str) -> bool:
    return (isinstance(entry_id, str) and ".." not in entry_id
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", entry_id) is not None)
