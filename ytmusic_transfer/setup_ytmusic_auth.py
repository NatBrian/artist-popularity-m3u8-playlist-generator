#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import getpass
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, List, Tuple


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create a YouTube Music auth file for ytmusicapi."
    )
    parser.add_argument(
        "--auth-json",
        default="ytmusic_transfer/auth/browser.json",
        help="Output path for the ytmusicapi auth JSON.",
    )
    parser.add_argument(
        "--mode",
        choices=("auto", "oauth", "headers"),
        default="oauth",
        help="Auth mode. oauth is recommended. headers mode is less secure and requires explicit opt-in.",
    )
    parser.add_argument(
        "--no-open-browser",
        action="store_true",
        help="Do not auto-open browser during OAuth flow (if supported by ytmusicapi version).",
    )
    parser.add_argument(
        "--headers-file",
        default="",
        help="Path to a file containing raw request headers text.",
    )
    parser.add_argument(
        "--from-clipboard",
        action="store_true",
        help="Read raw request headers from Windows clipboard via PowerShell.",
    )
    parser.add_argument(
        "--keep-clipboard",
        action="store_true",
        help="Do not clear clipboard after reading headers (less secure).",
    )
    parser.add_argument(
        "--allow-insecure-headers-auth",
        action="store_true",
        help="Required to use headers auth mode. This mode handles sensitive cookies/tokens.",
    )
    parser.add_argument(
        "--oauth-client-id",
        default="",
        help="OAuth client ID for ytmusicapi OAuth flow (or set YTMUSIC_OAUTH_CLIENT_ID).",
    )
    parser.add_argument(
        "--no-prompt-oauth-credentials",
        action="store_true",
        help="Disable interactive prompt for missing OAuth client credentials.",
    )
    return parser.parse_args()


def apply_private_file_permissions(path: Path) -> None:
    try:
        path.chmod(0o600)
    except Exception:
        # Best-effort on non-POSIX platforms.
        pass
    if os.name == "nt":
        username = (os.getenv("USERNAME", "") or "").strip()
        if username:
            try:
                subprocess.run(
                    ["icacls", str(path), "/inheritance:r"],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                subprocess.run(
                    ["icacls", str(path), "/grant:r", f"{username}:F"],
                    check=False,
                    capture_output=True,
                    text=True,
                )
            except Exception:
                pass


def read_windows_clipboard() -> str:
    candidates = [
        ["powershell.exe", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
        ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
    ]
    for cmd in candidates:
        try:
            proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
        except Exception:
            continue
        text = (proc.stdout or "").strip()
        if text:
            return text
    raise SystemExit(
        "Unable to read clipboard via PowerShell. Copy headers manually and pass --headers-file."
    )


def clear_windows_clipboard() -> None:
    candidates = [
        ["powershell.exe", "-NoProfile", "-Command", "Set-Clipboard -Value ''"],
        ["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value ''"],
    ]
    for cmd in candidates:
        try:
            subprocess.run(cmd, check=True, capture_output=True, text=True)
            return
        except Exception:
            continue


def _call_with_supported_kwargs(func: Callable[..., Any], **kwargs: Any) -> Any:
    try:
        sig = inspect.signature(func)
        filtered = {k: v for k, v in kwargs.items() if k in sig.parameters}
    except Exception:
        filtered = dict(kwargs)
    return func(**filtered)


def parse_headers_text(headers_raw: str) -> dict[str, str]:
    text = headers_raw.strip()
    if not text:
        return {}

    # Accept JSON object format as documented in ytmusicapi browser auth docs.
    if text.startswith("{"):
        try:
            payload = json.loads(text)
            if isinstance(payload, dict):
                out: dict[str, str] = {}
                for key, value in payload.items():
                    k = str(key).strip().lower()
                    v = str(value).strip()
                    if k and v and k not in out:
                        out[k] = v
                return out
        except Exception:
            pass

    out: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        k = key.strip().lower()
        v = value.strip()
        if k and v and k not in out:
            out[k] = v
    return out


def build_headers_raw_from_map(headers: dict[str, str]) -> str:
    ordered_keys = sorted(headers.keys())
    return "\n".join(f"{k}: {headers[k]}" for k in ordered_keys)


def _oauth_candidates(ytmusicapi_module: Any, ytmusic_class: Any) -> List[Tuple[str, Callable[..., Any]]]:
    out: List[Tuple[str, Callable[..., Any]]] = []
    if hasattr(ytmusicapi_module, "setup_oauth"):
        out.append(("ytmusicapi.setup_oauth", ytmusicapi_module.setup_oauth))
    if hasattr(ytmusic_class, "setup_oauth"):
        out.append(("YTMusic.setup_oauth", ytmusic_class.setup_oauth))
    return out


def resolve_oauth_credentials(
    cli_client_id: str,
    allow_prompt: bool,
) -> Tuple[str, str]:
    client_id = (cli_client_id or os.getenv("YTMUSIC_OAUTH_CLIENT_ID", "")).strip()
    client_secret = os.getenv("YTMUSIC_OAUTH_CLIENT_SECRET", "").strip()

    if bool(client_id) != bool(client_secret):
        raise SystemExit(
            "OAuth requires both client_id and client_secret.\n"
            "Provide client_id via --oauth-client-id or YTMUSIC_OAUTH_CLIENT_ID,\n"
            "and provide client_secret via YTMUSIC_OAUTH_CLIENT_SECRET."
        )

    if client_id and client_secret:
        return client_id, client_secret

    if allow_prompt and sys.stdin.isatty():
        print("OAuth client credentials are required by ytmusicapi (YouTube policy change).")
        client_id = input("OAuth Client ID: ").strip()
        client_secret = getpass.getpass("OAuth Client Secret (hidden): ").strip()

        if bool(client_id) != bool(client_secret):
            raise SystemExit("Both OAuth Client ID and Client Secret are required.")

    return client_id, client_secret


def run_oauth_setup(
    ytmusicapi_module: Any,
    ytmusic_class: Any,
    output_path: Path,
    open_browser: bool = True,
    client_id: str = "",
    client_secret: str = "",
) -> str:
    errors: List[str] = []
    creds_kwargs = {}
    if client_id and client_secret:
        creds_kwargs = {"client_id": client_id, "client_secret": client_secret}

    for name, func in _oauth_candidates(ytmusicapi_module, ytmusic_class):
        kwargs_variants = [
            {**creds_kwargs, "filepath": str(output_path), "open_browser": open_browser},
            {**creds_kwargs, "file": str(output_path), "open_browser": open_browser},
            {**creds_kwargs, "filepath": str(output_path)},
            {**creds_kwargs, "file": str(output_path)},
        ]
        for kwargs in kwargs_variants:
            try:
                _call_with_supported_kwargs(func, **kwargs)
                return name
            except Exception as exc:
                errors.append(f"{name}: {exc}")

    version = getattr(ytmusicapi_module, "__version__", "unknown")
    missing_oauth_args = "required positional arguments: 'client_id' and 'client_secret'" in " | ".join(
        errors
    )
    if missing_oauth_args and not (client_id and client_secret):
        raise SystemExit(
            "OAuth in your ytmusicapi requires client_id/client_secret.\n"
            "Create OAuth credentials in Google Cloud (OAuth client type: TVs and Limited Input devices), then rerun with:\n"
            "  --oauth-client-id <id>\n"
            "Or set env vars:\n"
            "  YTMUSIC_OAUTH_CLIENT_ID and YTMUSIC_OAUTH_CLIENT_SECRET"
        )
    raise SystemExit(
        "OAuth setup failed in this ytmusicapi environment "
        f"(version: {version})."
    )


def run_headers_setup(
    ytmusicapi_module: Any, ytmusic_class: Any, output_path: Path, headers_raw: str
) -> str:
    if not headers_raw.strip():
        raise SystemExit("Headers mode requires request headers via --headers-file or --from-clipboard.")

    parsed_headers = parse_headers_text(headers_raw)
    if not parsed_headers:
        raise SystemExit(
            "Could not parse request headers. Provide raw 'key: value' lines or a JSON object."
        )

    if "cookie" not in parsed_headers:
        raise SystemExit(
            "Missing Cookie header. ytmusicapi browser auth needs it.\n"
            "In Chrome/Edge: open a POST /browse request, Headers tab, and copy Request headers section;\n"
            "or manually add a line: Cookie: <your full cookie string>."
        )

    normalized_headers_raw = build_headers_raw_from_map(parsed_headers)

    candidates: List[Tuple[str, Callable[..., Any]]] = []
    if hasattr(ytmusicapi_module, "setup"):
        candidates.append(("ytmusicapi.setup", ytmusicapi_module.setup))
    if hasattr(ytmusic_class, "setup"):
        candidates.append(("YTMusic.setup", ytmusic_class.setup))

    errors: List[str] = []
    for name, func in candidates:
        try:
            kwargs = {"filepath": str(output_path)}
            if normalized_headers_raw:
                kwargs["headers_raw"] = normalized_headers_raw
            _call_with_supported_kwargs(func, **kwargs)
            return name
        except Exception as exc:
            errors.append(f"{name}: {exc}")

    version = getattr(ytmusicapi_module, "__version__", "unknown")
    raise SystemExit(
        "Could not run headers-based setup in this ytmusicapi environment "
        f"(version: {version})."
    )


def run_setup(
    ytmusicapi_module: Any,
    ytmusic_class: Any,
    output_path: Path,
    mode: str = "auto",
    headers_raw: str = "",
    open_browser: bool = True,
    oauth_client_id: str = "",
    oauth_client_secret: str = "",
    allow_insecure_headers_auth: bool = False,
) -> str:
    effective_mode = "oauth" if mode == "auto" else mode
    if effective_mode == "oauth":
        return run_oauth_setup(
            ytmusicapi_module,
            ytmusic_class,
            output_path,
            open_browser=open_browser,
            client_id=oauth_client_id,
            client_secret=oauth_client_secret,
        )
    if effective_mode == "headers":
        if not allow_insecure_headers_auth:
            raise SystemExit(
                "Headers auth mode is disabled by default due to cookie/token exposure risk.\n"
                "Re-run with --allow-insecure-headers-auth only if you explicitly accept that risk."
            )
        return run_headers_setup(ytmusicapi_module, ytmusic_class, output_path, headers_raw=headers_raw)

    raise SystemExit(f"Unsupported auth mode: {mode}")


def main() -> None:
    args = parse_args()
    output_path = Path(args.auth_json).expanduser()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        import ytmusicapi
        from ytmusicapi import YTMusic
    except ImportError as exc:
        raise SystemExit(
            "ytmusicapi is not installed. Run: python -m pip install -r ytmusic_transfer/requirements.txt"
        ) from exc

    headers_raw = ""
    if args.headers_file:
        headers_raw = Path(args.headers_file).expanduser().read_text(
            encoding="utf-8", errors="replace"
        )
    elif args.from_clipboard:
        headers_raw = read_windows_clipboard()
        if not args.keep_clipboard:
            clear_windows_clipboard()

    oauth_client_id = ""
    oauth_client_secret = ""
    if args.mode in ("auto", "oauth"):
        oauth_client_id, oauth_client_secret = resolve_oauth_credentials(
            cli_client_id=args.oauth_client_id,
            allow_prompt=not args.no_prompt_oauth_credentials,
        )

    if args.mode in ("auto", "oauth"):
        print("Starting YouTube Music auth setup (OAuth preferred)...")
        print("A browser window may open for Google login and consent.")
    else:
        print("Starting YouTube Music auth setup (headers mode)...")

    used_provider = run_setup(
        ytmusicapi_module=ytmusicapi,
        ytmusic_class=YTMusic,
        output_path=output_path,
        mode=args.mode,
        headers_raw=headers_raw,
        open_browser=not args.no_open_browser,
        oauth_client_id=oauth_client_id,
        oauth_client_secret=oauth_client_secret,
        allow_insecure_headers_auth=args.allow_insecure_headers_auth,
    )
    headers_raw = ""
    if not output_path.exists():
        raise SystemExit(f"Auth setup completed but file was not created: {output_path}")

    apply_private_file_permissions(output_path)
    print(f"Setup provider: {used_provider}")
    print(f"Saved auth file to: {output_path}")


if __name__ == "__main__":
    main()
