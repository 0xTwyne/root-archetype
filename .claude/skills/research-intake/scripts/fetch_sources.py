#!/usr/bin/env python3
"""Bounded source fetching with private text custody and complete discovery sidecars."""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from _intake import html_sidecar, machine_anchor, raw_anchor_store
from _intake.canonical import canonical_arxiv_id, parse_arxiv_url, safe_id_filename
from _intake.formats import load_json_strict, write_json_atomic

MAX_BYTES = raw_anchor_store.MAX_BYTES
UA = {"User-Agent": "research-intake/2.0"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _modules():
    return machine_anchor, raw_anchor_store, html_sidecar


def arxiv_base(url: str) -> str | None:
    parsed = parse_arxiv_url(url)
    return parsed[0] if parsed else None


def resolve_arxiv_metadata(
    bases: list[str], *, timeout: int = 45
) -> tuple[dict[str, int], dict[str, list[str]]]:
    """One batch API call; returns versions and authors by base. Missing keys are unresolved."""
    if not bases:
        return {}, {}
    url = f"https://export.arxiv.org/api/query?id_list={','.join(sorted(set(bases)))}&max_results={len(set(bases)) + 5}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as resp:
            raw = resp.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("Atom response exceeds the size limit")
            root = ET.fromstring(raw)
    except Exception as exc:  # noqa: BLE001 - every id stays unresolved
        print(f"WARN arXiv batch API failed ({exc}); all arXiv ids unresolved", file=sys.stderr)
        return {}, {}
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out: dict[str, int] = {}
    authors: dict[str, list[str]] = {}
    for entry in root.findall("a:entry", ns):
        parsed = parse_arxiv_url(entry.findtext("a:id", "", ns) or "")
        if parsed and parsed[1] and parsed[0] in bases:
            out[parsed[0]] = int(parsed[1][1:])
            authors[parsed[0]] = [
                name for author in entry.findall("a:author", ns)
                if (name := " ".join(author.findtext("a:name", "", ns).split()))
                and name.lower() != "unknown"
            ]
    return out, authors


def resolve_arxiv_versions(bases: list[str], *, timeout: int = 45) -> dict[str, int]:
    """Backwards-compatible version-only view of the batch metadata response."""
    return resolve_arxiv_metadata(bases, timeout=timeout)[0]


def _get_response(url: str, timeout: int) -> tuple[bytes, str, str]:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("fetch URL must be HTTPS without credentials")
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as response:
        raw = response.read(MAX_BYTES + 1)
        if not raw or len(raw) > MAX_BYTES:
            raise ValueError("HTTP response is empty or exceeds the size limit")
        effective = response.geturl()
        if urlsplit(effective).scheme != "https":
            raise ValueError("effective URL must be HTTPS")
        return raw, effective, response.headers.get_content_type().lower()


def _get(url: str, timeout: int) -> bytes:
    return _get_response(url, timeout)[0]


def _pdf_text(raw: bytes) -> str | None:
    pages = html_sidecar.extract_pdf_pages(raw)
    return pages["text"] if pages else None


class Fetcher:
    def __init__(self, out_dir: Path, raw_root: Path | None, timeout: int, versions: dict[str, int],
                 authors: dict[str, list[str]] | None = None):
        self.out = out_dir
        self.raw_root = raw_root
        self.timeout = timeout
        self.versions = versions
        self.authors = authors or {}
        self.ma, self.store, self.sidecar = _modules()
        for d in ("meta", "text", "raw", "extras"):
            (out_dir / d).mkdir(parents=True, exist_ok=True)

    # -- primitives ---------------------------------------------------------------
    def anchored(self, url: str):
        """(text, artifact) via machine_anchor; artifact None means not retained."""
        result = self.ma.fetch_document(url, root=self.raw_root, timeout=self.timeout)
        return result.get("text"), result.get("source_artifact")

    def raw_path(self, artifact: dict) -> str:
        return str(self.raw_root / artifact["relative_path"])

    def sidecar_from_artifact(self, artifact: dict, eid: str, **kw) -> Path:
        sidecar = self.sidecar.build_sidecar_from_artifact(eid, artifact, root=self.raw_root)
        authors = kw.pop("extra_authors", None)
        self.sidecar._extra_authors(sidecar, authors)
        source_url = kw.pop("source_url", None)
        if source_url:
            sidecar["source_url"] = source_url
        for key, value in kw.items():
            if value is not None:
                sidecar[key] = value
        return self.sidecar.write_sidecar(self.out / "meta", eid, sidecar)

    def retain_pdf(self, raw: bytes, eid: str, url: str) -> tuple[str, None]:
        """PDF originals remain explicitly unanchored local discovery artifacts."""
        local = self.out / "raw" / f"{eid}.pdf"
        local.write_bytes(raw)
        return str(local), None

    def fetch_pdf(self, row: dict, url: str, **kw) -> dict:
        eid = row["id"]
        raw, effective, _ = _get_response(url, self.timeout)
        if not raw.startswith(b"%PDF-"):
            raise ValueError(f"{url} did not return a PDF")
        expected = parse_arxiv_url(url)
        if expected and (not expected[1] or parse_arxiv_url(effective) != expected):
            raise ValueError("effective PDF URL does not preserve the requested arXiv revision")
        raw_path, artifact = self.retain_pdf(raw, eid, effective)
        text = _pdf_text(raw)
        sidecar = self.sidecar.build_sidecar_from_bytes(eid, url, effective, raw,
                    "application/pdf", source_category=kw.pop("source_category", "paper"), **kw)
        meta = self.sidecar.write_sidecar(self.out / "meta", eid, sidecar)
        return {"text": text, "meta_path": str(meta), "raw_path": raw_path, "source_artifact": artifact,
                "effective_url": effective, "anchored": False, "custody": "retained_pdf_unanchored",
                "extraction_status": "ok" if text is not None else "pdf_backend_unavailable"}

    def fetch_arxiv(self, row: dict, base: str) -> dict:
        supplied = parse_arxiv_url(row.get("url", row.get("source", "")))
        ver = int(supplied[1][1:]) if supplied and supplied[1] else self.versions.get(base)
        res = {"arxiv_base": base, "arxiv_version": ver, "version_resolution": "resolved" if ver else "unresolved"}
        if ver is None:
            return {**res, "fetch_status": "version_unresolved"}
        vid = f"{base}v{ver}"
        url = row.get("url", row.get("source")) if supplied and supplied[1] else f"https://arxiv.org/abs/{vid}"
        kw = dict(extra_authors=self.authors.get(base), source_category="paper", version_resolution="resolved", arxiv_base=base, arxiv_version=ver)
        text, artifact = self.anchored(url)
        if artifact and text:
            meta = self.sidecar_from_artifact(artifact, row["id"], source_url=url, **kw)
            m = load_json_strict(meta)
            if not m.get("is_abstract_or_error_wrapper"):
                return {**res, "text": text, "meta_path": str(meta), "raw_path": self.raw_path(artifact),
                        "source_artifact": artifact, "effective_url": artifact["effective_url"], "anchored": True,
                        "fetch_status": "ok"}
            html_meta = meta.rename(self.out / "extras" / f"{row['id']}__html_wrapper.json")
            (self.out / "extras" / f"{row['id']}__html_wrapper.txt").write_text(text, encoding="utf-8")
            res["wrapper_meta_path"] = str(html_meta)
        got = self.fetch_pdf(row, f"https://arxiv.org/pdf/{vid}", **kw)
        return {**res, **got, "fetch_status": "pdf_fallback"}

    def fetch_github(self, row: dict, url: str) -> dict:
        p = urlsplit(url)
        bits = [b for b in p.path.strip("/").split("/") if b]
        owner, repo = bits[0], bits[1].removesuffix(".git")
        extras: list[dict] = []
        if len(bits) >= 4 and bits[2] == "pull" and bits[3].isdigit():
            text, artifact = self.anchored(f"https://github.com/{owner}/{repo}/pull/{bits[3]}")
            if not artifact:
                return {"fetch_status": "miss"}
            meta = self.sidecar_from_artifact(artifact, row["id"], source_url=url, source_category="pr")
            diff = self.out / "extras" / f"{row['id']}__pr.diff"
            diff_raw = None
            try:
                diff_raw = _get(f"https://github.com/{owner}/{repo}/pull/{bits[3]}.diff", self.timeout)
            except Exception:  # noqa: BLE001 - try gh CLI
                try:
                    r = subprocess.run(["gh", "pr", "diff", bits[3], "-R", f"{owner}/{repo}"], capture_output=True,
                                       timeout=self.timeout * 4, check=False)
                    if r.returncode == 0 and len(r.stdout) <= MAX_BYTES:
                        diff_raw = r.stdout
                    else:
                        extras.append({"kind": "pr_diff", "status": "unavailable"})
                except (OSError, subprocess.TimeoutExpired) as exc:
                    extras.append({"kind": "pr_diff", "status": "unavailable", "detail": type(exc).__name__})
            if diff_raw is not None:
                diff.write_bytes(diff_raw)
                extras.append({"kind": "pr_diff", "path": str(diff),
                               "sha256": hashlib.sha256(diff_raw).hexdigest()})
            return {"text": text, "meta_path": str(meta), "raw_path": self.raw_path(artifact),
                    "source_artifact": artifact, "effective_url": artifact["effective_url"], "anchored": True,
                    "extras": extras, "fetch_status": "ok"}
        ref, sub = "HEAD", ""
        if len(bits) >= 4 and bits[2] in ("tree", "blob"):
            ref, sub = bits[3], "/".join(bits[4:])
        raw_base = f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}"
        primary = None
        if len(bits) >= 4 and bits[2] == "blob":
            primary = (f"{raw_base}/{sub}",) + self.anchored(f"{raw_base}/{sub}")
        readme_sub = sub.rpartition("/")[0] if len(bits) >= 4 and bits[2] == "blob" else sub
        readme_dir = f"{raw_base}/{readme_sub}".rstrip("/")
        for name in ("README.md", "readme.md", "README.rst", "README"):
            t, a = self.anchored(f"{readme_dir}/{name}")
            if a:
                if primary is None or not primary[2]:
                    primary = (f"{readme_dir}/{name}", t, a)
                else:
                    extras.append(self._extra(row["id"], "readme", t, a))
                break
        page_t, page_a = self.anchored(url)
        if page_a:
            if primary is None or not primary[2]:
                primary = (url, page_t, page_a)
            else:
                pm = self.sidecar_from_artifact(page_a, f"{row['id']}__page", source_url=url, source_category="repo")
                extras.append({"kind": "page", "meta_path": str(pm), "raw_path": self.raw_path(page_a)})
        if not primary or not primary[2]:
            return {"fetch_status": "miss"}
        src, text, artifact = primary
        meta = self.sidecar_from_artifact(artifact, row["id"], source_url=src, source_category="repo")
        lt, la = None, None
        for name in ("LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING"):
            lt, la = self.anchored(f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{name}")
            if la:
                extras.append(self._extra(row["id"], "license", lt, la))
                m = load_json_strict(meta)
                m["article"].setdefault("license_signals", []).append({
                    "channel": "license_file", "text": (lt or "").strip().splitlines()[0][:200] if lt else "",
                    "url": la["effective_url"], "producer": "fetch_sources"})
                write_json_atomic(meta, m)
                break
        return {"text": text, "meta_path": str(meta), "raw_path": self.raw_path(artifact), "source_artifact": artifact,
                "effective_url": artifact["effective_url"], "anchored": True, "extras": extras, "fetch_status": "ok"}

    def fetch_hf_collection_api(self, eid: str, url: str) -> dict:
        path = self.out / "extras" / f"{eid}__collection_api.json"
        result = {"collection_api_path": str(path), "collection_item_count": 0}
        try:
            raw = _get("https://huggingface.co/api" + urlsplit(url).path.rstrip("/"), self.timeout)
            payload = load_json_strict(raw, is_path=False)
            count = len(payload.get("items", []))
            path.write_bytes(raw)
            result.update(collection_api_status="ok", collection_item_count=count)
        except Exception as exc:  # noqa: BLE001 - supplementary API must not fail the fetch
            result["collection_api_status"] = f"error:{exc}"
            print(f"WARN HF collection API failed ({exc})", file=sys.stderr)
        return result

    def fetch_hf(self, row: dict, url: str) -> dict:
        if re.fullmatch(r"/collections/[^/]+/[^/]+/?", urlsplit(url).path):
            collection = self.fetch_hf_collection_api(row["id"], url)
            try:
                text, artifact = self.anchored(url)
                got = {"fetch_status": "miss"}
                if artifact:
                    meta = self.sidecar_from_artifact(artifact, row["id"], source_url=url)
                    got = {"text": text, "meta_path": str(meta),
                           "raw_path": self.raw_path(artifact), "source_artifact": artifact,
                           "effective_url": artifact["effective_url"], "anchored": True,
                           "fetch_status": "ok"}
            except Exception as exc:  # noqa: BLE001 - preserve collection API outcome
                got = {"fetch_status": "error", "error": str(exc)}
            got.update(collection)
            return got
        p = urlsplit(url)
        bits = [b for b in p.path.strip("/").split("/") if b]
        kind = bits[0] if bits and bits[0] in ("datasets", "spaces") else "model"
        repo_bits = bits[1:3] if kind != "model" else bits[:2]
        prefix = f"https://huggingface.co/{kind + '/' if kind != 'model' else ''}{'/'.join(repo_bits)}"
        if "/blob/" in url:
            first = url.replace("/blob/", "/raw/")
        else:
            first = f"{prefix}/raw/main/README.md"
        text, artifact = self.anchored(first)
        src = first
        if not artifact:
            text, artifact = self.anchored(url)
            src = url
        if not artifact:
            return {"fetch_status": "miss"}
        meta = self.sidecar_from_artifact(artifact, row["id"], source_url=src,
                                          source_category="model_card" if kind == "model" else "repo")
        extras = []
        if kind == "model":
            ct, ca = self.anchored(f"{prefix}/raw/main/config.json")
            if ct:
                extras.append(self._extra(row["id"], "config", ct, ca))
        return {"text": text, "meta_path": str(meta), "raw_path": self.raw_path(artifact), "source_artifact": artifact,
                "effective_url": artifact["effective_url"], "anchored": True, "extras": extras, "fetch_status": "ok"}

    def _extra(self, eid: str, kind: str, text: str | None, artifact: dict | None) -> dict:
        path = self.out / "extras" / f"{eid}__{kind}.txt"
        path.write_text(text or "", encoding="utf-8")
        return {"kind": kind, "path": str(path), "source_artifact": artifact,
                "raw_path": self.raw_path(artifact) if artifact else None}

    # -- dispatch ----------------------------------------------------------------
    def process(self, row: dict) -> dict:
        eid, url = row["id"], row.get("url", row.get("source", ""))
        if not safe_id_filename(eid):
            raise ValueError("unsafe source ID")
        out = dict(row)
        for key in ("meta_path", "text_path", "raw_path", "source_artifact", "raw_sha256", "error"):
            out.pop(key, None)
        out["anchored"] = False
        try:
            if url.startswith("inline:"):
                tp = self.out / "text" / f"{eid}.txt"
                tp.write_text(str(row.get("inline_text") or ""), encoding="utf-8")
                got = {"text_only": True, "fetch_status": "inline", "anchored": False,
                       "version_resolution": "not_applicable"}
                out.update(got, text_path=str(tp))
                return out
            base = arxiv_base(url)
            host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
            if base:
                got = self.fetch_arxiv(row, base)
            elif urlsplit(url).path.lower().endswith(".pdf"):
                got = {**self.fetch_pdf(row, url, source_category=row.get("source_category") or "paper"),
                       "fetch_status": "pdf", "version_resolution": "not_applicable"}
            elif host == "github.com":
                got = self.fetch_github(row, url)
            elif host == "huggingface.co":
                got = self.fetch_hf(row, url)
            else:
                text, artifact = self.anchored(url)
                if artifact:
                    meta = self.sidecar_from_artifact(artifact, eid, source_url=url,
                                                      source_category=row.get("source_category") or "blog")
                    got = {"text": text, "meta_path": str(meta), "raw_path": self.raw_path(artifact),
                           "source_artifact": artifact, "effective_url": artifact["effective_url"], "anchored": True,
                           "fetch_status": "ok"}
                else:
                    got = {"fetch_status": "miss"}
        except Exception as exc:  # noqa: BLE001 - recorded per entry; exit code reflects it
            got = {"fetch_status": "error", "error": f"{type(exc).__name__}: {exc}"}
        text = got.pop("text", None)
        if text:
            tp = self.out / "text" / f"{eid}.txt"
            tp.write_text(text, encoding="utf-8")
            got["text_path"] = str(tp)
        if got.get("meta_path"):
            m = load_json_strict(got["meta_path"])
            if m.get("entry_id") != eid:
                raise ValueError("sidecar entry ID disagrees with source")
            if not m.get("parse_complete"):
                got["fetch_status"] = m.get("status", "extraction_unavailable")
                got["extraction_status"] = got["fetch_status"]
            got["raw_sha256"] = m.get("raw_sha256")
            got.setdefault("version_resolution", m.get("version_resolution"))
            got.setdefault("arxiv_version", m.get("arxiv_version"))
        got.setdefault("version_resolution", "not_applicable")
        got.setdefault("arxiv_version", None)
        got["fetched_at"] = _now()
        out.update(got)
        return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--manifest", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--raw-root", type=Path, default=None)
    ap.add_argument("--timeout", type=int, default=45)
    ap.add_argument("--update-manifest", action="store_true")
    ap.add_argument("--jobs", type=int, default=8, help="worker count, clamped to 1..16")
    ap.add_argument("--extra-arxiv", default="", help="comma-separated additional identifiers to resolve")
    args = ap.parse_args(argv)
    try:
        data = load_json_strict(args.manifest)
        rows = data.get("entries") if isinstance(data, dict) else data
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("manifest must be a list or an entries envelope")
        ids = set()
        for row in rows:
            eid = row.get("id")
            if not safe_id_filename(eid):
                raise ValueError("manifest IDs must be safe nonempty ASCII filenames")
            if eid in ids:
                raise ValueError(f"duplicate source ID: {eid}")
            ids.add(eid)
            url = row.get("url", row.get("source"))
            if not isinstance(url, str) or not url.strip():
                raise ValueError(f"{eid}: source URL must be a nonempty string")
            if url.startswith("inline:"):
                if not isinstance(row.get("inline_text", ""), str):
                    raise ValueError(f"{eid}: inline_text must be a string")
            else:
                parsed = urlsplit(url)
                if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                        or parsed.password is not None or any(c.isspace() or ord(c) < 32 for c in url)):
                    raise ValueError(f"{eid}: URL must be HTTPS without credentials")
        extras = []
        for raw in args.extra_arxiv.split(","):
            if raw.strip():
                parsed = canonical_arxiv_id(raw)
                if parsed is None:
                    raise ValueError("invalid additional arXiv identifier")
                extras.append(parsed[0])
        if args.timeout < 1:
            raise ValueError("timeout must be positive")
        configured = args.raw_root or os.environ.get(raw_anchor_store.ROOT_ENV)
        args.raw_root = Path(configured) if configured else args.out_dir.absolute() / "private-raw-anchors"
        if not args.raw_root.is_absolute():
            raise ValueError("raw root must be absolute")
    except (OSError, ValueError, TypeError) as exc:
        print(f"ERROR manifest: {exc}", file=sys.stderr)
        return 2
    args.out_dir.mkdir(parents=True, exist_ok=True)
    bases = [base for row in rows if (base := arxiv_base(row.get("url", row.get("source", ""))))]
    bases += extras
    versions, authors = resolve_arxiv_metadata(bases, timeout=args.timeout)
    fetcher = Fetcher(args.out_dir, args.raw_root, args.timeout, versions, authors)
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(16, max(1, args.jobs))) as executor:
        resolved = list(executor.map(fetcher.process, rows))
    output = {"fetched_at": _now(), "raw_root": str(args.raw_root), "arxiv_versions": versions,
              "extra_arxiv_versions": {base: versions.get(base) for base in extras}, "entries": resolved}
    write_json_atomic(args.out_dir / "manifest_resolved.json", output)
    if args.update_manifest:
        backup = args.manifest.parent / "manifest_input.json"
        if backup.absolute() == args.manifest.absolute():
            backup = args.manifest.with_name(args.manifest.name + ".bak")
        try:
            with backup.open("xb") as stream:
                stream.write(args.manifest.read_bytes())
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError:
            pass
        merged = dict(data) if isinstance(data, dict) else {}
        merged.update({key: output[key] for key in ("entries", "fetched_at", "raw_root", "arxiv_versions")})
        write_json_atomic(args.manifest, merged)
    failed = [row["id"] for row in resolved if not row.get("text_only") and (
        not row.get("meta_path") or row.get("extraction_status") in {"pdf_backend_unavailable", "extraction_unavailable"})]
    for row in resolved:
        print(f"{row.get('fetch_status', '?'):24s} {row['id']}")
    if failed:
        print(f"FAILED: {len(failed)} required extraction(s) unavailable: {', '.join(failed)}", file=sys.stderr)
        return 1
    print(f"OK: {len(resolved)} entries; manifest_resolved.json written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
