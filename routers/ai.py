import asyncio
import logging
import os
import sys
from fastapi import APIRouter
from pydantic import BaseModel

from core.state import broadcast
from core.config import NETWORK_INTERFACE

log = logging.getLogger("routers.ai")
router = APIRouter()

active_ai_script = None
_log_task = None

class AIStartReq(BaseModel):
    profile: str = "default"

async def _log_reader(process):
    try:
        while True:
            line = await process.stdout.readline()
            if not line:
                break
            msg = line.decode('utf-8', errors='replace').strip()
            if msg:
                level = "info"
                lower_msg = msg.lower()
                if "error" in lower_msg or "failed" in lower_msg:
                    level = "err"
                elif "warning" in lower_msg or "warn" in lower_msg:
                    level = "warn"
                elif "connected" in lower_msg or "ready" in lower_msg or "loaded:" in lower_msg:
                    level = "ok"
                await broadcast({"type": "terminal_log", "msg": msg, "level": level})

        ret = await process.wait()
        log.info("AI script process exited with code %s", ret)
        exit_level = "ok" if ret == 0 else "warn"
        await broadcast({
            "type": "terminal_log", 
            "msg": f"AI Session process finished (exit code {ret})", 
            "level": exit_level
        })
    except asyncio.CancelledError:
        pass
    except Exception as e:
        log.error(f"Error reading AI logs: {e}")

@router.post("/api/ai/start")
async def start_ai_script(req: AIStartReq):
    global active_ai_script, _log_task
    if active_ai_script and active_ai_script.returncode is None:
        return {"error": "AI script is already running."}
        
    cwd = "/home/unitree/g1/g1_speech/speech"
    profile_dir = os.path.join(cwd, "profiles", req.profile)
    if not os.path.isdir(profile_dir):
        return {"error": f"Profile '{req.profile}' not found in {cwd}/profiles"}
        
    try:
        uid = os.getuid()
        runtime_dir = f"/run/user/{uid}" if os.path.exists(f"/run/user/{uid}") else "/run/user/1000"
        pulse_server = f"unix:{runtime_dir}/pulse/native"

        env = dict(
            os.environ,
            PYTHONUNBUFFERED="1",
            XDG_RUNTIME_DIR=runtime_dir,
            PULSE_SERVER=pulse_server,
        )

        if "CYCLONEDDS_URI" not in env:
            cyclonedds_xml = "/home/unitree/cyclonedds_ws/cyclonedds.xml"
            if os.path.exists(cyclonedds_xml):
                env["CYCLONEDDS_URI"] = cyclonedds_xml

        if not env.get("GEMINI_API_KEY"):
            from core.config import load_dotenv
            load_dotenv()
            if os.environ.get("GEMINI_API_KEY"):
                env["GEMINI_API_KEY"] = os.environ["GEMINI_API_KEY"]

        net_iface = NETWORK_INTERFACE or "eth0"

        active_ai_script = await asyncio.create_subprocess_exec(
            sys.executable, 
            "live_api_gestures.py", 
            net_iface,
            "--profile", f"profiles/{req.profile}",
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT
        )
        
        # Automatically press Enter for the safety prompt
        try:
            active_ai_script.stdin.write(b"\n")
            await active_ai_script.stdin.drain()
        except Exception as e:
            log.warning(f"Could not bypass safety prompt (process may have crashed): {e}")
        
        _log_task = asyncio.create_task(_log_reader(active_ai_script))
        
        log.info("Started AI script subprocess (PID %d) with profile %s.", active_ai_script.pid, req.profile)
        await broadcast({"type": "terminal_log", "msg": f"Started AI Session (Profile: {req.profile})", "level": "cmd"})
        return {"ok": True, "pid": active_ai_script.pid}
    except Exception as e:
        log.error("Failed to start AI script: %s", e)
        return {"error": str(e)}

@router.post("/api/ai/stop")
async def stop_ai_script():
    global active_ai_script, _log_task
    if not active_ai_script or active_ai_script.returncode is not None:
        return {"ok": True, "msg": "Script was not running."}
        
    try:
        active_ai_script.terminate()
        try:
            await asyncio.wait_for(active_ai_script.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            active_ai_script.kill()
            await active_ai_script.wait()
            
        if _log_task and not _log_task.done():
            _log_task.cancel()
            
        log.info("Terminated AI script subprocess.")
        await broadcast({"type": "terminal_log", "msg": "Terminated AI Session", "level": "warn"})
        return {"ok": True}
    except Exception as e:
        log.error("Failed to terminate AI script: %s", e)
        return {"error": str(e)}

@router.get("/api/ai/status")
async def get_ai_status():
    global active_ai_script
    is_running = active_ai_script is not None and active_ai_script.returncode is None
    return {"running": is_running}
