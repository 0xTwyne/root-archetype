"""Strict JSON and a deliberately small, fail-closed legacy flat YAML grammar.

New machine documents use JSON, including documents with a .yaml suffix.
Nested legacy YAML is admitted only by the taxonomy reader.
"""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any


class FormatError(ValueError):
    """The document is malformed or outside the supported grammar."""


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise FormatError(f"duplicate mapping key: {key}")
        result[key] = value
    return result


def _constant(value):
    raise FormatError(f"non-finite JSON constant: {value}")


def _finite_float(value):
    parsed = float(value)
    if not math.isfinite(parsed):
        raise FormatError("non-finite JSON number")
    return parsed


def load_json_strict(path_or_text, *, is_path=True) -> Any:
    try:
        text = Path(path_or_text).read_text(encoding="utf-8") if is_path else path_or_text
        return json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant, parse_float=_finite_float)
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        if isinstance(exc, FormatError):
            raise
        raise FormatError(f"invalid JSON: {exc}") from exc


def dump_json_deterministic(data) -> str:
    try:
        return json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    except (ValueError, TypeError, RecursionError) as exc:
        raise FormatError(f"cannot serialize JSON: {exc}") from exc


def write_json_atomic(path, data) -> bool:
    target = Path(path)
    payload = dump_json_deterministic(data).encode("utf-8")
    try:
        if target.read_bytes() == payload:
            return False
    except FileNotFoundError:
        pass
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=f".{target.name}.", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        directory = os.open(target.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return True


def _uncomment(text):
    quote = None
    escaped = False
    for pos, char in enumerate(text):
        if escaped:
            escaped = False
        elif char == "\\" and quote == '"':
            escaped = True
        elif char in "\"'":
            if quote is None:
                quote = char
            elif char == quote:
                quote = None
        elif char == "#" and quote is None and (pos == 0 or text[pos - 1].isspace()):
            return text[:pos].rstrip()
    if quote is not None:
        raise FormatError("unterminated quoted scalar")
    return text.rstrip()


def _split_inline(text):
    parts, start, quote, escape = [], 0, None, False
    for i, char in enumerate(text):
        if escape:
            escape = False
        elif char == "\\" and quote == '"':
            escape = True
        elif char in "\"'":
            quote = None if quote == char else char if quote is None else quote
        elif quote is None:
            if char in "[]{}":
                raise FormatError("nested flow collections are unsupported; use JSON")
            if char == ",":
                parts.append(text[start:i].strip())
                start = i + 1
    if quote:
        raise FormatError("unterminated inline quote")
    parts.append(text[start:].strip())
    if any(not p for p in parts):
        raise FormatError("empty inline list item")
    return parts


def _scalar(text):
    text = text.strip()
    if not text:
        return None
    if text.startswith('"'):
        result = load_json_strict(text, is_path=False)
        if not isinstance(result, str):
            raise FormatError("expected a quoted string")
        return result
    if text.startswith("'"):
        if len(text) < 2 or not text.endswith("'"):
            raise FormatError("unterminated single-quoted string")
        inner = text[1:-1]
        if "'" in inner.replace("''", ""):
            raise FormatError("invalid single-quoted string")
        return inner.replace("''", "'")
    if text.startswith("["):
        if not text.endswith("]"):
            raise FormatError("unterminated inline list")
        return [] if not text[1:-1].strip() else [_scalar(p) for p in _split_inline(text[1:-1])]
    if text in {"true", "false"}:
        return text == "true"
    if text in {"null", "~"}:
        return None
    if re.fullmatch(r"-?(?:0|[1-9][0-9]*)", text):
        return int(text)
    if (text[0] in "{}]&*!|>@`%" or text in {"---", "..."} or ": " in text
            or "[" in text or "]" in text or "{" in text or "}" in text):
        raise FormatError(f"unsupported or malformed scalar: {text!r}; use JSON")
    return text


def _mapping_pair(text):
    match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_.-]*):(?:\s+(.*)|())", text)
    if not match:
        raise FormatError(f"expected a simple mapping key: {text!r}")
    return match[1], match[2] or ""


def _flat_yaml(text, *, nested=False):
    lines = []
    for number, line in enumerate(text.splitlines(), 1):
        if "\t" in line[:len(line) - len(line.lstrip())]:
            raise FormatError(f"line {number}: tabs in indentation")
        clean = _uncomment(line)
        if not clean.strip():
            continue
        indent = len(clean) - len(clean.lstrip(" "))
        if indent % 2:
            raise FormatError(f"line {number}: indentation must use pairs of spaces")
        lines.append((indent, clean.strip(), number))
    if not lines:
        raise FormatError("empty structured document")
    if lines[0][0] != 0:
        raise FormatError("top-level indentation is not allowed")

    def block(pos, indent, depth, stop_on_mapping=False):
        if depth > 32:
            raise FormatError("mapping depth limit exceeded")
        is_list = lines[pos][1] == "-" or lines[pos][1].startswith("- ")
        result = [] if is_list else {}
        while pos < len(lines) and lines[pos][0] == indent:
            _, value, number = lines[pos]
            item_list = value == "-" or value.startswith("- ")
            if item_list != is_list:
                if stop_on_mapping and is_list:
                    return result, pos
                raise FormatError(f"line {number}: mixed list and mapping")
            if is_list:
                item = value[1:].strip()
                if not item:
                    raise FormatError(f"line {number}: empty list item; use JSON")
                if re.match(r"^[A-Za-z_][A-Za-z0-9_.-]*:", item):
                    key, scalar = _mapping_pair(item)
                    if not scalar:
                        raise FormatError(f"line {number}: nested list mapping; use JSON")
                    row = {key: _scalar(scalar)}
                    pos += 1
                    while pos < len(lines) and lines[pos][0] > indent:
                        if lines[pos][0] != indent + 2 or lines[pos][1].startswith("- "):
                            raise FormatError(f"line {lines[pos][2]}: unexpected nested indentation; use JSON")
                        key, scalar = _mapping_pair(lines[pos][1])
                        if key in row:
                            raise FormatError(f"duplicate mapping key: {key}")
                        if not scalar:
                            raise FormatError(f"line {lines[pos][2]}: nested mapping; use JSON")
                        row[key] = _scalar(scalar)
                        pos += 1
                    result.append(row)
                else:
                    result.append(_scalar(item))
                    pos += 1
            else:
                key, scalar = _mapping_pair(value)
                if key in result:
                    raise FormatError(f"duplicate mapping key: {key}")
                pos += 1
                if (not scalar and depth == 0 and pos < len(lines) and lines[pos][0] == indent
                        and lines[pos][1].startswith("- ")):
                    result[key], pos = block(pos, indent, depth + 1, stop_on_mapping=True)
                elif not scalar and pos < len(lines) and lines[pos][0] > indent:
                    if lines[pos][0] != indent + 2 or (depth > 0 and not nested):
                        raise FormatError(f"line {lines[pos][2]}: unexpected nested indentation; use JSON")
                    result[key], pos = block(pos, indent + 2, depth + 1)
                else:
                    result[key] = _scalar(scalar)
            if pos < len(lines) and lines[pos][0] > indent:
                raise FormatError(f"line {lines[pos][2]}: unexpected nested indentation; use JSON")
        return result, pos

    result, end = block(0, 0, 0)
    if end != len(lines):
        raise FormatError(f"line {lines[end][2]}: unconsumed input")
    return result


def load_structured_file(path) -> Any:
    text = Path(path).read_text(encoding="utf-8")
    return load_json_strict(text, is_path=False) if text.lstrip().startswith(("{", "[")) else _flat_yaml(text)


def load_index_entries(path) -> tuple[list[dict], dict]:
    text = Path(path).read_text(encoding="utf-8")
    is_json = text.lstrip().startswith(("{", "["))
    data = load_json_strict(text, is_path=False) if is_json else _flat_yaml(text)
    version = data.get("schema_version") if isinstance(data, dict) else None
    if version is not None and (type(version) is not int or version != 1):
        raise FormatError("unsupported index schema_version")
    entries = data.get("entries") if isinstance(data, dict) else data
    if not isinstance(entries, list) or not all(isinstance(row, dict) for row in entries):
        raise FormatError("index must be a list of objects or an entries envelope")
    quoted = {i: True for i, row in enumerate(entries) if any(k in row for k in ("date", "ingested_date"))} if is_json else {}
    if not is_json:
        index = -1
        for line in text.splitlines():
            clean = _uncomment(line).strip()
            if clean.startswith("- "):
                index += 1
                clean = clean[2:]
            match = re.match(r"(?:date|ingested_date):\s*(.*)", clean)
            if match and index >= 0:
                quoted[index] = match[1].startswith(("'", '"'))
    return entries, {"format": "json" if is_json else "flat_yaml", "raw_date_quoted": quoted,
                     "schema_version": version}


def load_taxonomy_categories(path) -> set[str]:
    text = Path(path).read_text(encoding="utf-8")
    data = load_json_strict(text, is_path=False) if text.lstrip().startswith(("{", "[")) else _flat_yaml(text, nested=True)
    categories = data.get("categories", data) if isinstance(data, dict) else data
    if isinstance(categories, dict):
        names = list(categories)
    elif isinstance(categories, list):
        if not all(isinstance(row, dict) and isinstance(row.get("name"), str) for row in categories):
            raise FormatError("taxonomy categories must be mappings with names")
        names = [row["name"] for row in categories]
    else:
        raise FormatError("taxonomy categories must be a mapping or list of named objects")
    if any(not isinstance(name, str) or not name.strip() for name in names) or len(set(names)) != len(names):
        raise FormatError("taxonomy category names must be nonempty and unique")
    return set(names)


def load_capabilities(path) -> dict:
    data = load_structured_file(path)
    if not isinstance(data, dict) or not isinstance(data.get("capabilities"), list):
        raise FormatError("capability inventory must contain a capabilities list")
    version = data.get("schema_version")
    if type(version) is not int or version != 1:
        raise FormatError("unsupported capability schema_version")
    if not isinstance(data.get("checked_at"), str) or not data["checked_at"].strip():
        raise FormatError("capability inventory requires checked_at")
    if not all(isinstance(item, dict) for item in data["capabilities"]):
        raise FormatError("capabilities must contain objects")
    return data
