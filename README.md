# Unitree G1 Web Control Interface

An onboard **FastAPI + WebSocket** control plane for the **Unitree G1 humanoid robot** (NVIDIA Jetson). Replaces error-prone SSH/terminal sessions with a browser-accessible, fail-closed safety dashboard, live telemetry, an event-driven Linux Web PTY terminal, synchronized media playback, and an AI voice-assistant launcher over local Wi-Fi/mDNS.

> See [PROJECT_DETAILS.md](PROJECT_DETAILS.md) for full component internals, API specs, and sequence diagrams.

---

## Architecture

```mermaid
flowchart LR
    Browser["Browser / Mobile PWA<br/>(ES6 JS + xterm.js)"]
    subgraph Jetson["Onboard Jetson (FastAPI / Uvicorn :8443)"]
        MW["Raw ASGI Middleware<br/>(Auth + CSP / Security Headers)"]
        REST["REST Routers<br/>(auth, commands, system, ai, video)"]
        WS["WebSockets<br/>(/ws 10Hz telemetry + 500ms heartbeat)<br/>(/ws/terminal PTY) · (/ws/video)"]
        FSM["Fail-Closed Safety State Machine<br/>(LOCKED → ARMED · E-Stop · Safe Stand)"]
        PTY["Event-Driven Linux PTY<br/>(pty.openpty + loop.add_reader)"]
    end
    SDK["Unitree SDK2 / CycloneDDS<br/>(LocoClient · G1ArmActionClient · AudioClient)<br/>or Automatic Dry-Run Simulation"]

    Browser <--> MW
    MW --> REST --> FSM --> SDK
    MW --> WS --> FSM
    WS <--> PTY
```

---

## Key Engineering Highlights

- **Raw ASGI Middleware:** `AuthMiddleware` and `SecurityHeadersMiddleware` are implemented as raw ASGI classes so WebSocket scopes pass through without Starlette HTTP wrapper overhead while HTTP responses enforce strict CSP, `X-Frame-Options: DENY`, and `nosniff`.
- **Fail-Closed Bipedal Safety State Machine:** Boots in `InterfaceState.LOCKED` (motion endpoints return HTTP `423 Locked` via `@requires_armed`). Uses a non-blocking **High-Level Safe Stand** (`StopMove → Move(0, 0, 0) → Start` via `loop.run_in_executor`) instead of damp/limp mode (which collapses a bipedal humanoid) on startup, shutdown, E-Stop, client disconnect, or 3 missed 500 ms WebSocket heartbeats.
- **Automatic Simulation Fallback:** If `unitree_sdk2py` or DDS is unavailable (e.g., on a dev laptop), `RobotManager` gracefully degrades to dry-run simulation mode so the entire UI, auth, and WebSocket flow can be tested without hardware.
- **Hardened Stdlib-Only Auth:** PBKDF2-SHA256 (`260,000` iterations + random 16-byte salt), constant-time `hmac.compare_digest`, 256-bit `HttpOnly`/`SameSite=Strict` sessions with 24 h sliding TTL + background 10-min GC, double-submit CSRF validation, and per-IP exponential-backoff login lockout (`5` failures → `30 s` doubling to `15 min`).
- **Event-Driven Linux Web PTY (`/ws/terminal`):** Zero-poll kernel I/O using `pty.openpty()`, `os.setsid`, `loop.add_reader`, and `TIOCSWINSZ` resize ioctls; caps concurrent sessions at 2 and terminates the full process group (`SIGKILL`) on disconnect.
- **Cross-Service AI & Audio Orchestration:** Launches and streams logs from the companion Gemini Live voice/gesture service (`unitree_g1_speech`), controls speaker volume via non-blocking `pactl` calls, and decouples `/ws/video` from robot heartbeat safety locks.

---

## Quick Start (Local Development / Simulation Mode)

You can run the full web server locally without a physical robot (it automatically boots in dry-run simulation mode):

```bash
pip install -r requirements.txt

# 1. Configure login credentials (writes hashed PBKDF2 credentials to auth_config.json)
python3 set_password.py

# 2. Start the FastAPI server (default port 8443)
python3 main.py
```

Open `http://localhost:8443` in your browser.

---

## Onboard Jetson Deployment (systemd + mDNS + Optional Hotspot)

```bash
# Install dependencies, configure Avahi mDNS (g1robot.local), and enable g1-web.service
sudo HOTSPOT_PASSWORD="your-strong-password" bash install.sh
```

Access from any device on the robot's network:
- **mDNS (preferred):** `http://g1robot.local:8443`
- **Standalone Wi-Fi Hotspot:** `sudo bash hotspot.sh start` → `http://192.168.50.1:8443`

### Managing the Service

```bash
sudo systemctl status g1-web
sudo journalctl -u g1-web -f
sudo systemctl restart g1-web
sudo bash uninstall.sh
```

To override the CycloneDDS network interface (`eth0` by default) or port:

```bash
sudo systemctl edit g1-web
# [Service]
# Environment="ROBOT_INTERFACE=eth0"
# Environment="SERVER_PORT=8443"
```

---

## Tech Stack

- **Backend:** Python 3.9+, FastAPI, Uvicorn, WebSockets, Jinja2, `httpx`, `asyncio`
- **Robotics & OS:** Unitree SDK2 Python (`CycloneDDS`), Linux PTY (`termios`/`pty`), PulseAudio (`pactl`), `systemd`, Avahi mDNS, NetworkManager (`nmcli`)
- **Frontend:** Vanilla ES6 JS, HTML5/CSS3, `xterm.js` + `xterm-addon-fit`, PWA manifest
