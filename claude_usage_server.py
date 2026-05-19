#!/usr/bin/env python3
"""Daemon HTTP que expone el uso de tu cuenta Claude en http://0.0.0.0:8099/usage

Lee el token OAuth de Claude Code, lo renueva si esta expirado,
y consulta la API cada 60 segundos.
El ESP32 se conecta por WiFi y lee el JSON de este endpoint.

Uso:
    pip install httpx
    python claude_usage_server.py
"""

import json
import os
import re
import subprocess
import sys
import getpass
import time
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path

PORT = 8099
POLL_INTERVAL = 60

CREDENTIALS_PATH = Path.home() / ".claude" / ".credentials.json"
KEYCHAIN_SERVICE = "Claude Code-credentials"
API_URL = "https://api.anthropic.com/v1/messages"
API_HEADERS_BASE = {
    "anthropic-version": "2023-06-01",
    "anthropic-beta": "oauth-2025-04-20",
    "Content-Type": "application/json",
    "User-Agent": "claude-usage-tracker/1.0",
}
API_BODY = {
    "model": "claude-haiku-4-5-20251001",
    "max_tokens": 1,
    "messages": [{"role": "user", "content": "hi"}],
}

latest_data = {
    "s": 0, "sr": 0,
    "w": 0, "wr": 0,
    "st": "unknown",
    "ok": False,
    "ts": 0,
}
data_lock = threading.Lock()


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _load_credentials() -> dict | None:
    try:
        raw = CREDENTIALS_PATH.read_text()
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError) as e:
        log(f"Error leyendo credenciales: {e}")
        return None

    if isinstance(data, dict):
        for v in data.values():
            if isinstance(v, dict) and "accessToken" in v:
                return v
        if "accessToken" in data:
            return data
    return None


def _save_credentials(creds: dict) -> None:
    full = {"claudeAiOauth": creds}
    try:
        CREDENTIALS_PATH.write_text(json.dumps(full))
        log("Credenciales actualizadas en disco")
    except OSError as e:
        log(f"Error guardando credenciales: {e}")



def _refresh_via_claude_cli() -> bool:
    """Usa el CLI de claude para renovar el token (maneja DPoP internamente)."""
    log("Renovando token via 'claude' CLI...")
    try:
        result = subprocess.run(
            ["claude", "-p", "hi", "--bare"],
            capture_output=True, text=True, timeout=30,
            stdin=subprocess.DEVNULL,
        )
        if result.returncode != 0:
            # --bare puede fallar, intentar sin el
            result = subprocess.run(
                ["claude", "-p", "hi"],
                capture_output=True, text=True, timeout=60,
                stdin=subprocess.DEVNULL,
            )
        if result.returncode == 0:
            log("Token renovado via CLI!")
            return True
        log(f"CLI fallo (rc={result.returncode}): {result.stderr[:200]}")
    except FileNotFoundError:
        log("'claude' no encontrado en PATH")
    except subprocess.TimeoutExpired:
        log("CLI timeout")
    return False


def read_token() -> str | None:
    if sys.platform == "darwin":
        try:
            out = subprocess.run(
                ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE,
                 "-a", getpass.getuser(), "-w"],
                check=True, capture_output=True, text=True, timeout=10,
            )
            blob = out.stdout.strip()
            try:
                data = json.loads(blob)
                for v in data.values():
                    if isinstance(v, dict) and "accessToken" in v:
                        return v["accessToken"]
                return data.get("accessToken")
            except json.JSONDecodeError:
                return blob if len(blob) > 20 else None
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            log(f"Keychain error: {e}")
            return None

    # Windows / Linux: credentials file
    creds = _load_credentials()
    if not creds:
        return None

    expires_at = creds.get("expiresAt", 0)
    now_ms = int(time.time() * 1000)

    if expires_at > 0 and now_ms >= expires_at - 60000:
        log("Token expirado, renovando via CLI...")
        if _refresh_via_claude_cli():
            # Re-leer credenciales actualizadas por el CLI
            creds = _load_credentials()
            if creds:
                return creds.get("accessToken")
        log("Refresh fallo, usando token expirado de todos modos...")

    return creds.get("accessToken")


def poll_api() -> dict | None:
    import httpx

    token = read_token()
    if not token:
        log("No se encontro token OAuth")
        return None

    headers = dict(API_HEADERS_BASE)
    headers["Authorization"] = f"Bearer {token}"

    try:
        resp = httpx.post(API_URL, headers=headers, json=API_BODY, timeout=20.0)
    except httpx.HTTPError as e:
        log(f"Error API: {e}")
        return None

    if resp.status_code == 401:
        log("401 - Token invalido, renovando via CLI...")
        if _refresh_via_claude_cli():
            creds = _load_credentials()
            if creds and creds.get("accessToken"):
                headers["Authorization"] = f"Bearer {creds['accessToken']}"
                try:
                    resp = httpx.post(API_URL, headers=headers, json=API_BODY, timeout=20.0)
                except httpx.HTTPError as e:
                    log(f"Error API retry: {e}")
                    return None

    if resp.status_code >= 400:
        log(f"API HTTP {resp.status_code}: {resp.text[:200]}")
        return None

    now = time.time()

    def hdr(name, default="0"):
        return resp.headers.get(name, default)

    def reset_minutes(reset_ts):
        try:
            mins = (float(reset_ts) - now) / 60.0
            return max(0, int(round(mins)))
        except ValueError:
            return 0

    def pct(util):
        try:
            return int(round(float(util) * 100))
        except ValueError:
            return 0

    payload = {
        "s": pct(hdr("anthropic-ratelimit-unified-5h-utilization")),
        "sr": reset_minutes(hdr("anthropic-ratelimit-unified-5h-reset")),
        "w": pct(hdr("anthropic-ratelimit-unified-7d-utilization")),
        "wr": reset_minutes(hdr("anthropic-ratelimit-unified-7d-reset")),
        "st": hdr("anthropic-ratelimit-unified-5h-status", "unknown"),
        "ok": True,
        "ts": int(now),
    }
    log(f"5h: {payload['s']}%  7d: {payload['w']}%  status: {payload['st']}")
    return payload


def poller_thread():
    global latest_data
    while True:
        result = poll_api()
        if result:
            with data_lock:
                latest_data = result
        time.sleep(POLL_INTERVAL)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/usage" or self.path == "/usage/":
            with data_lock:
                body = json.dumps(latest_data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/" or self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Claude Usage Server OK")
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, fmt, *args):
        pass


def main():
    log("=== Claude Usage HTTP Server ===")
    log(f"Endpoint: http://0.0.0.0:{PORT}/usage")
    log(f"Poll interval: {POLL_INTERVAL}s")
    log(f"Credenciales: {CREDENTIALS_PATH}")

    result = poll_api()
    if result:
        global latest_data
        latest_data = result
        log("Primera consulta exitosa!")
    else:
        log("Primera consulta fallo - se reintentara")

    t = threading.Thread(target=poller_thread, daemon=True)
    t.start()

    server = HTTPServer(("0.0.0.0", PORT), Handler)
    log(f"Server escuchando en puerto {PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("Detenido")
        server.server_close()


if __name__ == "__main__":
    main()
