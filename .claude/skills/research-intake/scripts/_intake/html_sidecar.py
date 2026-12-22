"""Independent, offline discovery over complete retained artifacts.

Offsets index decoded source characters and its UTF-8 encoding (replacement decoding).
Raw hashes and raw_bytes always describe the original retained bytes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

from .canonical import canonical_arxiv_id, parse_arxiv_url

PARSER_ID = "research-intake/html-sidecar/v1"
_URL = re.compile(r'https?://[^\s<>"\[\]]+')
_MD = re.compile(r'\[([^\]]+)\]\(([^\s)]+)(?:\s+"[^"]*")?\)')
_UNITS = re.compile(
    r"(?<!\w)(?:TB/s|GB/s|tokens/s|tok/s|TFLOP|FLOP|GiB|MiB|GB|MB|ms|us|µs|ns|bpw|PPL|KLD|pp|s|x)(?!\w)|[%×]"
)
_RESULT = re.compile(
    r"result|ablation|scaling|comparison|accuracy|latency|throughput|loss|\bPPL\b|\bKLD\b|curve|plot|benchmark",
    re.IGNORECASE,
)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parser_sha256() -> str:
    return _sha(Path(__file__).read_bytes())


def normalize_link_identity(url: str) -> tuple[str, str]:
    try:
        p = urlsplit(url)
    except ValueError:
        return url, "other"
    host = (p.hostname or "").lower().removeprefix("www.")
    bits = [x for x in p.path.strip("/").split("/") if x]
    normalized = urlunsplit(
        (p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), p.query, "")
    )
    github_reserved = set(
        "join login features pricing enterprise marketplace explore topics collections trending "
        "events sponsors about security contact fluidicon.png site customer-stories readme "
        "solutions team orgs search settings notifications issues pulls codespaces copilot".split()
    )
    hf_reserved = set(
        "blog docs posts tasks enterprise pricing join login settings new organizations models "
        "datasets spaces collections inference-endpoints inference-providers hardware learn chat "
        "support security privacy terms brand assets papers".split()
    )
    if host == "github.com" and bits and (
        bits[0].lower() in github_reserved
        or p.path.lower().endswith((".png", ".svg", ".ico"))
    ):
        return "url:" + normalized, "other"
    if host == "github.com" and bits:
        if len(bits) == 1:
            return f"github_org:{bits[0].lower()}", "github_org"
        bits[1] = bits[1].removesuffix(".git")
        kind = "github_repo"
        if len(bits) > 2:
            kind = {"pull": "github_pr", "issues": "github_issue"}.get(
                bits[2], "github_subpath"
            )
        return "github:" + "/".join([bits[0].lower(), bits[1].lower(), *bits[2:]]), kind
    if host == "huggingface.co" and bits:
        if bits[0] == "papers" and len(bits) == 2 and re.fullmatch(
            r"\d{4}\.\d{4,5}(?:v\d+)?", bits[1]
        ):
            return "arxiv:" + bits[1], "arxiv"
        if bits[0].lower() in hf_reserved and not (
            bits[0] in {"datasets", "spaces", "collections"} and len(bits) >= 3
        ):
            return "url:" + normalized, "other"
        kinds = {"datasets": "dataset", "spaces": "space", "collections": "collection"}
        kind = kinds.get(bits[0], "model")
        if bits[0] in kinds:
            bits = bits[1:]
        if len(bits) < 2:
            return "hf:org:" + "/".join(bits), "hf_org"
        return f"hf:{kind}:" + "/".join(bits[:2]), "hf_" + kind
    arxiv = parse_arxiv_url(url)
    if arxiv:
        return "arxiv:" + arxiv[0] + (arxiv[1] or ""), "arxiv"
    if host == "ze" "nodo.org" and len(bits) >= 2 and bits[0] in {"record", "records"}:
        return "ze" "nodo:" + bits[1], "ze" "nodo"
    identity = urlunsplit(
        (p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), p.query, "")
    )
    if host in {"opensource.org", "creativecommons.org", "spdx.org"} or any(
        x.lower() in {"license", "license.md", "license.txt"} for x in bits
    ):
        return identity, "license"
    return identity, "project" if p.scheme in {"http", "https"} and not p.path.strip(
        "/"
    ) else "other"


class _Node:
    def __init__(self, tag, attrs, start, parent=None):
        self.tag, self.attrs, self.start, self.parent = (
            tag,
            {key: value or "" for key, value in attrs},
            start,
            parent,
        )
        self.end = start
        self.children = []
        self.parts = []

    def text(self):
        return " ".join(" ".join(self.parts).split())

    def ancestry(self):
        node = self
        while node:
            yield node
            node = node.parent

    def marker(self):
        return self.attrs.get("class", "") + " " + self.attrs.get("id", "")


class HTMLSidecarParser(HTMLParser):
    """Retain a source-ranged tree; never truncate input or discard chrome links."""

    def __init__(self, source: str = ""):
        super().__init__(convert_charrefs=True)
        self.source = source
        self.lines = [0] + [m.end() for m in re.finditer("\n", source)]
        self.root = _Node("document", [], 0)
        self.stack = [self.root]
        self.nodes = []
        self.visible = []

    def feed(self, data):
        # Also support ordinary HTMLParser usage with no constructor source.
        if not self.source:
            self.source = data
            self.lines = [0] + [m.end() for m in re.finditer("\n", data)]
        elif self.rawdata or self.getpos() != (1, 0):
            self.source += data
            self.lines = [0] + [m.end() for m in re.finditer("\n", self.source)]
        super().feed(data)

    def source_offset(self):
        line, col = self.getpos()
        return self.lines[line - 1] + col

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, attrs, self.source_offset(), self.stack[-1])
        self.stack[-1].children.append(node)
        self.nodes.append(node)
        node.end = node.start + len(self.get_starttag_text())
        if tag not in {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        }:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if self.stack[-1].tag == tag:
            self.stack.pop()

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                end = self.source.find(">", self.source_offset())
                for node in self.stack[i:]:
                    node.end = len(self.source) if end < 0 else end + 1
                del self.stack[i:]
                break

    def handle_data(self, data):
        if not any(n.tag in {"script", "style"} for n in self.stack):
            self.visible.append(data)
        for node in self.stack:
            node.parts.append(data)

    def close(self):
        super().close()
        for node in self.stack:
            node.end = len(self.source)


def _base(raw, source_url, entry_id, effective_url, media_type, source_category, kind):
    identity, artifact_type = normalize_link_identity(effective_url or source_url)
    inferred_category = {
        "github_repo": "repo",
        "github_subpath": "repo",
        "github_pr": "pr",
        "github_issue": "issue",
        "hf_model": "model_card",
    }.get(artifact_type, "other")
    match = canonical_arxiv_id(identity[6:]) if identity.startswith("arxiv:") else None
    return {
        "schema_version": 1,
        "entry_id": entry_id,
        "source_kind": kind,
        "source_category": source_category or ("paper" if match else inferred_category),
        "media_type": media_type,
        "raw_sha256": _sha(raw),
        "raw_bytes": len(raw),
        "content_bytes": len(raw),
        "extracted_text_bytes": 0,
        "effective_url": effective_url or source_url,
        "source_url": source_url,
        "arxiv_base": match[0] if match else None,
        "arxiv_version": int(match[1][1:]) if match and match[1] else None,
        "version_resolution": ("resolved" if match[1] else "unresolved")
        if match
        else "not_applicable",
        "parser_id": PARSER_ID,
        "parser_sha256": parser_sha256(),
        "parse_complete": True,
        "page_count": None,
        "article": {"title": None, "authors": [], "license_signals": []},
        "raw_table_count": 0,
        "data_table_count": 0,
        "result_figure_count": 0,
        "is_abstract_or_error_wrapper": False,
        "wrapper_reason": None,
        "links": [],
        "tables": [],
        "figures": [],
        "headings": [],
        "equations": [],
    }


def _relationship(link, strong_header=False):
    context = (link["context"] + " " + link["label"]).lower()
    if link["dom_region"] in {"nav", "footer", "header"}:
        return "chrome"
    if link["artifact_type"] in {"github_org", "hf_org"}:
        return "organization"
    if link["bib_item_id"] or link["dom_region"] == "bibliography":
        return "baseline"
    if re.search(
        r"our (?:code|repo|repository|implementation|models|weights)|code is available at|official repository|project page|we release|released at",
        context,
    ) and not re.search(r"\bbaseline|\bcompar(?:ed|ison) with\b", context):
        return "own"
    if re.search(
        r"\bbaseline|\bcompar(?:ed|ison)|\bbenchmark|\bbuilt on|\bbased on|\badapted from|\bforked from|\bdepends on|\bimplemented (?:with|in|using)\b",
        context,
    ):
        return (
            "benchmark"
            if "benchmark" in context
            else "baseline"
            if re.search("baseline|compar", context)
            else "dependency"
        )
    if (
        strong_header
        and link["artifact_type"]
        in {
            "github_repo",
            "github_subpath",
            "hf_model",
            "hf_dataset",
            "hf_space",
            "project",
        }
        and re.fullmatch(
            r"\[?(code|models?|dataset|demo)\]?", link["label"].strip(), re.IGNORECASE
        )
    ):
        return "own"
    return "unknown"


def _header_identity_match(link, title, authors):
    """Use article identity only in title/abstract/header blocks, after negative checks."""
    if link["artifact_type"] not in {
        "github_repo",
        "github_subpath",
        "hf_model",
        "hf_dataset",
        "hf_space",
        "project",
    }:
        return False
    target = re.sub(r"[^a-z0-9]", "", urlsplit(link["url"]).path.lower())
    title_tokens = [
        t
        for t in re.findall(r"[a-z0-9]+", (title or "").lower())
        if len(t) >= 4
        and t
        not in {
            "with",
            "from",
            "using",
            "learning",
            "model",
            "models",
            "language",
            "efficient",
        }
    ]
    author_token = (
        re.sub(r"[^a-z0-9]", "", authors[0].split()[-1].lower()) if authors else ""
    )
    return any(token in target for token in title_tokens) or bool(
        len(author_token) >= 4 and author_token in target
    )


def _link(
    href,
    label,
    channel,
    source,
    start,
    base,
    context="",
    region="body",
    section=None,
    bib=None,
    strong_header=False,
):
    try:
        url = urljoin(base, href)
    except ValueError:
        url = href
    identity, kind = normalize_link_identity(url)
    full_context = context
    context = context[:400]
    link = {
        "href": href,
        "url": url,
        "normalized_id": identity,
        "artifact_type": kind,
        "label": label,
        "channel": channel,
        "dom_region": region,
        "section_id": section,
        "char_offset": start,
        "byte_offset": len(source[:start].encode("utf-8")),
        "context": context,
        "context_sha256": _sha(context.encode()),
        "bib_item_id": bib,
    }
    link["relationship"] = _relationship(
        {**link, "context": full_context}, strong_header
    )
    return link


def _range(source, start, end):
    return {
        "byte_start": len(source[:start].encode()),
        "byte_end": len(source[:end].encode()),
    }


def _table(
    source,
    start,
    end,
    index,
    text,
    caption="",
    heading="",
    headers=None,
    rows=0,
    cols=0,
    id=None,
):
    return dict(
        id=id or f"table-{index}",
        index=index,
        caption=caption,
        heading=heading,
        headers=headers or [],
        row_count=rows,
        col_count=cols,
        has_numeric_metrics=bool(re.search(r"\d", text)),
        units_seen=sorted(set(_UNITS.findall(text))),
        text_preview=text[:600],
        **_range(source, start, end),
        sha256=_sha(source[start:end].encode()),
    )


def _figure(
    source, start, end, index, caption, heading="", alt="", asset=None, id=None
):
    text = f"{caption} {heading} {alt}"
    overview_only = bool(
        re.search(r"overview|pipeline", caption + " " + alt, re.IGNORECASE)
    ) and not _RESULT.search(caption + " " + alt)
    result = (
        not overview_only
        and bool(_RESULT.search(text))
        and not re.search(r"logo|icon|overview.only|pipeline.only", text, re.IGNORECASE)
    )
    return dict(
        id=id or f"figure-{index}",
        index=index,
        caption=caption,
        alt=alt,
        asset_url=asset,
        heading=heading,
        is_result_figure=result,
        raster_only=True,
        **_range(source, start, end),
        sha256=_sha(source[start:end].encode()),
    )


def _finish(result, text):
    result["extracted_text_bytes"] = len(text.encode())
    result["data_table_count"] = len(result["tables"])
    result["result_figure_count"] = sum(
        f["is_result_figure"] for f in result["figures"]
    )
    url = urlsplit(result["effective_url"])
    reason = None
    if url.hostname in {"arxiv.org", "export.arxiv.org"}:
        if url.path.startswith("/abs/"):
            reason = "arxiv_abstract"
        elif url.path.startswith("/html/"):
            text_bytes = len(text.encode())
            if text_bytes < 5000 or (
                text_bytes < 15000
                and len(result["headings"]) <= 3
                and re.search(
                    r"no html|html is not available|unable to convert|conversion failed",
                    text,
                    re.IGNORECASE,
                )
            ):
                reason = "arxiv_rendering_error"
    if len(text) < 5000 and re.search(
        r"just a moment|enable javascript", text, re.IGNORECASE
    ):
        reason = "challenge_wrapper"
    result["wrapper_reason"] = reason
    result["is_abstract_or_error_wrapper"] = reason is not None
    return result


def _layout_table(node):
    classes = set(node.attrs.get("class", "").split())
    return node.tag == "table" and (
        {"d-block", "user-select-contain"} <= classes
        or "data-paste-markdown-skip" in node.attrs
        or bool(classes & {"diff-table", "js-diff-table", "file-diff-split"})
    )


def _extra_authors(result, extra_authors):
    if not result["article"]["authors"] and extra_authors:
        result["article"]["authors"] = list(dict.fromkeys(
            cleaned for author in extra_authors
            if (cleaned := " ".join(author.split())) and cleaned.lower() != "unknown"
        ))


def extract_html_sidecar(
    raw: bytes,
    source_url: str,
    *,
    entry_id: str = "",
    effective_url: str | None = None,
    media_type: str = "text/html",
    source_category: str | None = None,
    extra_authors: list[str] | None = None,
) -> dict:
    source = raw.decode("utf-8", errors="replace")
    result = _base(
        raw, source_url, entry_id, effective_url, media_type, source_category, "html"
    )
    parser = HTMLSidecarParser(source)
    parser.feed(source)
    parser.close()
    nodes = parser.nodes
    base = result["effective_url"]
    for node in nodes:
        if node.tag == "base" and node.attrs.get("href"):
            base = urljoin(base, node.attrs["href"])
            break
    identity_title = next(
        (
            n.attrs.get("content")
            for n in nodes
            if n.tag == "meta" and n.attrs.get("name") == "citation_title"
        ),
        None,
    )
    identity_title = identity_title or next(
        (n.text() for n in nodes if n.tag == "h1" or n.tag == "title"), None
    )
    identity_authors = [
        n.attrs["content"]
        for n in nodes
        if n.tag == "meta"
        and n.attrs.get("name") == "citation_author"
        and n.attrs.get("content")
    ]
    identity_authors += [
        n.text() for n in nodes if "ltx_personname" in n.marker() and n.text()
    ]
    heading = ""
    section = None
    for node in nodes:
        ancestors = list(node.ancestry())
        protected = any(
            n.tag == "article"
            or any(
                x in n.marker()
                for x in ("ltx_document", "ltx_title", "ltx_abstract", "ltx_authors")
            )
            for n in ancestors
        )
        region = "body"
        for n in ancestors:
            mark = n.marker().lower()
            if (
                "bibliograph" in mark
                or "bibitem" in mark
                or n.attrs.get("role") == "doc-bibliography"
            ):
                region = "bibliography"
                break
            if "abstract" in mark:
                region = "abstract"
                break
            if (
                n.tag in {"nav", "footer"}
                or any(
                    x in mark
                    for x in (
                        "ltx_page_navbar",
                        "ltx_page_footer",
                        "header-wrapper",
                        "appheader",
                    )
                )
                or (n.tag == "header" and not protected)
            ):
                region = "footer" if n.tag == "footer" or "footer" in mark else "nav"
                break
            if n.tag in {"table", "figure"}:
                region = n.tag
        bib = next(
            (n.attrs.get("id") for n in ancestors if "bibitem" in n.marker().lower()),
            None,
        )
        context_node = next(
            (
                n
                for n in ancestors
                if n.tag in {"p", "li", "header", "figcaption"}
                or "abstract" in n.marker()
            ),
            node.parent,
        )
        context = context_node.text()
        strong = any(
            n.tag in {"header", "h1"}
            or any(
                x in n.marker() for x in ("ltx_title", "ltx_abstract", "ltx_authors")
            )
            for n in ancestors
        )
        if re.fullmatch("h[1-6]", node.tag):
            heading = node.text()
            section = node.attrs.get("id")
            result["headings"].append(
                dict(
                    level=int(node.tag[1]),
                    id=section,
                    text=heading,
                    **_range(source, node.start, node.end),
                )
            )
        if (
            node.tag == "title" or ("ltx_title" in node.marker() and node.tag == "h1")
        ) and not result["article"]["title"]:
            result["article"]["title"] = node.text()
        if node.tag == "meta":
            key = (node.attrs.get("name") or node.attrs.get("property") or "").lower()
            value = node.attrs.get("content", "")
            if key == "citation_author" and value:
                result["article"]["authors"].append(value)
            if key in {"citation_title", "og:title"} and value:
                result["article"]["title"] = value
            if "license" in key:
                result["article"]["license_signals"].append(
                    {"channel": "meta", "text": value, "url": ""}
                )
        if node.text() and (
            "ltx_personname" in node.marker()
            or (
                node.tag == "a"
                and any("authors" in n.marker().split() for n in ancestors)
            )
        ):
            result["article"]["authors"].append(node.text())
        if node.tag in {"a", "link"} and node.attrs.get("href"):
            href = node.attrs["href"]
            link = _link(
                href,
                node.text(),
                "html_a",
                source,
                node.start,
                base,
                context,
                region,
                section,
                bib,
                strong,
            )
            if (
                strong
                and link["relationship"] == "unknown"
                and _header_identity_match(link, identity_title, identity_authors)
            ):
                link["relationship"] = "own"
            result["links"].append(link)
            if link["artifact_type"] == "license" or "license" in node.attrs.get(
                "rel", ""
            ):
                result["article"]["license_signals"].append(
                    {"channel": "link", "text": node.text(), "url": link["url"]}
                )
        if node.tag == "img" and re.search(
            r"licen[sc]e|\bMIT\b|Apache|BSD|GPL",
            node.attrs.get("alt", ""),
            re.IGNORECASE,
        ):
            result["article"]["license_signals"].append(
                {
                    "channel": "badge",
                    "text": node.attrs["alt"],
                    "url": urljoin(base, node.attrs.get("src", "")),
                }
            )
        if node.tag == "script":
            try:
                payload = json.loads("".join(node.parts))
            except (ValueError, TypeError):
                continue
            channel = (
                "json_ld"
                if node.attrs.get("type") == "application/ld+json"
                else "github_readme_json"
            )

            def walk(value, key="", organization=False, channel=channel, node=node):
                if isinstance(value, dict):
                    org = organization or value.get("@type") in (
                        "Organization",
                        "Corporation",
                    )
                    for k, v in value.items():
                        if channel == "json_ld" and k in {"author", "creator"}:
                            authors = v if isinstance(v, list) else [v]
                            result["article"]["authors"].extend(
                                a.get("name", "") if isinstance(a, dict) else a
                                for a in authors
                                if isinstance(a, (str, dict))
                            )
                        walk(v, k, org or k == "publisher")
                elif isinstance(value, list):
                    for v in value:
                        walk(v, key, organization)
                elif isinstance(value, str):
                    if channel == "github_readme_json" and key in {
                        "richText",
                        "readme",
                    }:
                        nested = (
                            extract_html_sidecar(
                                value.encode(), base, source_category="repo"
                            )
                            if "<" in value
                            else extract_text_sidecar(value.encode(), base)
                        )
                        for link in nested["links"]:
                            link.update(
                                channel=channel,
                                char_offset=node.start,
                                byte_offset=len(source[: node.start].encode()),
                            )
                            result["links"].append(link)
                        result["content_bytes"] = max(
                            result["content_bytes"]
                            if result["content_bytes"] != len(raw)
                            else 0,
                            nested["extracted_text_bytes"],
                        )
                    elif channel == "json_ld":
                        for match in _URL.finditer(value):
                            link = _link(
                                match[0], "", channel, source, node.start, base, value
                            )
                            if organization:
                                link["relationship"] = "organization"
                            result["links"].append(link)

            walk(payload)
        is_table = node.tag == "table" or "ltx_table" in node.marker().split()
        if node.tag == "table":
            result["raw_table_count"] += 1
        if is_table and not _layout_table(node):
            descendants = [n for n in nodes if node in list(n.ancestry())[1:]]
            caption = next(
                (
                    n.text()
                    for n in descendants
                    if n.tag in {"caption", "figcaption"} or "ltx_caption" in n.marker()
                ),
                "",
            )
            headers = [n.text() for n in descendants if n.tag == "th"]
            equation = any(
                re.search(r"ltx_(?:equation|eqn_table|align_)", n.marker())
                for n in ancestors
            )
            nested = any(
                (n.tag == "table" and not _layout_table(n))
                or "ltx_table" in n.marker().split()
                for n in ancestors[1:]
            )
            if not nested and (
                not equation
                or caption
                or headers
                or "ltx_table" in node.marker().split()
            ):
                rows = [n for n in descendants if n.tag == "tr"]
                cols = max(
                    (sum(c.tag in {"td", "th"} for c in n.children) for n in rows),
                    default=0,
                )
                result["tables"].append(
                    _table(
                        source,
                        node.start,
                        node.end,
                        len(result["tables"]) + 1,
                        node.text(),
                        caption,
                        heading,
                        headers,
                        len(rows),
                        cols,
                        node.attrs.get("id"),
                    )
                )
        if (
            node.tag == "figure" or "ltx_figure" in node.marker().split()
        ) and "ltx_table" not in node.marker().split():
            if any(
                n.tag == "figure" or "ltx_figure" in n.marker().split()
                for n in ancestors[1:]
            ):
                continue
            descendants = [n for n in nodes if node in list(n.ancestry())[1:]]
            caption = next(
                (
                    n.text()
                    for n in descendants
                    if n.tag == "figcaption" or "ltx_caption" in n.marker()
                ),
                "",
            )
            images = [n for n in descendants if n.tag == "img"]
            alt = " ".join(n.attrs.get("alt", "") for n in images)
            asset = urljoin(base, images[0].attrs.get("src", "")) if images else None
            figure = _figure(
                source,
                node.start,
                node.end,
                len(result["figures"]) + 1,
                caption,
                heading,
                alt,
                asset,
                node.attrs.get("id"),
            )
            figure["raster_only"] = bool(images) and not any(
                n.tag in {"svg", "math"} for n in descendants
            )
            result["figures"].append(figure)
        if re.search(r"ltx_equation(?:group)?\b", node.marker()) or node.tag == "math":
            result["equations"].append(
                dict(
                    id=node.attrs.get("id"),
                    label=node.text(),
                    **_range(source, node.start, node.end),
                )
            )
    result["article"]["authors"] = list(
        dict.fromkeys(
            a for a in result["article"]["authors"] if a and a.lower() != "unknown"
        )
    )
    if result["source_category"] in {"repo", "blog", "model_card", "pr", "issue"}:
        containers = [
            n
            for n in nodes
            if n.tag in {"article", "main"} or "markdown-body" in n.marker().split()
        ]
        if containers:
            container = next(
                (
                    n
                    for n in containers
                    if n.tag == "article" or "markdown-body" in n.marker().split()
                ),
                containers[0],
            )
            result["content_bytes"] = len(container.text().encode())
    text = " ".join(" ".join(parser.visible).split())
    for match in re.finditer(r"SPDX-License-Identifier:\s*([^\n<]+)", source):
        result["article"]["license_signals"].append(
            {"channel": "spdx", "text": match[0], "url": ""}
        )
    for match in re.finditer(
        r"[^.!?\n]*(?:licensed under|license:|licence:)[^.!?\n]*", text, re.IGNORECASE
    ):
        result["article"]["license_signals"].append(
            {"channel": "text", "text": match[0].strip(), "url": ""}
        )
    _extra_authors(result, extra_authors)
    return _finish(result, text)


def extract_text_sidecar(
    raw: bytes,
    source_url: str,
    *,
    entry_id: str = "",
    effective_url: str | None = None,
    media_type: str = "text/plain",
    source_category: str | None = None,
    extra_authors: list[str] | None = None,
) -> dict:
    source = raw.decode("utf-8", errors="replace")
    kind = (
        "markdown"
        if "markdown" in media_type
        or urlsplit(source_url).path.endswith((".md", ".markdown"))
        else "text"
    )
    result = _base(
        raw, source_url, entry_id, effective_url, media_type, source_category, kind
    )
    spans = []
    for match in _MD.finditer(source):
        spans.append(match.span())
        result["links"].append(
            _link(
                match[2],
                match[1],
                "markdown",
                source,
                match.start(),
                result["effective_url"],
                source[
                    max(0, source.rfind("\n", 0, match.start()) + 1) : source.find(
                        "\n", match.end()
                    )
                    if "\n" in source[match.end() :]
                    else len(source)
                ],
            )
        )
    for match in _URL.finditer(source):
        if not any(a <= match.start() < b for a, b in spans):
            result["links"].append(
                _link(
                    match[0].rstrip(".,;)"),
                    "",
                    "plain_url",
                    source,
                    match.start(),
                    result["effective_url"],
                    source[max(0, match.start() - 150) : match.end() + 150],
                )
            )
    for match in re.finditer(r"(?m)^(#{1,6})\s+(.+)$", source):
        result["headings"].append(
            dict(
                level=len(match[1]),
                id=None,
                text=match[2],
                **_range(source, *match.span()),
            )
        )
        if not result["article"]["title"]:
            result["article"]["title"] = match[2]
    for match in re.finditer(
        r"(?im)^.*(?:license|licence|SPDX-License-Identifier).*$", source
    ):
        result["article"]["license_signals"].append(
            {
                "channel": "spdx" if "SPDX" in match[0] else "text",
                "text": match[0],
                "url": "",
            }
        )
    _extra_authors(result, extra_authors)
    return _finish(result, source)


def extract_pdf_sidecar(
    raw: bytes,
    source_url: str,
    *,
    entry_id: str = "",
    effective_url: str | None = None,
    source_category: str = "paper",
    extra_authors: list[str] | None = None,
) -> dict:
    pymupdf = _pdf_backend()
    if pymupdf is None:
        result = _base(raw, source_url, entry_id, effective_url, "application/pdf", source_category, "pdf")
        result.update(parse_complete=False, extraction_status="pdf_backend_unavailable",
                      status="pdf_backend_unavailable", raw_table_count=None, data_table_count=None,
                      result_figure_count=None, wrapper_reason="pdf_backend_unavailable")
        return result
    with pymupdf.open(stream=raw, filetype="pdf") as doc:
        pages = [page.get_text() for page in doc]
        text = "\n".join(pages)
        result = extract_text_sidecar(
            text.encode(),
            source_url,
            entry_id=entry_id,
            effective_url=effective_url,
            media_type="application/pdf",
            source_category=source_category,
        )
        result.update(
            source_kind="pdf",
            raw_sha256=_sha(raw),
            raw_bytes=len(raw),
            content_bytes=len(text.encode()),
            page_count=len(doc),
        )
        result["article"]["title"] = doc.metadata.get("title") or None
        result["article"]["authors"] = [
            a.strip()
            for a in re.split(r";|\n", doc.metadata.get("author") or "")
            if a.strip() and a.strip().lower() != "unknown"
        ]
        for link in result["links"]:
            link["channel"] = "pdf_text"
        offset = 0
        for page, page_text in zip(doc, pages):
            for annotation in page.get_links():
                if annotation.get("uri"):
                    result["links"].append(
                        _link(
                            annotation["uri"],
                            "",
                            "pdf_annot",
                            text,
                            offset,
                            result["effective_url"],
                            page_text[:400],
                        )
                    )
            offset += len(page_text) + 1
        for match in re.finditer(
            r"(?im)^\s*(Table|Figure|Fig\.)\s+(\d+)\s*[:.]\s*(.*)$", text
        ):
            if match[1].lower() == "table":
                result["tables"].append(
                    _table(
                        text,
                        *match.span(),
                        len(result["tables"]) + 1,
                        match[0],
                        match[0],
                    )
                )
            else:
                result["figures"].append(
                    _figure(text, *match.span(), len(result["figures"]) + 1, match[0])
                )
        _extra_authors(result, extra_authors)
        return _finish(result, text)


def _pdf_backend():
    """Optional backend, imported only for an explicitly requested PDF operation."""
    try:
        import pymupdf
        return pymupdf
    except ImportError:
        try:
            import fitz
            return fitz if callable(getattr(fitz, "open", None)) else None
        except ImportError:
            return None


def extract_pdf_pages(raw_bytes: bytes) -> dict | None:
    """Return page text and annotations, or None when pdf_backend_unavailable.

    Callers propagate the typed pdf_backend_unavailable status to their sidecar.
    No text, page count or completeness is inferred in the unavailable branch.
    """
    backend = _pdf_backend()
    if backend is None:
        return None
    with backend.open(stream=raw_bytes, filetype="pdf") as document:
        pages = [{"page": i + 1, "text": page.get_text(), "links": page.get_links()}
                 for i, page in enumerate(document)]
        return {"status": "ok", "pages": pages, "page_count": len(pages),
                "text": "\n".join(page["text"] for page in pages),
                "metadata": dict(document.metadata), "raw_sha256": _sha(raw_bytes),
                "backend": "PyMuPDF", "backend_version": str(getattr(backend, "VersionBind", "unknown"))}


def build_sidecar_from_bytes(entry_id, url, effective_url, raw_bytes, media_type,
                             *, source_category=None, version_resolution=None,
                             arxiv_base=None, arxiv_version=None, extra_authors=None) -> dict:
    from .canonical import safe_id_filename
    if not safe_id_filename(entry_id):
        raise ValueError("entry_id must be a safe ASCII filename component")
    if not isinstance(raw_bytes, bytes):
        raise TypeError("raw_bytes must be bytes")
    media = media_type.split(";")[0].strip().lower()
    options = dict(entry_id=entry_id, effective_url=effective_url,
                   source_category=source_category, extra_authors=extra_authors)
    if media == "application/pdf":
        options["source_category"] = source_category or "paper"
        result = extract_pdf_sidecar(raw_bytes, url, **options)
    elif media in {"text/html", "application/xhtml+xml"}:
        result = extract_html_sidecar(raw_bytes, url, media_type=media, **options)
    elif media in {"text/plain", "text/markdown", "text/x-diff", "text/x-patch"}:
        result = extract_text_sidecar(raw_bytes, url, media_type=media, **options)
    else:
        raise ValueError(f"unsupported discovery media type: {media}")
    for key, value in (("version_resolution", version_resolution), ("arxiv_base", arxiv_base),
                       ("arxiv_version", arxiv_version)):
        if value is not None:
            result[key] = value
    return result


def build_sidecar_from_artifact(entry_id, artifact, *, root: Path | None = None) -> dict:
    from .raw_anchor_store import read_raw_bytes
    raw = read_raw_bytes(artifact, root=root)
    return build_sidecar_from_bytes(entry_id, artifact["entry_url"], artifact["effective_url"],
                                    raw, artifact["media_type"])


def write_sidecar(out_dir: Path, entry_id: str, sidecar: dict) -> Path:
    from .canonical import safe_id_filename
    from .formats import write_json_atomic
    if not safe_id_filename(entry_id):
        raise ValueError("entry_id must be a safe ASCII filename component")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{entry_id}.json"
    write_json_atomic(path, sidecar)
    return path
