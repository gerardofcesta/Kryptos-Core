"""
Keys for connected programs: one per program, limited to a few permissions, valid until revoked.

The database holds only the SHA-256 of each key. A slow password hash would add nothing: the keys are 256
random bits, not words chosen by a person. It is read again at every use, so a key revoked from another
process stops working at once.
"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
import sqlite3
import time
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .access_policy import MCP_TOOLS, OWN_PERMISSION, PERMISSIONS
from .paths import resolve_app_paths

KEY_PREFIX = "kryptos_"
MAX_KEYS = 100
MAX_EXPIRY_DAYS = 3650

_LOG = logging.getLogger(__name__)
# The name is also sent inside the gateway as a header and used in the usage totals.
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,47}")
_RESERVED_NAMES = frozenset({"default", "mcp-client"})
_GRANTABLE = frozenset({*PERMISSIONS, *(f"tools:{tool}" for tool in MCP_TOOLS if tool not in OWN_PERMISSION)})
_COLUMNS = "id, name, permissions, created_at, expires_at, last_used, always_filter"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS access_keys (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    digest BLOB NOT NULL UNIQUE,
    permissions TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER,
    last_used TEXT,
    always_filter INTEGER NOT NULL DEFAULT 0
)
"""


class AccessKeyError(ValueError):
    """The key cannot be created as asked, or the database cannot be used."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class AccessKey:
    id: str
    name: str
    permissions: frozenset[str]
    created_at: int
    expires_at: int | None
    last_used: str | None
    always_filter: bool = False
    """Mask personal data in everything this program sends and reads, whatever it asks."""

    @property
    def expired(self) -> bool:
        return self.expires_at is not None and time.time() >= self.expires_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "permissions": sorted(self.permissions),
            "created_at": _iso(self.created_at),
            "expires_at": _iso(self.expires_at),
            "expired": self.expired,
            "last_used": self.last_used,
            "always_filter": self.always_filter,
        }


def _iso(timestamp: int | None) -> str | None:
    return None if timestamp is None else datetime.fromtimestamp(timestamp, UTC).isoformat()


def _from_row(row: tuple[Any, ...]) -> AccessKey:
    key_id, name, permissions, created_at, expires_at, last_used, always_filter = row
    return AccessKey(
        key_id, name, frozenset(permissions.split()), created_at, expires_at, last_used, bool(always_filter)
    )


def _digest(secret: str) -> bytes:
    return hashlib.sha256(secret.encode("utf-8", "surrogatepass")).digest()


def database_path() -> Path:
    return resolve_app_paths("KryptosCore", env_prefix="KRYPTOS", ephemeral_cache=True).data_dir / "access_keys.db"


@contextmanager
def _database(*, create: bool = False) -> Iterator[sqlite3.Connection | None]:
    """Open the database for one transaction; `None` when no key was ever created."""
    path = database_path()
    if not path.exists():
        if not create:
            yield None
            return
        from .security import restrict_token_file_acl  # `security` imports this module

        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600)
        restrict_token_file_acl(path)
    connection = sqlite3.connect(path, timeout=2.0)
    try:
        with connection:
            if create:
                connection.execute(_SCHEMA)
            columns = {row[1] for row in connection.execute("PRAGMA table_info(access_keys)")}
            if columns and "always_filter" not in columns:  # written by an earlier version
                try:
                    connection.execute("ALTER TABLE access_keys ADD COLUMN always_filter INTEGER NOT NULL DEFAULT 0")
                except sqlite3.OperationalError as exc:
                    if "duplicate column" not in str(exc):  # otherwise another request has just added it
                        raise
            yield connection
    finally:
        connection.close()


def _unusable(exc: sqlite3.Error) -> AccessKeyError:
    return AccessKeyError(
        "keys_unavailable",
        f"The keys of the connected programs cannot be read ({exc}). None of them works until {database_path().name} "
        "is repaired or deleted.",
    )


def create_key(
    name: str, permissions: Collection[str], expires_in_days: int | None = None, *, always_filter: bool = False
) -> tuple[AccessKey, str]:
    """Create a key and return it with its secret, which cannot be read again later."""
    name = name.strip()
    if not _NAME_RE.fullmatch(name) or name.lower() in _RESERVED_NAMES:
        raise AccessKeyError(
            "invalid_name", "The name must have 1 to 48 characters: letters without accents, digits, space . _ -"
        )
    granted = frozenset(permissions)
    if not granted or not granted <= _GRANTABLE:
        raise AccessKeyError("invalid_permissions", f"Choose at least one of: {', '.join(sorted(_GRANTABLE))}.")
    if expires_in_days is not None and not 1 <= expires_in_days <= MAX_EXPIRY_DAYS:
        raise AccessKeyError("invalid_expiry", f"The duration must be between 1 and {MAX_EXPIRY_DAYS} days.")

    now = int(time.time())
    secret = KEY_PREFIX + secrets.token_urlsafe(32)
    key = AccessKey(
        id=secrets.token_hex(6),
        name=name,
        permissions=granted,
        created_at=now,
        expires_at=None if expires_in_days is None else now + expires_in_days * 86_400,
        last_used=None,
        always_filter=always_filter,
    )
    try:
        with _database(create=True) as db:
            assert db is not None
            if db.execute("SELECT count(*) FROM access_keys").fetchone()[0] >= MAX_KEYS:
                raise AccessKeyError("too_many_keys", f"There are already {MAX_KEYS} keys: revoke one first.")
            db.execute(
                "INSERT INTO access_keys (id, name, digest, permissions, created_at, expires_at, always_filter) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (key.id, name, _digest(secret), " ".join(sorted(granted)), now, key.expires_at, always_filter),
            )
    except sqlite3.IntegrityError as exc:
        raise AccessKeyError("name_taken", f"A key named {name!r} already exists: revoke it or choose another name.") from exc
    except sqlite3.Error as exc:
        raise _unusable(exc) from exc
    return key, secret


def list_keys() -> list[AccessKey]:
    try:
        with _database() as db:
            rows = db.execute(f"SELECT {_COLUMNS} FROM access_keys ORDER BY name").fetchall() if db else []
    except sqlite3.Error as exc:
        raise _unusable(exc) from exc
    return [_from_row(row) for row in rows]


def revoke_key(id_or_name: str) -> bool:
    """Delete a key; return whether it existed."""
    try:
        with _database() as db:
            if db is None:
                return False
            found = db.execute("DELETE FROM access_keys WHERE id = ? OR name = ?", (id_or_name, id_or_name))
            return found.rowcount > 0
    except sqlite3.Error as exc:
        raise _unusable(exc) from exc


def authenticate(secret: str) -> AccessKey | None:
    """Return the valid key with this secret and note the day of use; any problem means no access."""
    if not secret.startswith(KEY_PREFIX):
        return None
    digest = _digest(secret)
    match: AccessKey | None = None
    try:
        with _database() as db:
            if db is None:
                return None
            # Every stored key is compared, so the time does not tell which one was close.
            for stored, *row in db.execute(f"SELECT digest, {_COLUMNS} FROM access_keys").fetchall():
                if secrets.compare_digest(stored, digest):
                    match = _from_row(tuple(row))
            if match is None or match.expired:
                return None
            today = datetime.now(UTC).date().isoformat()
            if match.last_used != today:
                db.execute("UPDATE access_keys SET last_used = ? WHERE id = ?", (today, match.id))
    except sqlite3.Error as exc:
        _LOG.warning("%s", _unusable(exc))
        return None
    return match


def is_active(key_id: str) -> bool:
    """Tell whether a key already accepted is still valid."""
    try:
        with _database() as db:
            row = db.execute(f"SELECT {_COLUMNS} FROM access_keys WHERE id = ?", (key_id,)).fetchone() if db else None
    except sqlite3.Error:
        return False
    return row is not None and not _from_row(row).expired
