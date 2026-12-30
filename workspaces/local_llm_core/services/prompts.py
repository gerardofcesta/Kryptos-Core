"""Prompt preset management (`prompts/*.md`) with frontmatter parsing."""

from __future__ import annotations

import json
import math
import os
import pathlib
import re
import secrets
from typing import Any

from ..config import (
    PROMPT_ID_RE,
    PROMPTS_DIR,
    PROTECTED_DELETE_IDS,
)

_PRESET_FIELDS = ("name", "version", "target_models", "recommended_temperature", "language", "description")
_RESERVED_WINDOWS_NAME_RE = re.compile(r"(?:con|prn|aux|nul|com\d|lpt\d)", re.IGNORECASE)
_FRONTMATTER_KEY_RE = re.compile(r"[A-Za-z0-9_-]+")


def _strip_quotes(text: str) -> str:
    s = text.strip()
    if len(s) >= 2 and ((s[0] == s[-1] == '"') or (s[0] == s[-1] == "'")):
        return s[1:-1]
    return s


def _parse_yaml_scalar(value: str) -> Any:
    v = value.strip()
    if not v:
        return ""
    if (v.startswith("[") and v.endswith("]")) or (v.startswith("{") and v.endswith("}")):
        try:
            parsed = json.loads(v)
            json.dumps(parsed, allow_nan=False)
            return parsed
        except ValueError:
            pass
    if v.lower() == "true":
        return True
    if v.lower() == "false":
        return False
    if len(v) >= 2 and v[0] == v[-1] == '"':
        try:
            return str(json.loads(v))
        except ValueError:
            return v[1:-1]
    if len(v) >= 2 and v[0] == v[-1] == "'":
        return v[1:-1]
    for number_type in (int, float):
        try:
            number = number_type(v)
        except ValueError:
            continue
        # "1.10" is a version, not 1.1, and JSON has no way to write an infinite number.
        if str(number) == v and math.isfinite(number):
            return number
    return v


def _dump_yaml_scalar(value: Any) -> str:
    """Write a value on one line so that `_parse_yaml_scalar` reads the same value back."""
    if not isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if value == value.strip() and "\n" not in value and _parse_yaml_scalar(value) == value:
        return value
    return json.dumps(value, ensure_ascii=False)


def _one_line(value: Any, default: str) -> str:
    return " ".join(str(value or "").split()) or default


def _temperature(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.7
    return max(0.0, min(2.0, round(number, 2))) if math.isfinite(number) else 0.7


def parse_frontmatter(raw: str) -> tuple[dict[str, Any], str]:
    """Extract YAML frontmatter and Markdown body from prompt text."""
    normalized = raw.replace("\r\n", "\n").strip()
    if not normalized.startswith("---"):
        return {}, normalized

    lines = normalized.split("\n")
    if lines[0].strip() != "---":
        return {}, normalized

    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, normalized

    meta: dict[str, Any] = {}
    current_list_key: str | None = None
    for line in lines[1:end_idx]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_list_key is not None:
            existing = meta.get(current_list_key)
            if not isinstance(existing, list):
                existing = []
                meta[current_list_key] = existing
            existing.append(_strip_quotes(stripped[2:]))
            continue
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        key = key.strip()
        val_stripped = val.strip()
        if not key:
            continue
        if val_stripped == "":
            meta[key] = []
            current_list_key = key
        else:
            meta[key] = _parse_yaml_scalar(val_stripped)
            current_list_key = None

    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


def build_prompt_markdown(prompt_id: str, meta: dict[str, Any], content: str) -> str:
    """Serialize coherent YAML frontmatter and Markdown body."""
    name = _one_line(meta.get("name"), prompt_id)
    version = _one_line(meta.get("version"), "1.0")
    language = _one_line(meta.get("language"), "it")

    raw_targets = meta.get("target_models")
    if isinstance(raw_targets, list):
        targets = [str(x).strip() for x in raw_targets if str(x).strip()]
    elif isinstance(raw_targets, str) and raw_targets.strip():
        targets = [x.strip() for x in raw_targets.split(",") if x.strip()]
    else:
        targets = ["local-general", "local-heavy"]

    lines = [
        "---",
        f"name: {_dump_yaml_scalar(name)}",
        f"version: {version}",
        f"target_models: {json.dumps(targets, ensure_ascii=False)}",
        f"recommended_temperature: {_temperature(meta.get('recommended_temperature'))}",
        f"language: {_dump_yaml_scalar(language)}",
    ]
    desc = str(meta.get("description") or "").strip()
    if desc:
        lines.append(f"description: {json.dumps(desc, ensure_ascii=False)}")
    lines += [
        f"{key}: {_dump_yaml_scalar(value)}"
        for key, value in meta.items()
        if key not in _PRESET_FIELDS and _FRONTMATTER_KEY_RE.fullmatch(key)
    ]
    lines.append("---")
    lines.append("")
    lines.append(content.strip())
    lines.append("")
    return "\n".join(lines)


def _describe_preset(prompt_id: str, raw: str) -> dict[str, Any]:
    meta, body = parse_frontmatter(raw)
    targets = meta.get("target_models")
    return {
        "id": prompt_id,
        "name": str(meta.get("name") or prompt_id),
        "description": str(meta.get("description") or ""),
        "version": str(meta.get("version") or "1.0"),
        "language": str(meta.get("language") or "it"),
        "recommended_temperature": _temperature(meta.get("recommended_temperature")),
        "target_models": targets if isinstance(targets, list) else [],
        "meta": meta,
        "content": body,
        "raw": raw,
        "protected": prompt_id.lower() in PROTECTED_DELETE_IDS,
    }


def load_prompt_presets(prompts_dir: pathlib.Path = PROMPTS_DIR) -> list[dict[str, Any]]:
    """Load all Markdown prompt presets from `prompts/`."""
    presets: list[dict[str, Any]] = []
    if not prompts_dir.exists():
        return presets
    for md in sorted(prompts_dir.glob("*.md")):
        if md.name.lower() == "readme.md" or not md.is_file():
            continue
        presets.append(_describe_preset(md.stem, md.read_text(encoding="utf-8", errors="replace")))
    return presets


def save_prompt_preset(
    payload: dict[str, Any], prompts_dir: pathlib.Path = PROMPTS_DIR
) -> tuple[int, dict[str, Any]]:
    """Validate and save a prompt preset to `prompts/<id>.md`; fields that are not sent keep their saved value."""
    prompt_id = str(payload.get("id") or "").strip()
    if _RESERVED_WINDOWS_NAME_RE.fullmatch(prompt_id):
        return 400, {"ok": False, "code": "reserved_name", "error": f"Windows reserves the name '{prompt_id}'."}
    if not PROMPT_ID_RE.match(prompt_id):
        return 400, {
            "ok": False,
            "code": "invalid_id",
            "error": "Invalid id: use 2 to 64 letters, digits, '_' or '-'.",
        }
    if prompt_id.lower() in PROTECTED_DELETE_IDS:
        return 403, {
            "ok": False,
            "code": "protected",
            "error": f"'{prompt_id}' is part of Kryptos Core: save a copy with another name.",
        }

    prompts_dir.mkdir(parents=True, exist_ok=True)
    target = (prompts_dir / f"{prompt_id}.md").resolve()
    if target.parent != prompts_dir.resolve():
        return 400, {"ok": False, "code": "invalid_id", "error": "Path not allowed."}

    raw_text = payload.get("raw")
    if isinstance(raw_text, str) and raw_text.strip():
        final_md = raw_text.replace("\r\n", "\n").strip() + "\n"
    else:
        content = str(payload.get("content") or "").replace("\r\n", "\n").strip()
        if not content:
            return 400, {"ok": False, "code": "empty", "error": "The instruction has no text."}
        meta_in = payload.get("meta")
        saved = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
        sent = {**(meta_in if isinstance(meta_in, dict) else {}), **payload}
        meta = {
            **parse_frontmatter(saved)[0],
            **{key: sent[key] for key in _PRESET_FIELDS if sent.get(key) is not None},
        }
        final_md = build_prompt_markdown(prompt_id, meta, content)

    tmp = target.with_name(f".{prompt_id}.{secrets.token_hex(4)}.tmp")
    try:
        tmp.write_bytes(final_md.encode("utf-8"))
        os.replace(tmp, target)
    except UnicodeEncodeError:
        return 400, {"ok": False, "code": "invalid_text", "error": "The text has invalid characters: nothing was saved."}
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        return 500, {"ok": False, "code": "write_failed", "error": f"The file cannot be written: {exc}"}

    return 200, {"ok": True, "prompt": _describe_preset(prompt_id, final_md)}


def delete_prompt_preset(
    prompt_id: str, prompts_dir: pathlib.Path = PROMPTS_DIR
) -> tuple[int, dict[str, Any]]:
    """Validate and delete a non-protected prompt preset."""
    clean_id = prompt_id.strip()
    if not PROMPT_ID_RE.match(clean_id):
        return 400, {"ok": False, "code": "invalid_id", "error": "Invalid id."}
    if clean_id.lower() in PROTECTED_DELETE_IDS:
        return 403, {
            "ok": False,
            "code": "protected",
            "error": f"'{clean_id}' is part of Kryptos Core and cannot be deleted.",
        }
    if not prompts_dir.is_dir():
        return 404, {"ok": False, "code": "not_found", "error": "The folder of the instructions does not exist."}
    target = (prompts_dir / f"{clean_id}.md").resolve()
    if target.parent != prompts_dir.resolve():
        return 400, {"ok": False, "code": "invalid_id", "error": "Path not allowed."}
    if not target.is_file():
        return 404, {"ok": False, "code": "not_found", "error": "This instruction no longer exists."}

    try:
        target.unlink()
        return 200, {"ok": True, "deleted": clean_id}
    except OSError as exc:
        return 500, {"ok": False, "code": "write_failed", "error": f"The file cannot be deleted: {exc}"}
