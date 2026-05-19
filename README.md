# Claude Usage Server 🖥️📊

A lightweight Python daemon that exposes your [Claude Code](https://docs.anthropic.com/en/docs/claude-code) (Pro/Max) rate-limit usage as a local HTTP JSON endpoint.

Built to feed hardware dashboards (ESP32, Raspberry Pi, etc.), menu-bar widgets, or anything that can make an HTTP GET.

```
┌──────────────┐  OAuth   ┌───────────────┐  HTTP GET   ┌────────────┐
│  Claude API  │◄────────│  this daemon  │◄───────────│ your device│
│  (Anthropic) │────────►│  :8099/usage  │───────────►│ ESP32, RPi │
└──────────────┘ headers  └───────────────┘   JSON      └────────────┘
```

---

## What it does

1. Reads your **Claude Code OAuth token** from `~/.claude/.credentials.json` (or macOS Keychain).
2. Sends a minimal API request every **60 seconds** to read the rate-limit headers.
3. Serves the parsed data on **`http://0.0.0.0:8099/usage`** as JSON.
4. Auto-refreshes expired tokens by calling `claude -p "hi"` under the hood.

---

## Requirements

- **Python 3.10+**
- **[Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code)** installed and authenticated (`claude` in your PATH)
- **httpx** — the only external dependency

```bash
pip install httpx
```

---

## Quick start

```bash
# Clone
git clone https://github.com/<your-user>/claude-usage-server.git
cd claude-usage-server

# Install dependency
pip install httpx

# Run
python claude_usage_server.py
```

You should see:

```
[12:34:56] === Claude Usage HTTP Server ===
[12:34:56] Endpoint: http://0.0.0.0:8099/usage
[12:34:56] Poll interval: 60s
[12:34:57] 5h: 23%  7d: 8%  status: normal
[12:34:57] Server escuchando en puerto 8099
```

Test it:

```bash
curl http://localhost:8099/usage
```

---

## JSON response

```jsonc
{
  "s":  23,        // 5-hour usage percentage (0-100)
  "sr": 187,       // 5-hour reset in minutes
  "w":  8,         // 7-day usage percentage (0-100)
  "wr": 4320,      // 7-day reset in minutes
  "st": "normal",  // 5-hour status: "normal" | "throttled" | "exhausted"
  "ok": true,      // true if last API call succeeded
  "ts": 1716100000 // unix timestamp of last successful poll
}
```

| Field | Type | Description |
|-------|------|-------------|
| `s` | int | 5-hour sliding window usage (0–100%) |
| `sr` | int | Minutes until 5-hour window resets |
| `w` | int | 7-day sliding window usage (0–100%) |
| `wr` | int | Minutes until 7-day window resets |
| `st` | string | Rate-limit status from Anthropic |
| `ok` | bool | `false` if token is missing or API unreachable |
| `ts` | int | Unix epoch of the last successful data fetch |

---

## Consuming from an ESP32 / Arduino

The endpoint returns plain JSON over HTTP — no auth needed on your local network. Here's a minimal example:

```cpp
#include <WiFi.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>  // v7 — install from Library Manager

const char* WIFI_SSID = "YOUR_SSID";
const char* WIFI_PASS = "YOUR_PASSWORD";

// Use your computer's local IP (run `ipconfig` or `ifconfig`)
const char* SERVER_URL = "http://192.168.x.x:8099/usage";

int usage5h, usage7d, reset5h, reset7d;
String status5h;
bool dataOk;

bool fetchUsage() {
  HTTPClient http;
  http.begin(SERVER_URL);
  http.setTimeout(10000);
  int code = http.GET();
  if (code != 200) { http.end(); return false; }

  String body = http.getString();
  http.end();

  JsonDocument doc;
  if (deserializeJson(doc, body)) return false;

  usage5h  = doc["s"]  | 0;
  reset5h  = doc["sr"] | 0;
  usage7d  = doc["w"]  | 0;
  reset7d  = doc["wr"] | 0;
  status5h = (const char*)(doc["st"] | "unknown");
  dataOk   = doc["ok"] | false;
  return true;
}

void setup() {
  Serial.begin(115200);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  while (WiFi.status() != WL_CONNECTED) delay(500);
  Serial.println("WiFi connected: " + WiFi.localIP().toString());

  if (fetchUsage()) {
    Serial.printf("5h: %d%%  7d: %d%%  status: %s\n",
                  usage5h, usage7d, status5h.c_str());
  }
}

void loop() {
  fetchUsage();
  // Render to your display here...
  delay(30000);  // poll every 30s
}
```

> **Tip:** The daemon polls Anthropic every 60s, so fetching from your device every 30s is fine — you'll just read cached data between updates.

---

## Configuration

Edit these constants at the top of `claude_usage_server.py`:

| Variable | Default | Description |
|----------|---------|-------------|
| `PORT` | `8099` | HTTP server port |
| `POLL_INTERVAL` | `60` | Seconds between API polls |

---

## How token refresh works

Claude Code uses OAuth with DPoP-bound tokens. Direct token refresh requires crypto that's hard to replicate outside the CLI. Instead, this daemon calls:

```bash
claude -p "hi" --bare
```

This makes the CLI authenticate and refresh the token in `~/.claude/.credentials.json`, which the daemon then re-reads. Simple and reliable.

---

## Platform support

| OS | Token source | Status |
|----|-------------|--------|
| **Windows** | `~/.claude/.credentials.json` | ✅ Tested |
| **macOS** | Keychain → `Claude Code-credentials` | ✅ Should work |
| **Linux** | `~/.claude/.credentials.json` | ✅ Should work |

---

## Running as a background service

### Windows (Task Scheduler)

1. Open Task Scheduler → Create Basic Task
2. Trigger: "At log on"
3. Action: Start a program
   - Program: `python`
   - Arguments: `C:\path\to\claude_usage_server.py`
4. Check "Run with highest privileges"

### macOS / Linux (systemd)

```ini
# /etc/systemd/system/claude-usage.service
[Unit]
Description=Claude Usage Server
After=network.target

[Service]
ExecStart=/usr/bin/python3 /path/to/claude_usage_server.py
Restart=always
User=YOUR_USER

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now claude-usage.service
```

### macOS (launchd)

```xml
<!-- ~/Library/LaunchAgents/com.claude.usage-server.plist -->
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.claude.usage-server</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>/path/to/claude_usage_server.py</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
</dict>
</plist>
```

---

## Endpoints

| Path | Method | Description |
|------|--------|-------------|
| `/usage` | GET | JSON with usage data |
| `/health` | GET | `Claude Usage Server OK` (plain text) |

---

## Security notes

- The server **binds to `0.0.0.0`** — any device on your local network can reach it.
- **No secrets are exposed** — the endpoint only returns usage percentages and timestamps.
- Your OAuth token never leaves the daemon process.
- If you want to restrict access, run it on `127.0.0.1` and set up a reverse proxy, or change the bind address in the source.

---

## License

MIT — do whatever you want with it.

---

## Credits

Built with ☕ and [Claude Code](https://docs.anthropic.com/en/docs/claude-code).
