# G1 Web Control Interface — Project Architecture & Technical Details

## 1. Executive Summary

The **G1 Web Control Interface** (`g1_web`) is an asynchronous, real-time web application and robot control service designed specifically for the **Unitree G1 humanoid robot**. 

Operating directly on the robot's onboard compute unit (NVIDIA Jetson) as a `systemd` daemon, it enables zero-terminal, zero-SSH operation from any web browser on a smartphone, tablet, or laptop over local Wi-Fi or mDNS (`http://g1robot.local:8443`).

The system bridges modern web protocols (FastAPI, WebSockets, HTML5/CSS3/ES6, PTY shells) with low-level robotics communications (Unitree SDK2 Python, CycloneDDS, PulseAudio), wrapped with strict fail-closed safety mechanisms designed specifically for bipedal humanoid stability.

---

## 2. System Architecture & Topology

```mermaid
flowchart TD
    subgraph Client [Browser / Mobile Client]
        UI[Dashboard / Terminal / Video UI]
        WSClient[WebSocket Client (Heartbeat & Telemetry)]
    end

    subgraph Server [FastAPI Server (:8443) — main.py]
        AuthMid[Auth & Security Middleware]
        SessionStore[In-Memory Session Store]
        
        subgraph Routers [API & WebSocket Routers]
            SysRouter[routers/system.py]
            CmdRouter[routers/commands.py]
            WSRouter[routers/websocket.py]
            TermRouter[routers/terminal.py]
            VideoRouter[routers/video.py]
            AIRouter[routers/ai.py]
        end

        StateEngine[Interface State Engine (core/state.py)]
    end

    subgraph RobotControl [Robot Management Layer]
        RM[RobotManager (robot_manager.py)]
        Performer[Action Performer (perform_action.py)]
        PulseAudio[PulseAudio / pactl]
    end

    subgraph Hardware [Physical Unitree G1 Robot]
        DDS[CycloneDDS on eth0]
        SDK[unitree_sdk2py (LocoClient, G1ArmActionClient)]
        RC[Wireless RC Remote]
        Speaker[JBL Flip 7 Bluetooth Speaker]
        AIAgent[Gemini Live Agent Subprocess]
    end

    UI <-->|HTTP REST| AuthMid
    WSClient <-->|/ws (500ms Ping / 10Hz Telemetry)| WSRouter
    UI <-->|/ws/terminal (xterm.js PTY)| TermRouter
    UI <-->|/ws/video (Local Video Sync)| VideoRouter

    AuthMid --> SessionStore
    AuthMid --> SysRouter
    AuthMid --> CmdRouter
    CmdRouter -->|Requires ARMED| RM
    WSRouter <--> StateEngine
    SysRouter <--> StateEngine
    SysRouter --> PulseAudio --> Speaker
    AIRouter --> AIAgent
    
    StateEngine <--> RM
    RM --> SDK --> DDS
    RM -.->|20Hz Axis Monitor| RC
```

---

## 3. Core Subsystems & Components

### 3.1 Web Server & Middleware (`main.py`)
- **Framework**: FastAPI + Uvicorn binding to `0.0.0.0:8443`.
- **Application Lifespan**:
  - Initializes `RobotManager` upon boot, resolving the network interface (`eth0` default).
  - Spawns background garbage collection for expired authentication sessions and stale login lockout records every 10 minutes.
  - Automatically executes High-Level Safe Stand upon shutdown or process interruption.
- **Middleware**:
  - `SecurityHeadersMiddleware`: Enforces modern HTTP security headers including Content Security Policy (`default-src 'self'`), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, and restricted permissions policies.
  - `AuthMiddleware`: Raw ASGI middleware enforcing session cookie checks on protected routes while exempting public endpoints (`/login`, `/auth/`, `/static/`, video trigger, and script execution hooks). Passes WebSocket connections through for in-handler authentication.

---

### 3.2 State Machine & Safety System (`core/state.py`, `core/dependencies.py`, `core/config.py`)
- **State Enumeration**:
  - `InterfaceState.LOCKED` *(Default on startup)*: Drops all incoming motion commands.
  - `InterfaceState.ARMED`: Enables dispatch of locomotion, arm actions, and scripts to the SDK.
- **Software E-Stop**:
  - Latches system into `LOCKED` mode immediately.
  - Cancels all active background motion tasks.
  - Triggers High-Level Safe Stand.
  - Broadcasts E-Stop state to all connected WebSocket clients.
  - Requires user interaction via a confirmation modal to clear.
- **`force_lock(reason)` Routine**:
  - Central safety escape hatch called on heartbeat timeouts, client disconnects, E-Stops, or unexpected exceptions.
  - Cancels all scheduled UI tasks, forces the state machine to `LOCKED`, commands the robot into a balanced stand, and pushes a state notification to the frontend.
- **`@requires_armed` Guard**:
  - Endpoint decorator in `core/dependencies.py`.
  - Rejects commands with HTTP 423 Locked if the system is `LOCKED`, E-Stop is engaged, or the physical RC remote override is active.

---

### 3.3 Robot Manager & Hardware Interface (`robot_manager.py`)
- **Unitree SDK2 Integration**:
  - Locomotion: `LocoClient` (sport mode control).
  - Upper Body: `G1ArmActionClient` (predefined arm motions mapped by name).
  - Communication Bus: DDS channel initialized via `ChannelFactoryInitialize(0, network_interface)`.
  - Simulation Fallback: Automatically operates in mock/simulation mode if `unitree_sdk2py` is not importable.
- **High-Level Safe Stand (Anti-Damp Guarantee)**:
  > **Crucial Safety Principle:** The codebase explicitly prohibits damp/limp mode. Damp mode cuts motor torque, causing the humanoid robot to collapse and suffer physical damage. `_safe_stand()` executes:
  > 1. `StopMove()` — Halts active trajectories.
  > 2. `Move(0.0, 0.0, 0.0)` — Explicitly zeros translational and yaw velocities.
  > 3. `Start()` — Restores balanced, upright posture.
- **Physical RC Remote Override**:
  - `_rc_monitor_loop()` continuously polls remote control joystick axes (`lx, ly, rx, ry`) at 20 Hz.
  - If stick deflection exceeds `JOYSTICK_DEADZONE` (0.05), `rc_override_active` is asserted, blocking web commands in favor of physical control.
  - Automatically restores web control 0.5s after sticks return to neutral.
- **Arm Actions**:
  - Supports predefined gestures (`clap`, `high five`, `heart`, `shake hand`, `face wave`, `reject`, `hands up`).
  - Automatically manages completion delays (2s) and sequences `release arm` where appropriate.

---

### 3.4 Synchronized Action Performer (`perform_action.py`)
- Executes combined multi-modal sequences (motion trajectories + synchronized audio).
- **Audio Processing**:
  - Auto-converts any WAV format (sample rate/channels) into 16 kHz 16-bit mono PCM in memory via `audioop`.
  - Streams audio in chunks to firmware audio buffers via `AudioClient.PlayStream`.
- **Parallel Execution**:
  - Spawns audio in an independent background worker thread while executing trajectory frames via `MotionPlayer`.
  - Incorporates precision delays (`audio_delay`) to synchronize sound with specific gestures (e.g., Namaste palms pressing together before the greeting plays).

---

### 3.5 Security & Authentication (`auth.py`, `set_password.py`, `routers/auth.py`)
- **Password Protection**:
  - PBKDF2-SHA256 with 260,000 iterations (OWASP standard) and unique cryptographic salt.
  - Constant-time HMAC comparison prevents timing side-channel attacks.
- **Session Tokens**:
  - 32-byte cryptographically secure random tokens (`secrets.token_hex(32)`).
  - 24-hour sliding TTL (refreshed per request).
  - Cookie attributes: `HttpOnly`, `SameSite=Strict`, `Secure` (when TLS is configured).
- **Anti-Brute-Force Rate Limiting**:
  - Tracks failed login attempts per IP address.
  - Enforces exponential backoff lockout starting at 30s and scaling up to 15 minutes after 5 consecutive failures.
- **CSRF Token Validation**:
  - Form-based login requires matching signed CSRF token stored in a separate cookie.

---

### 3.6 API Routers (`routers/`)

| Router | File | Responsibilities |
|---|---|---|
| **System** | `routers/system.py` | Serves dashboard views (`/`, `/terminal`, `/video`), `/api/status`, arming/locking endpoints, E-Stop trigger/reset, and JBL Flip 7 volume control via PulseAudio (`pactl`). |
| **Commands** | `routers/commands.py` | Handles locomotion and arm posture HTTP commands (`/api/cmd/stand`, `/api/cmd/stop`, `/api/cmd/sit`, `/api/cmd/balance_stand`, `/api/cmd/arm_action`). |
| **WebSocket** | `routers/websocket.py` | Persistent connection at `/ws`: 500 ms heartbeat monitoring (auto-locks after 3 missed pings), 10 Hz telemetry push, and interactive command dispatch. |
| **Terminal** | `routers/terminal.py` | PTY-backed bash shell over `/ws/terminal`. Uses `pty.openpty()` and `loop.add_reader(master_fd)` for instant asynchronous kernel I/O; dynamically handles window resize ioctl. Capped at 2 concurrent sessions. |
| **Video** | `routers/video.py` | Broadcasts `/api/video/trigger` play signals over `/ws/video` to sync browser-local video with robot gestures and audio; controls background sync scripts (`start`, `command`, `terminate`). |
| **AI Session** | `routers/ai.py` | Controls the Gemini Live speech/gesture background agent (`live_api_gestures.py`), supports personality profile selection, automatically clears startup prompts, and streams output logs to the dashboard. |

---

### 3.7 Frontend Architecture (`static/`, `templates/`)
- **Component Breakdown**:
  - `static/js/state.js`: Central reactive state model (`wsConnected`, `interfaceState`, `estopActive`, `rcOverride`, `sdkMode`).
  - `static/js/api.js`: Handles WebSocket lifecycle, exponential reconnect backoff, ping/pong latency measurement, and command serialization.
  - `static/js/controls.js`: DOM event bindings for arming buttons, E-Stop triggers, keyboard shortcuts (`ESC` for emergency stop), action buttons, and volume control.
  - `static/js/ui.js`: DOM rendering updates for state banners, RC override warning banners, telemetry panels, and real-time terminal log viewer.
  - `static/js/app.js`: Application entry point; initializes polling and binds listeners.
- **Templates**:
  - `templates/index.html`: Main control dashboard featuring action grid, AI session controls, telemetry monitor, terminal console, and volume slider.
  - `templates/terminal.html`: Full-screen terminal emulator running `xterm.js` and `xterm-addon-fit`.
  - `templates/video.html`: Local HTML5 video sync player.
  - `templates/login.html`: Responsive, secure login interface.

---

## 4. Networking, Service Management & Deployment

### 4.1 Systemd Daemon (`g1-web.service`)
Configured to start automatically on system boot under the `unitree` user:
- **Working Directory**: `/home/unitree/g1/g1_web`
- **Environment**: Sets `ROBOT_INTERFACE=eth0`, `PYTHONUNBUFFERED=1`, `SERVER_PORT=8443`, CycloneDDS XML configuration path, and PulseAudio native socket paths.
- **Restart Policy**: `Restart=on-failure`, `RestartSec=5s`.

### 4.2 Network Modes & Wi-Fi Hotspot
- **mDNS Resolution**: Configured via `avahi-daemon` to broadcast `g1robot.local` on the local LAN.
- **Standalone Hotspot**:
  - Profile: `G1-Hotspot` (SSID: `G1-Robot`, Password: configured via `HOTSPOT_PASSWORD`, IP: `192.168.50.1`).
  - Managed via `hotspot.sh` (`sudo bash hotspot.sh start|stop|status`) using NetworkManager (`nmcli`).
  - Defaults to manual start to prevent overriding existing Wi-Fi configurations on boot.

---

## 5. File & Directory Map

```
/home/unitree/g1/g1_web/
├── core/
│   ├── config.py           # Network interface, timing constants, port configuration
│   ├── dependencies.py     # Endpoint safety decorators (@requires_armed)
│   ├── state.py            # Global state container, force_lock logic, WS client sets
│   └── templates.py        # Jinja2 template engine configuration
├── routers/
│   ├── ai.py               # Gemini Live speech/gesture session manager
│   ├── auth.py             # Login, logout, CSRF token routes
│   ├── commands.py         # Stand, stop, sit, arm actions REST endpoints
│   ├── system.py           # Dashboard pages, status, arm/lock, volume controls
│   ├── terminal.py         # Web-based PTY bash shell over WebSocket
│   ├── video.py            # Video sync trigger and background script controller
│   └── websocket.py        # Real-time /ws connection (heartbeat, telemetry, commands)
├── static/
│   ├── js/                 # Modular ES6 frontend (app, api, controls, state, ui)
│   ├── vendor/xterm/       # xterm.js library and addon-fit assets
│   ├── manifest.json       # PWA web manifest
│   └── style.css           # Modern SSMS dashboard stylesheet
├── templates/
│   ├── ai.html             # Dedicated AI session template
│   ├── index.html          # Main dashboard template
│   ├── login.html          # Login view
│   ├── terminal.html       # Full-screen terminal view
│   └── video.html          # Video synchronization view
├── auth.py                 # PBKDF2 hashing, session management, rate limiting
├── auth_config.json        # Credential storage (username + hashed password)
├── g1-web.service          # Systemd unit file for autostart
├── hotspot.sh              # Wi-Fi AP start/stop/status management
├── install.sh              # One-shot installation script
├── main.py                 # FastAPI application root & ASGI middleware
├── perform_action.py       # Synchronized motion playback + audio streaming
├── robot_manager.py        # Unitree SDK2 wrapper (LocoClient, G1ArmActionClient)
├── set_password.py         # Interactive CLI credential configuration
├── setup_hotspot.sh        # Wi-Fi hotspot configuration script
└── uninstall.sh            # Service removal script
```

