"""Read-only search for secrets left in a project folder (`code_audit`). Standard library only.

It opens only files that are really inside the chosen folder, says what it did not read and never returns a
secret in clear. Package names are not checked: without a network there is no list of the packages that exist,
and names that merely resemble a popular one are almost always legitimate (chardet and cchardet, mysql and mysql2).
"""

from __future__ import annotations

import bisect
import ctypes
import functools
import os
import pathlib
import re
import stat
from collections.abc import Iterator
from typing import Any

from workspaces.local_llm_core.path_policy import SchemaValidationError, validate_target_path

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
MAX_FINDINGS = 500
MAX_DEPTH = 60
MAX_EXAMPLES = 5

TOOL_FOLDERS = frozenset(
    {
        ".eggs",
        ".git",
        ".hg",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".svn",
        ".tox",
        "__pycache__",
        "node_modules",
    }
)

# Almost every project has these. They are always listed, but do not prevent a pass.
_EXPECTED_REASONS = frozenset({"tool_folder", "binary"})

_REASONS = {
    "link": "links, not followed",
    "tool_folder": "folders managed by tools",
    "binary": "binary files",
    "too_large": f"files over {MAX_FILE_BYTES // 1024 // 1024} MB",
    "online_only": "files stored only in the cloud",
    "special": "special files",
    "unreadable": "items that could not be opened",
    "too_deep": "folders nested too deeply",
    "limit": f"files left out after {MAX_TOTAL_BYTES // 1024 // 1024} MB",
}

# ---------------------------------------------------------------------------
# Reading inside the folder
# ---------------------------------------------------------------------------

# Path relative to the folder, open descriptor, or the reason why there is none.
_Entry = tuple[str, int | None, str | None]


def _open_tree(root: pathlib.Path) -> Iterator[_Entry]:
    if os.name == "nt":
        plain = os.path.realpath(root)
        yield from _walk_windows("\\\\?\\" + plain, plain, "", 0)
    else:
        yield from _walk_posix(os.open(root, _DIR_FLAGS), "", 0)


_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
# O_NONBLOCK: a file replaced by a named pipe must not hang the scan.
_FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def _walk_posix(dir_fd: int, prefix: str, depth: int) -> Iterator[_Entry]:
    """Open everything relative to an open folder: replacing a path with a link cannot redirect the read."""
    try:
        with os.scandir(dir_fd) as entries:
            names = sorted(entry.name for entry in entries)
        if prefix and "pyvenv.cfg" in names:
            yield prefix, None, "tool_folder"
            return
        for name in names:
            rel = prefix + name
            try:
                mode = os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode
                if stat.S_ISLNK(mode):
                    yield rel, None, "link"
                elif stat.S_ISDIR(mode):
                    if name.lower() in TOOL_FOLDERS:
                        yield rel + "/", None, "tool_folder"
                    elif depth >= MAX_DEPTH:
                        yield rel + "/", None, "too_deep"
                    else:
                        yield from _walk_posix(os.open(name, _DIR_FLAGS, dir_fd=dir_fd), rel + "/", depth + 1)
                elif stat.S_ISREG(mode):
                    yield rel, os.open(name, _FILE_FLAGS, dir_fd=dir_fd), None
                else:
                    yield rel, None, "special"
            except OSError:
                yield rel, None, "unreadable"
    finally:
        os.close(dir_fd)


_NAME_SURROGATE_TAG = 0x20000000  # Set for symbolic links and junctions, not for deduplicated or cloud files.
_RECALL_ATTRIBUTES = 0x1000 | 0x40000 | 0x400000  # Offline, recall on open, recall on data access.


def _walk_windows(folder: str, root: str, prefix: str, depth: int) -> Iterator[_Entry]:
    """Check each folder before listing it and each file after opening it, by the real path of its handle."""
    try:
        if not _is_inside(os.path.realpath(folder, strict=True), root):
            yield prefix, None, "link"
            return
        with os.scandir(folder) as entries:
            names = sorted(entry.name for entry in entries)
    except OSError:
        yield prefix, None, "unreadable"
        return
    if prefix and "pyvenv.cfg" in names:
        yield prefix, None, "tool_folder"
        return
    for name in names:
        rel, path = prefix + name, f"{folder}\\{name}"
        try:
            info = os.lstat(path)
            attributes, tag = getattr(info, "st_file_attributes", 0), getattr(info, "st_reparse_tag", 0)
            if stat.S_ISLNK(info.st_mode) or tag & _NAME_SURROGATE_TAG:
                yield rel, None, "link"
            elif stat.S_ISDIR(info.st_mode):
                if name.lower() in TOOL_FOLDERS:
                    yield rel + "/", None, "tool_folder"
                elif depth >= MAX_DEPTH:
                    yield rel + "/", None, "too_deep"
                else:
                    yield from _walk_windows(path, root, rel + "/", depth + 1)
            elif attributes & _RECALL_ATTRIBUTES:
                yield rel, None, "online_only"
            else:
                fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
                if _is_inside(_final_path(fd), root):
                    yield rel, fd, None
                else:
                    os.close(fd)
                    # No name: after a swap it could belong to a folder that was not chosen.
                    yield "", None, "link"
        except OSError:
            yield rel, None, "unreadable"


def _is_inside(path: str, root: str) -> bool:
    candidate = os.path.normcase(path.removeprefix("\\\\?\\"))
    base = os.path.normcase(root).rstrip("\\")
    return candidate.startswith(base + "\\") or candidate == base


@functools.cache
def _final_path_query() -> Any:
    from ctypes import wintypes

    query = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
    query.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    query.restype = wintypes.DWORD
    return query


def _final_path(fd: int) -> str:
    """Return the real path of an open Windows file, or an empty string when it has none."""
    import msvcrt

    buffer = ctypes.create_unicode_buffer(32768)
    length = _final_path_query()(msvcrt.get_osfhandle(fd), buffer, len(buffer), 0)
    return buffer.value if 0 < length < len(buffer) else ""


def _read_text(fd: int) -> tuple[str, str | None]:
    """Read and close a descriptor. Return its text, or the reason why there is none."""
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return "", "special"
        data = handle.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        return "", "too_large"
    if data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return data.decode("utf-32", errors="replace"), None
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace"), None
    if b"\x00" in data or data.startswith(b"%PDF-"):
        return "", "binary"
    return data.decode("utf-8-sig", errors="replace"), None


# ---------------------------------------------------------------------------
# Recognising secrets
# ---------------------------------------------------------------------------

# Formats that identify themselves.
_TOKEN_FORMATS = {
    "AWS_ACCESS_KEY": r"(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    "API_SECRET_SK": r"sk-[A-Za-z0-9_-]{20,}",
    "STRIPE_KEY": r"(?:[sr]k_(?:live|test)_[A-Za-z0-9]{16,}|whsec_[A-Za-z0-9+/=]{24,})",
    "GITHUB_TOKEN": r"(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{22,})",
    "GITLAB_TOKEN": r"gl(?:pat|ptt|dt|rt)-[A-Za-z0-9_-]{20,}",
    "SLACK_TOKEN": r"(?:xox[abeoprs]|xapp)-[A-Za-z0-9-]{16,}",
    "SLACK_WEBHOOK": r"hooks\.slack\.com/services/T\w+/B\w+/\w{16,}",
    "GOOGLE_API_KEY": r"AIza[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])",
    "GOOGLE_CLIENT_SECRET": r"GOCSPX-[A-Za-z0-9_-]{28}",
    "AZURE_STORAGE_KEY": r"AccountKey=[A-Za-z0-9+/]{86}==",
    "HUGGINGFACE_TOKEN": r"hf_[A-Za-z0-9]{30,}",
    "NPM_TOKEN": r"npm_[A-Za-z0-9]{36}\b",
    "PYPI_TOKEN": r"pypi-AgE[A-Za-z0-9_-]{50,}",
    "SENDGRID_KEY": r"SG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}",
    "TELEGRAM_BOT_TOKEN": r"\d{8,10}:AA[A-Za-z0-9_-]{33}(?![A-Za-z0-9_-])",
    "OTHER_PROVIDER_TOKEN": r"(?:gsk_[A-Za-z0-9]{40,}|xai-[A-Za-z0-9]{60,}|dop_v1_[a-f0-9]{64})",
    # The lookbehind keeps a long run of `-eyJ-eyJ` from being read again at every step.
    "JWT_TOKEN": r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
}
_TOKEN_RE = re.compile(r"\b(?:" + "|".join(f"(?P<{rule}>{form})" for rule, form in _TOKEN_FORMATS.items()) + ")")
_PRIVATE_KEY_RE = re.compile(r"-----BEGIN (?:[A-Z0-9]{1,12} ){0,3}PRIVATE KEY(?: BLOCK)?-----|\bPuTTY-User-Key-File-\d")
_URL_PASSWORD_RE = re.compile(
    r"\b[A-Za-z][A-Za-z0-9+.-]{1,20}://[^\s:/@'\"`<>]{0,100}:([^\s/@'\"`<>]{1,200})@[A-Za-z0-9\[]"
)
_CONNECTION_PASSWORD_RE = re.compile(r"(?i)[;\"']\s{0,8}(?:password|pwd)\s{0,8}=\s{0,8}([^;\"'\s]{4,200})\s{0,8}[;\"']")
_CONNECTION_FIELD_RE = re.compile(r"(?i)\b(?:server|data source|host|user id|uid)\s{0,8}=")

_ASSIGNMENT_RE = re.compile(
    r"""(?ix)
    (?P<name>passw(?:or)?d|passphrase|pwd|(?<![a-z])pass(?![a-z])|secret|token
        |(?:api|access|private|encryption|account|auth)[_-]?key)
    (?P<suffix>[\w-]{0,40})
    \\?["'`]?\]?\s{0,8}
    (?::\s{0,4}[\w\[\].,\ |]{1,40}=|=>|:=|[:=>])\s{0,8}
    (?:[bfru]{0,2}\\?["'`](?P<quoted>[^"'`\\\s]{4,300})\\?["'`]|(?P<bare>[^\s"'`,;<>]{4,300}))
    """
)
_SUFFIX_RE = re.compile(
    r"(?i)(?:[_-]?(?:key|access|value|token|secret|prod|production|dev|development|staging|stage|test|live"
    r"|default|admin|root|user|main|old|new|current|\d+))*"
)
_PASSWORD_NAMES = ("pass", "pwd")

# In these languages an unquoted value is an expression, not a secret.
_CODE_SUFFIXES = frozenset(
    {
        ".c", ".cc", ".cjs", ".cpp", ".cs", ".css", ".dart", ".go", ".h", ".hpp", ".htm", ".html", ".ipynb",
        ".java", ".js", ".json", ".jsx", ".kt", ".less", ".lua", ".mjs", ".php", ".pl", ".ps1", ".psm1",
        ".py", ".pyi", ".rb", ".rs", ".scala", ".scss", ".svelte", ".swift", ".ts", ".tsx", ".vue",
    }
)  # fmt: skip
# In these files every value is literal, so even a password without digits counts.
_SETTINGS_SUFFIXES = frozenset({".cfg", ".conf", ".env", ".ini", ".properties"})
_TEMPLATE_SUFFIXES = frozenset({".dist", ".example", ".sample", ".template"})

_PLACEHOLDER_MARKERS = (
    "0000000",
    "change_me",
    "change-me",
    "changeme",
    "dummy",
    "example",
    "insert_",
    "insert-",
    "placeholder",
    "redacted",
    "replace_",
    "replace-",
    "xxxx",
    "your-",
    "your_",
    "yourpassword",
)
_PLACEHOLDER_WORDS = frozenset(
    {
        "admin", "crypt", "false", "guest", "login", "none", "null", "optional", "passwd", "password",
        "password123", "plain", "prompt", "required", "root", "secret", "sha256", "sha512", "string",
        "test", "token", "true", "undefined", "user", "username",
    }
)  # fmt: skip


def _is_placeholder(value: str) -> bool:
    low = value.lower()
    return (
        low[0] in "$<{[(%*!&"
        or low.rstrip(":;,.") in _PLACEHOLDER_WORDS
        or len(set(low)) <= 3
        or any(marker in low for marker in ("${", "{{", "://", *_PLACEHOLDER_MARKERS))
    )


def _looks_random(value: str) -> bool:
    """Tell a generated key from words joined by hyphens, such as a CSS class or `your-key-goes-here`."""
    if any(
        len(part) >= 12 and re.search(r"[A-Za-z]", part) and re.search(r"\d", part)
        for part in re.split(r"[^A-Za-z0-9]", value)
    ):
        return True
    if len(value) < 32 or re.search(r"[\[\](){}]", value):  # Brackets: a regular expression, not a key.
        return False
    return all(len(re.findall(kind, value)) >= 3 for kind in ("[a-z]", "[A-Z]", r"\d"))


def _find_assignments(text: str, file_name: str) -> Iterator[int]:
    """Yield the position of values assigned to names such as `password`, `client_secret` or `API_KEY`."""
    path = pathlib.PurePath(file_name.lower())
    is_settings = path.name in {".env", ".npmrc", ".pypirc"} or path.suffix in _SETTINGS_SUFFIXES
    is_settings = is_settings or (path.name.startswith(".env.") and path.suffix not in _TEMPLATE_SUFFIXES)
    for match in _ASSIGNMENT_RE.finditer(text):
        value = match["quoted"] or match["bare"]
        if match["bare"] and (path.suffix in _CODE_SUFFIXES or re.search(r"[(){}\[\]]", value)):
            continue
        if not _SUFFIX_RE.fullmatch(match["suffix"]) or _is_placeholder(value) or value[0] in "/.~#":
            continue
        has_both = bool(re.search(r"[A-Za-z]", value) and re.search(r"\d", value))
        if match["name"].lower().startswith(_PASSWORD_NAMES):
            found = is_settings or (has_both and len(value) >= 6)
        else:
            found = _looks_random(value) or (is_settings and has_both and len(value) >= 8)
        if found:
            yield match.start()


def _find_secrets(text: str, file_name: str) -> list[tuple[int, str]]:
    """Return `(line, rule)` for each secret, at most one per rule and line."""
    hits: set[tuple[int, str]] = set()
    breaks = [match.start() for match in re.finditer("\n", text)]

    def add(position: int, rule: str) -> None:
        hits.add((bisect.bisect_left(breaks, position) + 1, rule))

    for match in _TOKEN_RE.finditer(text):
        rule, value = str(match.lastgroup), match[0]
        if not _is_placeholder(value) and (rule != "API_SECRET_SK" or _looks_random(value)):
            add(match.start(), rule)
    for match in _PRIVATE_KEY_RE.finditer(text):
        add(match.start(), "PRIVATE_KEY_HEADER")
    for match in _URL_PASSWORD_RE.finditer(text):
        if not _is_placeholder(match[1]):
            add(match.start(), "CREDENTIAL_DSN")
    for match in _CONNECTION_PASSWORD_RE.finditer(text):
        before = text[max(0, match.start() - 300) : match.start()].rpartition("\n")[2]
        after = text[match.end() : match.end() + 300].partition("\n")[0]
        if _CONNECTION_FIELD_RE.search(f"{before};{after}") and not _is_placeholder(match[1]):
            add(match.start(1), "CREDENTIAL_DSN")

    known_lines = {line for line, _ in hits}
    for position in _find_assignments(text, file_name):
        if bisect.bisect_left(breaks, position) + 1 not in known_lines:
            add(position, "HARDCODED_SECRET_ASSIGN")
    return sorted(hits)


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


def scan_secrets(target_path: str | pathlib.Path) -> dict[str, Any]:
    """Read every text file inside the folder and list the secrets found, and everything that was not read."""
    target_dir = validate_target_path(str(target_path) if isinstance(target_path, pathlib.Path) else target_path)
    findings: list[dict[str, Any]] = []
    skipped: dict[str, dict[str, Any]] = {}
    files_scanned = total = total_chars = 0

    for raw_rel, fd, reason in _open_tree(target_dir):
        # File names may hold bytes that are not valid text; the answer must still be valid JSON.
        rel = raw_rel.encode("utf-8", errors="replace").decode("utf-8")
        text = ""
        if fd is not None:
            if total_chars >= MAX_TOTAL_BYTES:
                os.close(fd)
                reason = "limit"
            else:
                try:
                    text, reason = _read_text(fd)
                except OSError:
                    reason = "unreadable"
        if reason:
            entry = skipped.setdefault(reason, {"count": 0, "examples": []})
            entry["count"] += 1
            if rel and len(entry["examples"]) < MAX_EXAMPLES:
                entry["examples"].append(rel)
            continue
        files_scanned += 1
        total_chars += len(text)
        for line, rule in _find_secrets(text, rel):
            total += 1
            if len(findings) < MAX_FINDINGS:
                findings.append(
                    {
                        "engine": "regex",
                        "rule": rule,
                        "severity": "high" if rule in ("JWT_TOKEN", "HARDCODED_SECRET_ASSIGN") else "critical",
                        "file": rel,
                        "line": line,
                        "preview": "***",
                    }
                )

    return {
        "passed": total == 0 and files_scanned > 0 and not skipped.keys() - _EXPECTED_REASONS,
        "files_scanned": files_scanned,
        "not_read": skipped,
        "not_read_count": sum(entry["count"] for entry in skipped.values()),
        "findings": findings,
        "findings_total": total,
    }


def _describe_not_read(skipped: dict[str, dict[str, Any]]) -> str:
    parts = []
    for reason, entry in sorted(skipped.items()):
        names = ", ".join(entry["examples"])
        more = ", ..." if entry["count"] > len(entry["examples"]) else ""
        parts.append(f"{_REASONS[reason]}: {entry['count']}" + (f" ({names}{more})" if names else ""))
    return "; ".join(parts)


def run_code_audit(target_path: str | pathlib.Path, *, check_secrets: bool = True) -> dict[str, Any]:
    """Audit a local folder. `passed` means that no known secret was found and every file that should be read was read."""
    target_dir = validate_target_path(str(target_path) if isinstance(target_path, pathlib.Path) else target_path)
    if check_secrets:
        secrets = scan_secrets(target_dir)
        read = f"{secrets['findings_total']} secret(s) in {secrets['files_scanned']} file(s) read."
        if secrets["not_read"]:
            read += f" Not read: {_describe_not_read(secrets['not_read'])}."
    else:
        secrets = {"passed": False, "files_scanned": 0, "not_read": {}, "not_read_count": 0, "findings": []}
        secrets |= {"findings_total": 0}
        read = "nothing was checked, as requested."

    status = "blocked" if secrets["findings"] else "pass" if secrets["passed"] else "incomplete"
    return {
        "ok": True,
        "passed": status == "pass",
        "blocked": status == "blocked",
        "status": status,
        "target_path": str(target_dir),
        "secrets": secrets,
        # Kept for the callers that read it: names are not checked, so there is no outcome to report.
        "slopsquatting": {
            "checked": False,
            "passed": None,
            "checked_imports": 0,
            "checked_declared": 0,
            "findings": [],
        },
        "blockers": [f"[SECRET:{f['rule']}] {f['file']}:{f['line']} ({f['preview']})" for f in secrets["findings"]],
        "summary": f"code_audit {status.upper()}: {read} Package names are not checked.",
    }


def handle_audit_request(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Answer an API request with `(status_code, response)`."""
    check_secrets = body.get("check_secrets", True)
    if not isinstance(check_secrets, bool):
        return 400, {"ok": False, "error": "'check_secrets' must be true or false."}
    try:
        return 200, run_code_audit(body.get("target_path", ""), check_secrets=check_secrets)
    except SchemaValidationError as exc:
        return exc.http_status, {"ok": False, "error": exc.message}
    except OSError:
        return 403, {"ok": False, "error": "The folder cannot be read."}
