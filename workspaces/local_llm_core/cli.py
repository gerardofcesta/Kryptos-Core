"""Headless-safe cross-platform CLI (`kryptos-core`) for SSH servers, power users, and diagnostics."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import pathlib
import platform
import re
import socket
import sys
import urllib.parse
import zipfile
from typing import Any

from . import __version__
from .prompt_firewall import redact_text

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_START_HINT = "Start it first in another terminal: kryptos-core serve"
_NOT_OUR_GATEWAY = "is not the Kryptos Core gateway started by you, so nothing was sent."
_CHAT_TIMEOUT_SEC = 300.0  # the first request also loads the model into memory


def _ensure_utf8_stdout() -> None:
    reconf = getattr(sys.stdout, "reconfigure", None)
    if callable(reconf):
        try:
            reconf(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _is_loopback_host(host: str) -> bool:
    clean = (host or "").strip().strip("[]").lower()
    return clean in _LOOPBACK_HOSTS


def _validate_loopback_base_url(base_url: str) -> str:
    parsed = urllib.parse.urlsplit((base_url or "").strip())
    host = (parsed.hostname or "").strip().lower()
    if parsed.scheme.lower() != "http" or not _is_loopback_host(host):
        raise ValueError(
            f"Refusing non-loopback gateway URL {base_url!r}; only loopback HTTP is allowed."
        )
    # "localhost" can lead to 127.0.0.1 or ::1, where two different programs may be listening.
    if host == "localhost":
        parsed = parsed._replace(netloc=f"127.0.0.1:{parsed.port or 80}")
    return parsed.geturl().rstrip("/")


def _bind_loopback_socket(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen()
    except BaseException:
        sock.close()
        raise
    return sock


def redact_support_text(text: str) -> str:
    """
    Strip PII, API secrets, local username, hostname, and home directories from diagnostic text.
    """
    sanitized, _ = redact_text(text)
    home_str = str(pathlib.Path.home())
    candidates: list[tuple[str, str]] = [
        (home_str, "<HOME>"),
        (home_str.replace("\\", "/"), "<HOME>"),
    ]
    for env_key, placeholder in (
        ("USERPROFILE", "<HOME>"),
        ("LOCALAPPDATA", "<LOCALAPPDATA>"),
        ("APPDATA", "<APPDATA>"),
        ("HOME", "<HOME>"),
    ):
        val = os.environ.get(env_key, "").strip()
        if val and len(val) > 3:
            candidates.append((val, placeholder))
            candidates.append((val.replace("\\", "/"), placeholder))

    try:
        user_name = getpass.getuser().strip()
        if user_name and len(user_name) >= 2:
            candidates.append((user_name, "<USER>"))
    except Exception:
        pass
    try:
        host_name = socket.gethostname().strip()
        if host_name and len(host_name) >= 2:
            candidates.append((host_name, "<HOST>"))
    except Exception:
        pass

    # Replace longest paths before shorter tokens (username)
    candidates.sort(key=lambda item: len(item[0]), reverse=True)
    for raw_tok, repl in candidates:
        sanitized = re.sub(rf"(?<![^\W_]){re.escape(raw_tok)}(?![^\W_])", repl, sanitized, flags=re.IGNORECASE)
    return sanitized


def _redact_report(value: Any) -> Any:
    """Redact the values only: a short account name such as `os` must not rename the fields of the report."""
    if isinstance(value, dict):
        return {key: _redact_report(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_redact_report(item) for item in value]
    return redact_support_text(value) if isinstance(value, str) else value


def _cmd_serve(args: argparse.Namespace) -> int:
    host = (args.host or "127.0.0.1").strip()
    if not _is_loopback_host(host):
        print(
            f"Error: Refusing to bind non-loopback host {host!r}. Only loopback addresses are allowed.",
            file=sys.stderr,
        )
        return 2

    import uvicorn

    from .app import create_app
    from .browser_access import STARTUP_CODE_TTL_SEC, ui_url
    from .paths import resolve_app_paths
    from .runtime_state import find_running_gateway, remove_runtime_file, write_runtime_file

    host = "127.0.0.1" if host.lower() == "localhost" else host
    paths = resolve_app_paths("KryptosCore", env_prefix="KRYPTOS", ephemeral_cache=True)
    if running := find_running_gateway(paths.data_dir):
        print(
            f"Kryptos Core is already running at {running['base_url']}. To open it: kryptos-core open",
            file=sys.stderr,
        )
        return 1
    # Take the port before writing anything: if it is not available, nothing has changed on disk.
    try:
        sock = _bind_loopback_socket(host.strip("[]"), max(0, int(args.port)))
    except (OSError, OverflowError) as exc:
        print(f"Error: port {args.port} cannot be used ({exc}).", file=sys.stderr)
        return 1
    bind_port = int(sock.getsockname()[1])
    runtime_path = write_runtime_file(
        paths.data_dir,
        host=host,
        port=bind_port,
        developer_gateway_pinned=(bind_port == 8787),
    )
    print(f"Serving Kryptos Core gateway on loopback http://{host}:{bind_port} (runtime: {runtime_path.name})")
    print(f"Open the interface (link works once, for 10 minutes): {ui_url(f'http://{host}:{bind_port}', STARTUP_CODE_TTL_SEC)}")
    print("For another link, run in a second terminal: kryptos-core open", flush=True)
    # No access log: addresses can carry the name of a program or of a document.
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(),
            host=host,
            port=bind_port,
            log_level=args.log_level,
            access_log=False,
            timeout_graceful_shutdown=2,  # an assistant can wait for 45 seconds at the shared table
        )
    )
    try:
        server.run(sockets=[sock])
    except KeyboardInterrupt:
        pass
    finally:
        sock.close()
        remove_runtime_file(runtime_path)
    return 0 if server.started else 1


def _resolve_chat_target(explicit_base_url: str | None) -> str:
    from .runtime_state import read_active_runtime

    if explicit_base_url:
        return _validate_loopback_base_url(explicit_base_url)
    active = read_active_runtime()
    if active and active.get("base_url"):
        return _validate_loopback_base_url(str(active["base_url"]))
    raise RuntimeError(f"no running gateway found. {_START_HINT}")


def _error_text(resp: Any) -> str:
    """Return the message of an error answer, or its raw body when it has another shape."""
    try:
        return str(resp.json()["error"]["message"])
    except (ValueError, KeyError, TypeError):
        return resp.text


def _cmd_chat(args: argparse.Namespace) -> int:
    import httpx

    from .runtime_state import read_token_for_url
    from .services.local_answer import without_reasoning

    try:
        base_url = _resolve_chat_target(args.base_url)
    except (RuntimeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, ValueError) else 1

    token = read_token_for_url(base_url)
    if not token:
        print(f"Error: {base_url} {_NOT_OUR_GATEWAY} {_START_HINT}", file=sys.stderr)
        return 1
    parsed = urllib.parse.urlsplit(base_url)
    headers = {
        "Host": parsed.netloc,
        "Content-Type": "application/json",
        "X-Kryptos-Token": token,
    }
    if args.firewall:
        headers["X-Prompt-Firewall"] = "true"

    messages: list[dict[str, str]] = []

    def _send_turn(prompt_text: str) -> int:
        turn = {"role": "user", "content": prompt_text}
        payload = {"model": args.model, "messages": [*messages, turn], "stream": False}
        try:
            with httpx.Client(base_url=base_url, timeout=_CHAT_TIMEOUT_SEC, trust_env=False) as client:
                resp = client.post("/v1/chat/completions", headers=headers, json=payload)
        except Exception as exc:
            print(f"Gateway unreachable at {base_url}: {exc}", file=sys.stderr)
            return 1
        if resp.status_code >= 400:
            print(f"Gateway error ({resp.status_code}): {_error_text(resp)}", file=sys.stderr)
            return 1
        data = resp.json()
        choices = data.get("choices") or []
        content = ""
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            content = without_reasoning(str(msg.get("content") or ""))
        print(content)
        messages.extend((turn, {"role": "assistant", "content": content}))
        return 0

    if args.prompt:
        return _send_turn(" ".join(args.prompt).strip())

    print(f"Connected to {base_url} (model={args.model}). Ctrl+D / 'exit' to quit.")
    while True:
        try:
            line = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line or line.lower() in ("exit", "quit", "/quit"):
            if line.lower() in ("exit", "quit", "/quit"):
                break
            continue
        _send_turn(line)
    return 0


def _cmd_open(args: argparse.Namespace) -> int:
    from . import browser_access
    from .runtime_state import read_token_for_url

    try:
        base_url = _resolve_chat_target(args.base_url)
    except (RuntimeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, ValueError) else 1
    token = read_token_for_url(base_url)
    if not token:
        print(f"Error: {base_url} {_NOT_OUR_GATEWAY} {_START_HINT}", file=sys.stderr)
        return 1
    try:
        url = browser_access.request_ui_url(base_url, token)
    except Exception as exc:
        print(f"Gateway not available at {base_url} ({exc}). {_START_HINT}", file=sys.stderr)
        return 1
    if args.print_only:
        print(url)
        return 0
    import webbrowser

    if not webbrowser.open(url):
        print(f"Open this link in your browser: {url}")
    return 0


def _cmd_models_list(_args: argparse.Namespace) -> int:
    from .services.model_manager import get_annotated_model_catalog

    data = get_annotated_model_catalog()
    models = data.get("models") or []
    print(f"{'ID':<28} {'BACKEND':<9} {'SIZE_GB':>7} {'FIT':<4} {'TOK/S':>6} {'INSTALLED':<9}")
    print("-" * 70)
    for item in models:
        fit = item.get("hardware_fit") or {}
        emoji = str(fit.get("emoji") or "?")
        tok_s = fit.get("est_tok_s") or 0
        size_gb = item.get("disk_required_gb") or item.get("vram_required_gb") or 0
        installed = "yes" if item.get("installed") else "no"
        print(
            f"{str(item.get('id', '')):<28} "
            f"{str(item.get('backend', '')):<9} "
            f"{float(size_gb):>7.2f} "
            f"{emoji:<4} "
            f"{float(tok_s):>6.1f} "
            f"{installed:<9}"
        )
    return 0


def _cmd_models_discover(_args: argparse.Namespace) -> int:
    from .services.model_manager import discover_local_models

    res = discover_local_models()
    items = res.get("models") or []
    print(f"Zero-Copy Local Discovery: {len(items)} model(s) found (0.0 GB copied).")
    for item in items:
        fit = item.get("hardware_fit") or {}
        print(
            f"- [{item.get('source', 'local')}] {item.get('name', 'model')} "
            f"({item.get('size_gb', 0)} GB) {fit.get('emoji', '')} {fit.get('label', '')}"
        )
    return 0


def _cmd_models_pull(args: argparse.Namespace) -> int:
    from .services.model_manager import (
        prepare_model_download,
        stream_resumable_model_download,
    )

    try:
        prep = asyncio.run(prepare_model_download(model_id=args.model_id))
    except Exception as exc:
        print(f"Prepare failed: {exc}", file=sys.stderr)
        return 1

    fit = prep.get("hardware_fit") or {}
    if prep.get("exact_gb"):
        size = f"{prep['exact_gb']} GB"
    else:
        size = f"about {prep['estimated_gb']} GB (estimate)" if prep.get("estimated_gb") else "unknown"
    print(
        f"Model: {prep.get('model_id')} | Backend: {prep.get('backend')} | "
        f"Size: {size} | License: {prep.get('license_spdx')} | "
        f"Fit: {fit.get('emoji', '')} {fit.get('label', '')} (~{fit.get('est_tok_s', 0)} tok/s)"
    )
    if prep.get("expected_sha256"):
        print(f"Expected SHA-256: {prep['expected_sha256']}")

    if prep.get("target_exists") and not args.replace:
        print("This model is already on this computer: add --replace to download it again over the old one.")
        return 1

    if not args.yes:
        ans = input("Authorize download? [y/N]: ").strip().lower()
        if ans not in ("y", "yes"):
            print("Download cancelled by user.")
            return 1

    async def _run_pull() -> int:
        async for raw_evt in stream_resumable_model_download(
            str(prep["download_token"]),
            confirm_authorize=True,
            confirm_overwrite=args.replace,
        ):
            line = raw_evt.decode("utf-8", errors="replace").strip()
            if not line.startswith("data: "):
                continue
            evt = json.loads(line[6:])
            stage = evt.get("stage")
            if stage == "error":
                print(f"Error: {evt.get('error')}", file=sys.stderr)
                return 1
            if stage == "completed":
                print(f"Completed: {evt.get('status')} (verified={evt.get('verified')})")
                return 0
            print(f"[{stage}] {evt.get('pct', 0)}%", flush=True)
        return 0

    return asyncio.run(_run_pull())


def _cmd_keys(args: argparse.Namespace) -> int:
    from . import access_keys

    try:
        if args.keys_action == "create":
            permissions = [item.strip() for item in args.allow.split(",") if item.strip()]
            key, secret = access_keys.create_key(
                args.name, permissions, args.expires_days, always_filter=args.always_filter
            )
            print(secret)
            print(
                f"Key for {key.name!r}, permissions: {', '.join(sorted(key.permissions))}. "
                "Copy it now: it cannot be shown again.",
                file=sys.stderr,
            )
            return 0
        if args.keys_action == "revoke":
            if not access_keys.revoke_key(args.key):
                print(f"Error: no key named {args.key!r}.", file=sys.stderr)
                return 1
            print("Key revoked.")
            return 0
        keys = access_keys.list_keys()
    except access_keys.AccessKeyError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if not keys:
        print("No keys yet. Create one for each program: kryptos-core keys create NAME")
        return 0
    row = "{:<14}{:<26}{:<28}{:<13}{:<12}"
    print(row.format("ID", "NAME", "PERMISSIONS", "EXPIRES", "LAST USED").rstrip())
    for item in (key.to_dict() for key in keys):
        expires = "expired" if item["expired"] else (item["expires_at"] or "never")[:10]
        print(
            row.format(
                item["id"], item["name"], ",".join(item["permissions"]), expires, item["last_used"] or "never"
            ).rstrip()
        )
    return 0


def collect_doctor_report() -> dict[str, Any]:
    """Collect privacy-redacted hardware, tier sizing, runtime, and models directory status."""
    from .engine_runner import detect_hardware_profile
    from .runtime_state import read_active_runtime
    from .services.hardware_wizard import compute_hardware_tier_plan, detect_hardware_specs
    from .services.model_manager import resolve_models_dir

    hw_prof = detect_hardware_profile()
    hw_specs = detect_hardware_specs()
    tier_plan = compute_hardware_tier_plan(
        vram_gb=float(hw_prof.get("vram_total_gb") or hw_specs.get("vram_gb") or 0.0),
        ram_gb=float(hw_prof.get("ram_total_gb") or hw_specs.get("ram_gb") or 8.0),
        cpu_threads=int(hw_specs.get("cpu_threads") or 4),
        unified_memory=bool(hw_prof.get("unified_memory", False)),
        gpu_backend=str(hw_prof.get("gpu_backend") or "cpu"),
        gpu_name=str(hw_prof.get("gpu_name") or hw_specs.get("gpu_name") or ""),
        free_disk_gb=float(hw_specs.get("free_disk_gb") or 100.0),
    )
    models_dir, models_source = resolve_models_dir()
    active_rt = read_active_runtime()
    report = {
        "ok": True,
        "version": __version__,
        "os": platform.system(),
        "os_release": platform.release(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "hardware_profile": hw_prof,
        "tier_plan": tier_plan,
        # Never the path: folder names can reveal a customer or a project.
        "models_dir": "default" if models_source == "repo_default_models" else f"custom ({models_source})",
        "models_dir_exists": models_dir.is_dir(),
        "runtime_active": bool(active_rt),
        "runtime_port": active_rt.get("port") if active_rt else None,
    }
    return _redact_report(report)


def _cmd_doctor(args: argparse.Namespace) -> int:
    report = collect_doctor_report()
    report_json = json.dumps(report, indent=2, ensure_ascii=False)
    summary_lines = [
        f"Kryptos Core Doctor v{report['version']} ({report['os']} {report['machine']}, Python {report['python']})",
        f"Hardware Tier: {report['tier_plan']['tier_label']}",
        f"Recommended Model: {report['tier_plan']['recommended_model'] or 'none in the catalogue fits'} (num_ctx={report['tier_plan']['num_ctx']}, n_gpu_layers={report['tier_plan']['n_gpu_layers']}, oom_safe={report['tier_plan']['oom_safe']})",
        f"Models Dir: {report['models_dir']} [exists={report['models_dir_exists']}]",
        f"Runtime Active: {report['runtime_active']} (port={report['runtime_port']})",
    ]
    summary_txt = redact_support_text("\n".join(summary_lines) + "\n")

    if args.support_bundle:
        bundle_path = pathlib.Path(args.support_bundle).expanduser().resolve()
        bundle_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(bundle_path, "x", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("doctor_report.json", report_json + "\n")
                zf.writestr("system_summary.txt", summary_txt)
        except FileExistsError:
            print(f"Error: {bundle_path.name} already exists. Choose another name.", file=sys.stderr)
            return 1
        print(f"Created PII-redacted diagnostic support bundle: {redact_support_text(str(bundle_path))}")
        return 0

    if args.json:
        print(report_json)
    else:
        print(summary_txt.rstrip())
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kryptos-core",
        description="Kryptos Core command line & diagnostics.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Run loopback gateway server without GUI/X11.")
    p_serve.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1)")
    p_serve.add_argument("--port", type=int, default=0, help="Port (0 = ephemeral free port)")
    p_serve.add_argument("--log-level", default="info", help="Uvicorn log level")
    p_serve.set_defaults(func=_cmd_serve)

    p_open = sub.add_parser("open", help="Open the interface of the running gateway with a new single-use link.")
    p_open.add_argument("--print", dest="print_only", action="store_true", help="Print the link, do not open it")
    p_open.add_argument("--base-url", default=None, help="Explicit loopback gateway URL")
    p_open.set_defaults(func=_cmd_open)

    p_chat = sub.add_parser("chat", help="Terminal chat connected via runtime.json.")
    p_chat.add_argument("prompt", nargs="*", help="Optional single-shot prompt")
    p_chat.add_argument("--model", default="local-fast", help="Target model alias or ID")
    p_chat.add_argument("--base-url", default=None, help="Explicit loopback gateway URL")
    p_chat.add_argument("--firewall", action="store_true", help="Enable X-Prompt-Firewall header")
    p_chat.set_defaults(func=_cmd_chat)

    p_models = sub.add_parser("models", help="Inspect, discover, or pull local models.")
    msub = p_models.add_subparsers(dest="models_action", required=True)
    p_mlist = msub.add_parser("list", help="List curated catalog with Hardware-Fit.")
    p_mlist.set_defaults(func=_cmd_models_list)

    p_mdisc = msub.add_parser("discover", help="Zero-Copy scan of local Ollama/HF/LM Studio caches.")
    p_mdisc.set_defaults(func=_cmd_models_discover)

    p_mpull = msub.add_parser("pull", help="Prepare & download a model with explicit confirmation.")
    p_mpull.add_argument("model_id", help="Catalog model_id")
    p_mpull.add_argument("--yes", action="store_true", help="Skip interactive confirmation prompt")
    p_mpull.add_argument("--replace", action="store_true", help="Replace the model if it is already installed")
    p_mpull.set_defaults(func=_cmd_models_pull)

    p_keys = sub.add_parser("keys", help="Give each connected program its own key, with limited permissions.")
    ksub = p_keys.add_subparsers(dest="keys_action", required=True)
    ksub.add_parser("list", help="List the keys, their permissions and the day of last use.")
    p_kcreate = ksub.add_parser("create", help="Create a key and show it once.")
    p_kcreate.add_argument("name", help="Name of the program, for example: my-editor")
    p_kcreate.add_argument(
        "--allow",
        default="chat",
        help="Comma-separated: chat, documents, tools, tools:ask_documents, tools:table, tools:code_audit, "
        "or one MCP tool such as tools:model_inventory (default: chat)",
    )
    p_kcreate.add_argument("--expires-days", type=int, default=None, help="Days of validity (default: no end)")
    p_kcreate.add_argument(
        "--always-filter",
        action="store_true",
        help="Mask personal data in everything the program reads: use it for assistants that work online",
    )
    p_krevoke = ksub.add_parser("revoke", help="Revoke a key at once.")
    p_krevoke.add_argument("key", help="Name or ID")
    p_keys.set_defaults(func=_cmd_keys)

    p_doc = sub.add_parser("doctor", help="Check hardware sizing, paths, and export redacted support bundle.")
    p_doc.add_argument("--json", action="store_true", help="Output machine-readable JSON report")
    p_doc.add_argument("--support-bundle", default="", help="Write redacted diagnostics zip archive")
    p_doc.set_defaults(func=_cmd_doctor)

    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
