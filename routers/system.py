import logging
import asyncio
import os
import subprocess
import traceback
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import HTMLResponse

from core.state import (
    robot, get_iface, set_iface, get_estop, set_estop, 
    InterfaceState, broadcast, force_lock, active_ws_clients, cancel_active_tasks
)
from core.templates import templates

log = logging.getLogger("routers.system")
router = APIRouter()

@router.get("/", response_class=HTMLResponse)
async def root(request: Request):
    """Serve the main dashboard UI."""
    profiles_dir = "/home/unitree/g1/g1_speech/speech/profiles"
    try:
        profiles = [d for d in os.listdir(profiles_dir) if os.path.isdir(os.path.join(profiles_dir, d))]
    except Exception as e:
        log.error(f"Failed to list profiles: {e}")
        profiles = ["default"]

    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "request": request,
            "initial_state": get_iface().value,
            "sdk_mode": robot._sdk_mode,
            "profiles": sorted(profiles),
        },
    )

@router.get("/terminal", response_class=HTMLResponse)
async def terminal_page(request: Request):
    """Serve the web terminal UI."""
    return templates.TemplateResponse(
        request=request,
        name="terminal.html",
        context={
            "request": request,
            "initial_state": get_iface().value,
        },
    )

@router.get("/video", response_class=HTMLResponse)
async def video_page(request: Request):
    """Serve the video-sync player UI."""
    return templates.TemplateResponse(
        request=request,
        name="video.html",
        context={
            "request": request,
            "initial_state": get_iface().value,
        },
    )

@router.get("/api/status")
async def api_status():
    """Return current system status."""
    return {
        "interface_state": get_iface().value,
        "estop_active": get_estop(),
        "rc_override": robot.rc_override_active,
        "sdk_mode": robot._sdk_mode,
        "clients_connected": len(active_ws_clients),
        "telemetry": robot.get_telemetry(),
    }

@router.post("/api/arm")
async def arm_interface():
    """Switch interface to ARMED state (accepts action commands)."""
    if get_estop():
        raise HTTPException(
            status_code=423,
            detail="Cannot arm: E-Stop is active. Reset E-Stop first.",
        )

    set_iface(InterfaceState.ARMED)
    log.info("Interface ARMED.")
    await broadcast({"type": "state_change", "state": "ARMED", "reason": "user"})
    return {"ok": True, "state": "ARMED"}

@router.post("/api/lock")
async def lock_interface():
    """Switch interface to LOCKED state (drops all action commands)."""
    set_iface(InterfaceState.LOCKED)
    await cancel_active_tasks(reason="user_lock")
    await robot.cmd_stop_move()
    log.info("Interface LOCKED by user.")
    await broadcast({"type": "state_change", "state": "LOCKED", "reason": "user"})
    return {"ok": True, "state": "LOCKED"}

@router.post("/api/estop")
async def api_estop():
    """
    SOFTWARE E-STOP (Priority 1).
    Cancels all tasks, locks interface, issues High-Level Safe Stand.
    """
    set_estop(True)
    log.critical("!!! SOFTWARE E-STOP TRIGGERED !!!")
    await force_lock(reason="E-STOP")
    result = await robot.estop()
    await broadcast({"type": "estop", "active": True, "message": "E-STOP ACTIVE"})
    return result

@router.post("/api/estop/reset")
async def api_estop_reset():
    """Reset E-Stop (returns to LOCKED state – user must re-arm)."""
    set_estop(False)
    log.info("E-Stop reset. Interface remains LOCKED.")
    await broadcast({"type": "estop", "active": False, "message": "E-Stop cleared. Re-arm to continue."})
    return {"ok": True, "estop_active": False, "state": "LOCKED"}

# Cache UID + pactl env once at module load time — immutable for the process lifetime
_UID = os.getuid()
_PACTL_ENV = {**os.environ, "XDG_RUNTIME_DIR": f"/run/user/{_UID}", "PULSE_SERVER": f"unix:/run/user/{_UID}/pulse/native"}

@router.post("/api/volume")
async def api_volume(request: Request):
    """Adjust the volume of the connected JBL Flip 7 speaker."""
    try:
        body = await request.json()
        volume = body.get("volume")
        if volume is None:
            raise HTTPException(status_code=400, detail="Missing volume")

        web_volume = max(0, min(100, int(volume)))

        # List sinks — this will throw CalledProcessError if PulseAudio isn't running
        try:
            sinks_proc = await asyncio.to_thread(
                subprocess.run, ["pactl", "list", "sinks", "short"],
                capture_output=True, text=True, check=True, env=_PACTL_ENV
            )
        except subprocess.CalledProcessError:
            raise HTTPException(status_code=503, detail="Audio system unavailable (PulseAudio not running)")

        # Find the JBL sink by device name (hardware ID, not user label — stable)
        sink_name = None
        for line in sinks_proc.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and "Harman_JBL_Flip_7" in parts[1]:
                sink_name = parts[1]
                break

        if not sink_name:
            log.warning(f"JBL Flip 7 not found in sinks: {sinks_proc.stdout.strip()!r}")
            raise HTTPException(status_code=404, detail="JBL speaker not connected")

        # Set the volume
        await asyncio.to_thread(
            subprocess.run, ["pactl", "set-sink-volume", sink_name, f"{web_volume}%"],
            check=True, env=_PACTL_ENV
        )

        log.info(f"Volume set to {web_volume}%")
        return {"ok": True, "volume": web_volume}

    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        log.error(f"Failed to set volume: {e}")
        raise HTTPException(status_code=500, detail="Failed to set volume")
