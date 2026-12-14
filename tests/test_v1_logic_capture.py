r"""V1.0 Logic Analyser real-trigger and waveform capture regression.

Fixture: PROTEUS_MCP_TEST_AVR_DIR (see tests/README.md); skips when unset.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER = Path(__file__).resolve().parent.parent
PYTHON = Path(os.environ.get("PROTEUS_MCP_PYTHON", sys.executable))
RUNNER = SERVER / "run_local_server.py"
WORK = Path(os.environ.get("PROTEUS_MCP_LOCAL", SERVER / "workspace"))
OUTPUT = Path(os.environ.get("PROTEUS_MCP_WORKSPACE", SERVER / "output"))
SOURCE_DIR = Path(os.environ["PROTEUS_MCP_TEST_AVR_DIR"]) if os.environ.get("PROTEUS_MCP_TEST_AVR_DIR") else None
RESULTS = OUTPUT / "v1_logic_capture_results.json"


def payload(result) -> dict:
    return json.loads(result.content[0].text) if result.content else {"is_error": result.is_error}


def ok(name: str, data: dict) -> dict:
    if data.get("success") is False or data.get("is_error"):
        raise RuntimeError(f"{name} failed: {json.dumps(data, ensure_ascii=False)[:4000]}")
    return data


def prepare_project(stamp: str) -> tuple[Path, Path]:
    target = WORK / f"v1_logic_capture_{stamp}"
    debug = target / "Debug"
    debug.mkdir(parents=True, exist_ok=False)
    for name in ("AVR with ADC0808.DSN", "AVR with ADC0808.PWI",
                 "AVR with ADC0808.vsmp", "ADC0808.c"):
        shutil.copy2(SOURCE_DIR / name, target / name)
    for name in ("Debug.elf", "Debug.hex", "Debug.eep"):
        shutil.copy2(SOURCE_DIR / "Debug" / name, debug / name)
    shutil.copy2(debug / "Debug.elf", debug / "Debug.axf")
    project = target / "AVR with ADC0808.DSN"
    backup = target / "AVR with ADC0808.offline.bak"
    shutil.copy2(project, backup)
    return project, backup


async def main() -> None:
    if SOURCE_DIR is None or not SOURCE_DIR.is_dir():
        print(json.dumps({"skipped": True, "reason": "AVR fixture directory not configured",
                          "missing_env": ["PROTEUS_MCP_TEST_AVR_DIR"]}, ensure_ascii=False))
        return
    WORK.mkdir(parents=True, exist_ok=True)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    project, backup = prepare_project(stamp)
    env = os.environ.copy()
    env.update({"PROTEUS_MCP_WORKSPACE": str(OUTPUT), "PROTEUS_MCP_LOCAL": str(WORK),
                "PYTHONUTF8": "1"})
    params = StdioServerParameters(command=str(PYTHON), args=["-X", "utf8", str(RUNNER)],
                                   env=env, cwd=str(SERVER))
    result = {
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "project": str(project),
        "backup": str(backup),
    }
    try:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = [t.name for t in (await session.list_tools()).tools]
                result["tools"] = tools
                if "proteus_logic_capture" not in tools:
                    raise RuntimeError("proteus_logic_capture is not registered")

                launched = ok("launch", payload(await session.call_tool(
                    "proteus_launch", {"project_path": str(project), "timeout": 60})))
                started = ok("sim_start", payload(await session.call_tool(
                    "proteus_start_sim", {})))
                if started.get("simulation") != "running" or not started.get("verified"):
                    raise RuntimeError(f"simulation did not reach running: {started}")

                inspected = ok("inspect", payload(await session.call_tool(
                    "proteus_inspect_project", {"project_path": str(project)})))
                analyser = next((c for c in inspected.get("components", [])
                                 if c.get("device", "").upper() == "$ILOGIC ANALYSER"), None)
                if not analyser or len(analyser.get("pins", {})) != 48:
                    raise RuntimeError(f"SDF missing LOGIC ANALYSER/48 pins: {analyser}")
                if analyser.get("pins", {}).get("A0") != "CLK":
                    raise RuntimeError(f"unexpected A0 connection: {analyser.get('pins')}")

                captured = ok("logic_capture", payload(await session.call_tool(
                    "proteus_logic_capture", {
                        "timeout": 20.0,
                        "capture_seconds": 0.5,
                        "resolution": "0.5n",
                        "triggers": {"A0": "rising"},
                    })))
                cap = captured.get("capture", {})
                if not captured.get("verified") or not cap.get("waveform_visible"):
                    raise RuntimeError(f"waveform not verified: {captured}")
                if not cap.get("transition_verified"):
                    raise RuntimeError(f"capture button transition was not observed: {cap}")
                if int(cap.get("trace_pixels", 0)) < 300:
                    raise RuntimeError(f"too few bright trace pixels: {cap}")
                if cap.get("trigger_readback", {}).get("A0") != 2:
                    raise RuntimeError(f"A0 trigger readback mismatch: {cap}")
                if int(captured.get("instrument", {}).get("pin_count", 0)) != 48:
                    raise RuntimeError(f"instrument pin count mismatch: {captured.get('instrument')}")

                final_status = payload(await session.call_tool("proteus_status", {}))
                if final_status.get("success") is False or final_status.get("simulation") != "paused":
                    raise RuntimeError(f"unexpected final simulation state: {final_status}")

                result.update({
                    "success": True,
                    "launch": {k: launched.get(k) for k in ("pid", "title", "project", "loaded")},
                    "sim_start": started,
                    "inspect": {
                        "sdf_path": inspected.get("sdf_path"),
                        "instrument_ref": analyser.get("raw_ref"),
                        "pin_count": len(analyser.get("pins", {})),
                        "A0": analyser.get("pins", {}).get("A0"),
                    },
                    "capture": {
                        "sdf_path": captured.get("sdf_path"),
                        "triggers": captured.get("triggers"),
                        "completed": cap.get("completed"),
                        "transition_verified": cap.get("transition_verified"),
                        "seen_armed": cap.get("seen_armed"),
                        "seen_green": cap.get("seen_green"),
                        "capture_internal_timeline": cap.get("capture_internal_timeline"),
                        "waveform_visible": cap.get("waveform_visible"),
                        "trace_pixels": cap.get("trace_pixels"),
                        "changed_pixels": cap.get("changed_pixels"),
                        "screenshot": cap.get("screenshot"),
                        "baseline_screenshot": cap.get("baseline_screenshot"),
                        "simulation": cap.get("simulation"),
                    },
                    "final_status": final_status,
                })
    except Exception as exc:
        result["success"] = False
        result["error"] = {"type": type(exc).__name__, "message": str(exc)}
        raise
    finally:
        result["finished_at"] = datetime.now().isoformat(timespec="seconds")
        RESULTS.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"success": result.get("success", False), "results": str(RESULTS),
                          "capture": result.get("capture"), "error": result.get("error")},
                         ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
