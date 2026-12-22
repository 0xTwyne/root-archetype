"""Versioned text extraction and source-bound retained-byte anchor verification."""
from __future__ import annotations

import hashlib
import inspect
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .canonical import parse_arxiv_url, quote_sha256
from .raw_anchor_store import (
    ArtifactUnavailable, MAX_BYTES, read_raw_bytes, store_raw_bytes, validate_artifact_metadata,
)

EXTRACTOR_ID = "research-intake/machine-anchor-html-text/v1"
SUPPORTED_MEDIA_TYPES = set({"text/html", "application/xhtml+xml", "text/plain"})


def extract_text(raw_bytes: bytes, media_type: str) -> str:
    """Decode one supported response using the versioned anchor extractor."""
    if media_type not in SUPPORTED_MEDIA_TYPES:
        raise ArtifactUnavailable(f"unsupported source media type: {media_type}")
    source = raw_bytes.decode("utf-8", errors="strict")
    if media_type in {"text/html", "application/xhtml+xml"}:
        source = re.sub(r"(?is)<(script|style).*?</\1>", " ", source)
        source = re.sub(r"(?s)<[^>]+>", " ", source)
        source = (source.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
                        .replace("&quot;", '"').replace("&#39;", "'").replace("&nbsp;", " "))
    return re.sub(r"\s+", " ", source).strip()



def extractor_sha256() -> str:
    identity = "\0".join((EXTRACTOR_ID, inspect.getsource(extract_text),
                            "\n".join(sorted(SUPPORTED_MEDIA_TYPES))))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _arxiv_host(url):
    return urlsplit(url).hostname in {"arxiv.org", "export.arxiv.org", "ar5iv.labs.arxiv.org"}


def _same_revision(urls):
    parsed = [parse_arxiv_url(url) for url in urls]
    if any(_arxiv_host(url) for url in urls):
        if any(value is None or value[1] is None for value in parsed) or len(set(parsed)) != 1:
            raise ArtifactUnavailable("arXiv source revision is not consistently version-pinned")


def fetch_document(url: str, *, root: Path | None = None, timeout: int = 20,
                   user_agent: str = "research-intake/2.0") -> dict:
    result = {"text": None, "source_artifact": None, "artifact": None,
              "status": "source_unavailable", "fetch_status": "source_unavailable", "anchored": False}
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise ArtifactUnavailable("source must be an HTTPS URL without credentials")
        revision = parse_arxiv_url(url)
        if _arxiv_host(url) and (revision is None or revision[1] is None):
            raise ArtifactUnavailable("arXiv entry URL requires an explicit version")
        requested = f"https://arxiv.org/html/{revision[0]}{revision[1]}" if revision else url
        request = urllib.request.Request(requested, headers={"User-Agent": user_agent})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(MAX_BYTES + 1)
            if not raw or len(raw) > MAX_BYTES:
                raise ArtifactUnavailable("source response is empty or exceeds the size limit")
            effective = response.geturl()
            if not response.headers.get("Content-Type"):
                raise ArtifactUnavailable("source response lacks Content-Type")
            media = response.headers.get_content_type().lower()
        text = extract_text(raw, media)
        result.update(text=text, effective_url=effective, requested_url=requested, media_type=media,
                      raw_sha256=hashlib.sha256(raw).hexdigest())
        if len(text) <= 400:
            raise ArtifactUnavailable("source text is too short for a full source anchor")
        _same_revision([url, requested, effective])
        artifact = store_raw_bytes(raw, {
            "entry_url": url, "requested_url": requested, "effective_url": effective,
            "retrieved_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "media_type": media, "extractor_id": EXTRACTOR_ID, "extractor_sha256": extractor_sha256(),
        }, root=root)
        result.update(source_artifact=artifact, artifact=artifact, anchored=artifact is not None,
                      status="ok" if artifact else "custody_unavailable",
                      fetch_status="ok" if artifact else "custody_unavailable")
        if artifact is None:
            result["detail"] = "unknown: no private artifact root is configured"
    except (ArtifactUnavailable, urllib.error.URLError, OSError, UnicodeError, ValueError, TypeError) as exc:
        result["detail"] = f"unknown: {exc}"
    return result


def verify_source_anchor(entry_url: str, source_revision: str, quote: str, quote_sha: str,
                         artifact: dict, *, root: Path | None = None,
                         claim: str | None = None) -> tuple[bool, str]:
    try:
        validate_artifact_metadata(artifact)
        if artifact["entry_url"] != entry_url:
            raise ArtifactUnavailable("entry URL does not match retained source metadata")
        _same_revision([artifact[key] for key in ("entry_url", "requested_url", "effective_url")])
        if artifact["extractor_id"] != EXTRACTOR_ID or artifact["extractor_sha256"] != extractor_sha256():
            raise ArtifactUnavailable("extractor identity does not match this verifier")
        if source_revision != artifact["effective_url"]:
            raise ArtifactUnavailable("anchor source revision disagrees with effective URL")
        document = extract_text(read_raw_bytes(artifact, root=root), artifact["media_type"])
        if not isinstance(quote, str) or not quote or quote not in document:
            raise ArtifactUnavailable("quoted span is absent from the extracted original")
        if quote_sha256(quote) != quote_sha:
            raise ArtifactUnavailable("normalized quote digest does not match")
        if claim is not None and (not isinstance(claim, str) or not numeric_agreement(claim, quote)):
            raise ArtifactUnavailable("claim magnitudes are not supported by the verified quote")
    except (ArtifactUnavailable, OSError, UnicodeError, ValueError, TypeError) as exc:
        return False, f"unknown: {exc}"
    return True, "verified"


_NUM = re.compile(r"(?<![\w.])(?<![A-Za-z]-)(\d+(?:\.\d+)?)\s*(%|x\b|k\b|b\b|pp\b|points?\b)?", re.I)
_YEARISH = re.compile(r"^(19|20|21|22|23|24|25|26)\d\d$")


def magnitudes(text: str) -> set[str]:
    """Numbers that carry meaning in a claim, normalized so 8.0 and 8 agree."""
    out = set()
    for val, _unit in _NUM.findall(text):
        if _YEARISH.match(val):
            continue
        norm = val.rstrip("0").rstrip(".") if "." in val else val
        out.add(norm)
    return out


def numeric_agreement(claim: str, quote: str) -> bool:
    """True unless the claim's magnitudes are absent from, or contradicted by, the span.

    A claim with no magnitudes is unaffected. A claim WITH magnitudes needs at least one of them
    present verbatim: a span carrying only different numbers is not a weaker match, it is evidence
    the claim is somewhere else — or wrong.
    """
    want = magnitudes(claim)
    if not want:
        return True
    return bool(want & magnitudes(quote))

