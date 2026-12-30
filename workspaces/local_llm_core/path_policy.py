"""Rules for the folders that read-only tools may be pointed at. Standard library only."""

from __future__ import annotations

import os
import pathlib
import re
import tempfile
from typing import Any

_SENSITIVE_DIR_NAMES = frozenset({".ssh", ".gnupg", ".aws", ".kube", ".azure", ".docker"})


class SchemaValidationError(ValueError):
    """Raised when a folder given to a read-only tool is not acceptable."""

    def __init__(
        self,
        message: str,
        field_name: str | None = None,
        http_status: int = 400,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.field_name = field_name
        self.http_status = http_status


def allowed_roots() -> list[pathlib.Path]:
    """Folders the user limits the tools to; an empty list means no limit. The second name is the one used up to 3.2."""
    raw = next((v for n in ("KRYPTOS_ALLOWED_ROOTS", "ORCHESTRATOR_ALLOWED_ROOTS") if (v := os.environ.get(n, "").strip())), "")
    return [pathlib.Path(item.strip()).expanduser().resolve() for item in raw.split(os.pathsep) if item.strip()]


def _norm_path_cmp(p: pathlib.Path) -> str:
    s = str(p.resolve())
    return os.path.normcase(os.path.normpath(s))


def _is_same_or_child(candidate: pathlib.Path, parent: pathlib.Path) -> bool:
    try:
        cand_norm = pathlib.Path(_norm_path_cmp(candidate))
        par_norm = pathlib.Path(_norm_path_cmp(parent))
        return cand_norm == par_norm or cand_norm.is_relative_to(par_norm)
    except (OSError, RuntimeError, ValueError):
        return False


def validate_target_path(raw_target: Any) -> pathlib.Path:
    """
    Validate and sanitize `target_path` against traversal, UNC paths,
    filesystem/drive roots, sensitive system/user directories, and folders outside `KRYPTOS_ALLOWED_ROOTS`.
    """
    if not isinstance(raw_target, str) or not raw_target.strip():
        raise SchemaValidationError(
            "Missing required field 'target_path'.",
            field_name="target_path",
        )
    raw_str = raw_target.strip()

    if raw_str.startswith(("\\\\", "//")):
        raise SchemaValidationError(
            "UNC or network paths are not allowed in 'target_path'.",
            field_name="target_path",
            http_status=403,
        )

    raw_parts = [part for part in re.split(r"[\\/]+", raw_str) if part]
    if ".." in raw_parts:
        raise SchemaValidationError(
            "Path traversal ('..') is not allowed in 'target_path'.",
            field_name="target_path",
            http_status=403,
        )

    try:
        target_dir = pathlib.Path(raw_str).expanduser().resolve()
    except Exception as exc:
        raise SchemaValidationError(
            f"Invalid 'target_path': {exc}",
            field_name="target_path",
        ) from exc

    resolved_str = str(target_dir)
    if resolved_str.startswith(("\\\\", "//")):
        raise SchemaValidationError(
            "UNC or network paths are not allowed in 'target_path'.",
            field_name="target_path",
            http_status=403,
        )

    if target_dir == target_dir.parent:
        raise SchemaValidationError(
            f"Filesystem or drive root is not allowed as 'target_path': {target_dir}",
            field_name="target_path",
            http_status=403,
        )

    lowered_parts = {part.lower() for part in target_dir.parts}
    if lowered_parts & _SENSITIVE_DIR_NAMES:
        raise SchemaValidationError(
            "Sensitive credential/configuration directory is denied in 'target_path'.",
            field_name="target_path",
            http_status=403,
        )

    # Fixed system & user profile denylist
    denied_trees: list[pathlib.Path] = []
    if os.name == "nt":
        sys_drive = os.environ.get("SystemDrive", "C:") + "\\"
        for env_key, fallback in (
            ("WINDIR", os.path.join(sys_drive, "Windows")),
            ("SystemRoot", os.path.join(sys_drive, "Windows")),
            ("ProgramFiles", os.path.join(sys_drive, "Program Files")),
            ("ProgramFiles(x86)", os.path.join(sys_drive, "Program Files (x86)")),
            ("ProgramData", os.path.join(sys_drive, "ProgramData")),
            ("APPDATA", ""),
        ):
            val = os.environ.get(env_key) or fallback
            if val:
                denied_trees.append(pathlib.Path(val))
        denied_exact = [pathlib.Path(os.path.join(sys_drive, "Users"))]
    else:
        denied_trees.extend(
            pathlib.Path(p)
            for p in ("/etc", "/usr", "/bin", "/sbin", "/var", "/proc", "/sys", "/root", "/dev")
        )
        denied_exact = [pathlib.Path("/home"), pathlib.Path("/Users")]

    user_profile = os.environ.get("USERPROFILE") or str(pathlib.Path.home())
    if user_profile:
        denied_exact.append(pathlib.Path(user_profile))

    for exact_p in denied_exact:
        if _norm_path_cmp(target_dir) == _norm_path_cmp(exact_p):
            raise SchemaValidationError(
                f"Top-level profile/users directory is denied as 'target_path': {target_dir}",
                field_name="target_path",
                http_status=403,
            )

    temp_root = pathlib.Path(tempfile.gettempdir()).resolve()
    is_ephemeral_temp_subdir = (
        _norm_path_cmp(target_dir) != _norm_path_cmp(temp_root)
        and _is_same_or_child(target_dir, temp_root)
    )

    for denied_p in denied_trees:
        if _is_same_or_child(target_dir, denied_p):
            if is_ephemeral_temp_subdir and _is_same_or_child(temp_root, denied_p):
                continue
            raise SchemaValidationError(
                f"System or application-data directory is denied in 'target_path': {target_dir}",
                field_name="target_path",
                http_status=403,
            )

    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        local_app_path = pathlib.Path(local_appdata)
        if _is_same_or_child(target_dir, local_app_path):
            temp_root = pathlib.Path(tempfile.gettempdir()).resolve()
            # Permit isolated temp subdirectories (e.g. unit tests) when not explicitly blocked by allowlist,
            # but deny %LOCALAPPDATA% itself, %LOCALAPPDATA%\Temp root, and any non-Temp app/browser folder.
            is_temp_subdir = (
                _norm_path_cmp(target_dir) != _norm_path_cmp(temp_root)
                and _is_same_or_child(target_dir, temp_root)
            )
            if not is_temp_subdir:
                raise SchemaValidationError(
                    f"%LOCALAPPDATA% directory is denied in 'target_path': {target_dir}",
                    field_name="target_path",
                    http_status=403,
                )

    roots = allowed_roots()
    if roots and not any(_is_same_or_child(target_dir, root) for root in roots):
        raise SchemaValidationError(
            f"'target_path' is outside KRYPTOS_ALLOWED_ROOTS: {target_dir}",
            field_name="target_path",
            http_status=403,
        )

    if not target_dir.exists() or not target_dir.is_dir():
        raise SchemaValidationError(
            f"'target_path' does not exist or is not a directory: {raw_target}",
            field_name="target_path",
        )

    return target_dir
