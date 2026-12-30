from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import secrets
import sys
import threading
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from typing import Any


CLIENT_ID = "interaflo-cli"
KEYRING_SERVICE = "interaflo-cli"
SUPPORTED_ENVIRONMENTS = ("localhost", "dev", "production")


def _urls(environment: str) -> tuple[str, str]:
    if environment == "localhost":
        return (
            os.getenv("INTERAFLO_USERS_URL", "http://localhost:8008").rstrip("/"),
            os.getenv("INTERAFLO_FRONTEND_URL", "http://localhost:3005").rstrip("/"),
        )
    if environment == "dev":
        return (
            os.getenv("INTERAFLO_USERS_URL", "https://users.dev.interaims.com").rstrip("/"),
            os.getenv("INTERAFLO_FRONTEND_URL", "https://dev.interaims.com").rstrip("/"),
        )
    if environment == "production":
        return (
            os.getenv("INTERAFLO_USERS_URL", "https://users.interapro.tech").rstrip("/"),
            os.getenv("INTERAFLO_FRONTEND_URL", "https://flo.interapro.tech").rstrip("/"),
        )
    raise ValueError(f"Unsupported environment: {environment}")


def _random_urlsafe(length: int = 32) -> str:
    return secrets.token_urlsafe(length)


def create_pkce_pair() -> tuple[str, str]:
    verifier = _random_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _json_request(url: str, payload: dict[str, Any]) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Accept": "application/json", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8"))
        except Exception:
            detail = {}
        message = detail.get("detail") if isinstance(detail, dict) else None
        raise RuntimeError(message or f"Intera authentication request failed ({exc.code}).") from exc
    if not isinstance(result, dict):
        raise RuntimeError("Intera authentication returned an invalid response.")
    return result


class _CallbackHandler(BaseHTTPRequestHandler):
    """Base callback handler; each login supplies its own state object."""

    def do_GET(self):  # noqa: N802 - required by BaseHTTPRequestHandler
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/callback":
            self.send_error(404)
            return
        values = urllib.parse.parse_qs(parsed.query)
        self.callback_state["result"] = {key: items[-1] for key, items in values.items() if items}
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; img-src data:; style-src 'unsafe-inline'")
        self.end_headers()
        self.wfile.write(_callback_page(self.callback_state["result"]).encode("utf-8"))
        self.callback_state["received"].set()

    def log_message(self, *_args):
        return


def _asset_data_uri(name: str) -> str:
    try:
        asset = files("interaflo_cli").joinpath("assets", name).read_bytes()
    except (FileNotFoundError, ModuleNotFoundError, OSError):
        return ""
    mime = "image/png" if name.endswith(".png") else "application/octet-stream"
    return f"data:{mime};base64,{base64.b64encode(asset).decode('ascii')}"


def _callback_page(result: dict[str, str]) -> str:
    failed = bool(result.get("error")) or not result.get("code")
    title = "Connection needs attention" if failed else "Workspace access approved"
    message = (
        html.escape(result.get("error_description") or result.get("error") or "The connection could not be completed.")
        if failed
        else "Return to your terminal to finish connecting to your InteraFlo workspace."
    )
    icon = (
        '<path d="M8 12.5 10.7 15 16.5 9"/><circle cx="12" cy="12" r="9"/>'
        if not failed
        else '<path d="M12 7.5v5.5"/><path d="M12 16.8h.01"/><circle cx="12" cy="12" r="9"/>'
    )
    status_class = "success" if not failed else "failure"
    light_mark = _asset_data_uri("interaflo-mark-on-light.png")
    dark_mark = _asset_data_uri("interaflo-mark-on-dark.png")
    mark = (
        f'<picture><source media="(prefers-color-scheme: dark)" srcset="{dark_mark}">'
        f'<img src="{light_mark}" width="40" height="40" alt=""></picture>'
        if light_mark and dark_mark
        else ""
    )
    icons = (
        f'<link rel="icon" href="{light_mark}" type="image/png">'
        f'<link rel="icon" href="{dark_mark}" type="image/png" media="(prefers-color-scheme: dark)">'
        if light_mark and dark_mark
        else ""
    )
    return f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>{html.escape(title)} · InteraFlo</title>
    {icons}
    <style>
      :root {{
        color-scheme: light dark;
        font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
        --ink: #101727;
        --muted: #435268;
        --line: #d4dfed;
        --card: #fafdff;
        --success: #075e4a;
        --success-fill: #e0f8ef;
        --failure: #b42318;
        --failure-fill: #fff1f0;
        --canvas: linear-gradient(145deg, #fafdff, #eef5ff 50%, #e7fbf4);
        --glow: rgb(59 130 246 / 14%);
        --shadow: #0f172a55;
      }}
      @media (prefers-color-scheme: dark) {{
        :root {{
          --ink: #f5f8ff;
          --muted: #c4d0e2;
          --line: #283c58;
          --card: #101727;
          --success: #a3f5ca;
          --success-fill: #123333;
          --failure: #ffb8b8;
          --failure-fill: #38202b;
          --canvas: linear-gradient(145deg, #081225, #0d1c37 55%, #082a2c);
          --glow: rgb(59 130 246 / 20%);
          --shadow: #020617;
        }}
      }}
      * {{ box-sizing: border-box; }}
      body {{ margin: 0; color: var(--ink); background: radial-gradient(ellipse at 82% 12%, var(--glow), transparent 30rem), var(--canvas); }}
      .shell {{ display: grid; min-height: 100vh; min-height: 100dvh; place-items: center; padding: 20px; }}
      .card {{ width: min(100%, 520px); padding: clamp(24px, 6vw, 40px); border: 1px solid var(--line); border-radius: 24px; background: var(--card); box-shadow: 0 24px 65px -42px var(--shadow); }}
      .brand {{ display: flex; align-items: center; gap: 8px; margin-bottom: 28px; font-size: 40px; font-weight: 750; letter-spacing: -.025em; line-height: 1; }}
      .brand img {{ display: block; }}
      .status {{ display: grid; width: 48px; height: 48px; place-items: center; margin-bottom: 16px; border-radius: 12px; background: var(--success-fill); color: var(--success); }}
      .status.failure {{ background: var(--failure-fill); color: var(--failure); }}
      .status svg {{ width: 27px; height: 27px; fill: none; stroke: currentColor; stroke-linecap: round; stroke-linejoin: round; stroke-width: 1.8; }}
      h1 {{ margin: 0; font-size: clamp(28px, 6vw, 36px); line-height: 1.12; letter-spacing: -.04em; }}
      p {{ margin: 14px 0 0; color: var(--muted); font-size: 15px; line-height: 1.6; overflow-wrap: anywhere; }}
      .hint {{ margin-top: 24px; padding-top: 16px; border-top: 1px solid var(--line); font-size: 14px; }}
    </style>
  </head>
  <body>
    <main class="shell">
      <section class="card" aria-live="polite">
        <div class="brand">{mark}<span>InteraFlo</span></div>
        <div class="status {status_class}" aria-hidden="true"><svg viewBox="0 0 24 24">{icon}</svg></div>
        <h1>{html.escape(title)}</h1>
        <p>{message}</p>
        <p class="hint">You can close this window.</p>
      </section>
    </main>
  </body>
</html>"""


def _wait_for_callback(state: str, timeout: int = 600) -> tuple[ThreadingHTTPServer, threading.Thread]:
    callback_state = {"result": {}, "received": threading.Event(), "expected_state": state}

    class LoginCallbackHandler(_CallbackHandler):
        def __init__(self, request, client_address, server):
            self.callback_state = callback_state
            super().__init__(request, client_address, server)

    server = ThreadingHTTPServer(("127.0.0.1", 0), LoginCallbackHandler)
    server.callback_state = callback_state
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        return server, thread  # type: ignore[return-value]
    except Exception:
        server.server_close()
        raise


def _receive_callback(server: ThreadingHTTPServer, timeout: int = 600) -> dict[str, str]:
    try:
        callback_state = getattr(server, "callback_state", None)
        if callback_state is None or not callback_state["received"].wait(timeout):
            raise RuntimeError("Timed out waiting for the browser connection.")
        result = dict(callback_state["result"])
        if result.get("error"):
            raise RuntimeError(result.get("error_description") or result["error"])
        if not result.get("code"):
            raise RuntimeError("The browser did not return an authorization code.")
        if not secrets.compare_digest(result.get("state", ""), callback_state["expected_state"]):
            raise RuntimeError("The browser callback state did not match this login attempt.")
        return result
    finally:
        server.shutdown()
        server.server_close()


def _credential_file() -> Path:
    if os.name == "nt":
        root = Path(os.getenv("APPDATA", Path.home() / "AppData/Roaming"))
    else:
        root = Path(os.getenv("XDG_CONFIG_HOME", Path.home() / ".config"))
    directory = root / "interaflo"
    directory.mkdir(parents=True, exist_ok=True)
    try:
        directory.chmod(0o700)
    except OSError:
        pass
    return directory / "credentials.json"


def _active_environment_file() -> Path:
    """Return the small, non-secret file that selects the bridge target."""
    return _credential_file().with_name("active-environment")


def set_active_environment(environment: str) -> None:
    if environment not in SUPPORTED_ENVIRONMENTS:
        raise ValueError(f"Unsupported environment: {environment}")
    path = _active_environment_file()
    path.write_text(f"{environment}\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def load_active_environment() -> str | None:
    path = _active_environment_file()
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value if value in SUPPORTED_ENVIRONMENTS else None


def _write_credentials_file(path: Path, payload: dict[str, Any]) -> None:
    """Replace the fallback credential file without exposing a partial write."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    temporary_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_path = handle.name
            handle.write(json.dumps(payload, indent=2))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary_path, 0o600)
        os.replace(temporary_path, path)
    finally:
        if temporary_path:
            try:
                Path(temporary_path).unlink(missing_ok=True)
            except OSError:
                pass


def _keyring():
    try:
        import keyring

        return keyring
    except ImportError:
        return None


def save_credentials(environment: str, credentials: dict[str, Any]) -> None:
    serialized = json.dumps({**credentials, "saved_at": int(time.time())})
    keyring = _keyring()
    if keyring:
        try:
            keyring.set_password(KEYRING_SERVICE, environment, serialized)
            set_active_environment(environment)
            return
        except Exception:
            pass
    if os.getenv("INTERAFLO_DISABLE_FILE_CREDENTIALS") == "1":
        raise RuntimeError(
            "The OS keyring is unavailable and file credential fallback is disabled. "
            "Install/configure a keyring or set INTERAFLO_DISABLE_FILE_CREDENTIALS=0 for local development."
        )
    print(
        "Warning: InteraFlo is using a private plaintext credential fallback because the OS keyring is unavailable.",
        file=sys.stderr,
    )
    path = _credential_file()
    existing = {}
    if path.exists():
        try:
            existing = json.loads(path.read_text())
        except (OSError, ValueError):
            existing = {}
    existing[environment] = json.loads(serialized)
    _write_credentials_file(path, existing)
    set_active_environment(environment)


def load_credentials(environment: str) -> dict[str, Any] | None:
    keyring = _keyring()
    if keyring:
        try:
            value = keyring.get_password(KEYRING_SERVICE, environment)
            if value:
                return json.loads(value)
        except Exception:
            pass
    path = _credential_file()
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text()).get(environment)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def delete_credentials(environment: str) -> None:
    keyring = _keyring()
    if keyring:
        try:
            keyring.delete_password(KEYRING_SERVICE, environment)
        except Exception:
            pass
    path = _credential_file()
    if not path.exists():
        return
    try:
        existing = json.loads(path.read_text())
        existing.pop(environment, None)
        if existing:
            _write_credentials_file(path, existing)
        else:
            path.unlink()
    except (OSError, ValueError):
        pass
    if load_active_environment() == environment:
        remaining = next((candidate for candidate in SUPPORTED_ENVIRONMENTS if load_credentials(candidate)), None)
        if remaining:
            set_active_environment(remaining)
        else:
            try:
                _active_environment_file().unlink(missing_ok=True)
            except OSError:
                pass


def login(environment: str, *, preferred_profile_id: str | None = None) -> dict[str, Any]:
    users_url, _ = _urls(environment)
    verifier, challenge = create_pkce_pair()
    state = _random_urlsafe(24)
    server, _thread = _wait_for_callback(state)
    redirect_uri = f"http://127.0.0.1:{server.server_port}/callback"
    try:
        start_payload = {
            "client_id": CLIENT_ID,
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        if preferred_profile_id:
            start_payload["preferred_profile_id"] = str(preferred_profile_id).strip()
        start = _json_request(
            f"{users_url}/auth/mcp/connect/start/",
            start_payload,
        )
        frontend_url = start.get("frontend_url")
        if not frontend_url:
            raise RuntimeError("The users service did not return a connection URL.")
        print(f"Opening InteraFlo in your browser: {frontend_url}")
        if not webbrowser.open(frontend_url):
            print(f"If it did not open, copy this URL into your browser:\n{frontend_url}")
        callback = _receive_callback(server)
        token = _json_request(
            f"{users_url}/auth/mcp/connect/token/",
            {
                "code": callback["code"],
                "code_verifier": verifier,
                "client_id": CLIENT_ID,
                "redirect_uri": redirect_uri,
            },
        )
        save_credentials(environment, token)
        return token
    except Exception:
        server.shutdown()
        server.server_close()
        raise


def revoke(environment: str) -> None:
    users_url, _ = _urls(environment)
    credentials = load_credentials(environment)
    if credentials and credentials.get("refresh_token"):
        try:
            _json_request(
                f"{users_url}/auth/mcp/connect/revoke/",
                {"refresh_token": credentials["refresh_token"]},
            )
        finally:
            delete_credentials(environment)
    else:
        delete_credentials(environment)


def refresh(environment: str) -> dict[str, Any]:
    users_url, _ = _urls(environment)
    credentials = load_credentials(environment)
    if not credentials or not credentials.get("refresh_token"):
        raise RuntimeError("No InteraFlo login is stored. Run `interaflo login` first.")
    token = _json_request(
        f"{users_url}/auth/mcp/connect/refresh/",
        {"refresh_token": credentials["refresh_token"]},
    )
    updated = {
        **credentials,
        "access_token": token.get("access_token", token.get("access", credentials.get("access_token"))),
    }
    for key in ("expires_in", "expires_at", "access_token_expires_at"):
        if token.get(key) is not None:
            updated[key] = token[key]
    if token.get("refresh_token") or token.get("refresh"):
        updated["refresh_token"] = token.get("refresh_token", token.get("refresh"))
    if token.get("authorization_context"):
        updated["authorization_context"] = token["authorization_context"]
    save_credentials(environment, updated)
    return updated
