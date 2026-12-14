r"""V1 LOGIC ANALYSER placement and native SDF regression.

Fixture: PROTEUS_MCP_TEST_EXPERIMENT (see tests/README.md); skips when unset.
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
RESULTS = OUTPUT / "v1_logic_analyser_results.json"
SOURCE = Path(os.environ["PROTEUS_MCP_TEST_EXPERIMENT"]) if os.environ.get("PROTEUS_MCP_TEST_EXPERIMENT") else None


def payload(result) -> dict:
    return json.loads(result.content[0].text) if result.content else {"is_error": result.is_error}


def ok(name: str, data: dict) -> dict:
    if data.get("success") is False or data.get("is_error"):
        raise RuntimeError(f"{name} failed: {json.dumps(data, ensure_ascii=False)[:3000]}")
    return data


async def main() -> None:
    if SOURCE is None or not SOURCE.is_file():
        print(json.dumps({"skipped": True, "reason": "fixture project not configured",
                          "missing_env": ["PROTEUS_MCP_TEST_EXPERIMENT"]}, ensure_ascii=False))
        return
    WORK.mkdir(parents=True, exist_ok=True)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    project = WORK / f"experiment1_logic_analyser_{stamp}.DSN"
    shutil.copy2(SOURCE, project)
    env = os.environ.copy()
    env.update({"PROTEUS_MCP_WORKSPACE": str(OUTPUT), "PROTEUS_MCP_LOCAL": str(WORK),
                "PYTHONUTF8": "1"})
    params = StdioServerParameters(command=str(PYTHON), args=["-X", "utf8", str(RUNNER)],
                                   env=env, cwd=str(SERVER))
    result = {"started_at": datetime.now().isoformat(timespec="seconds"), "project": str(project)}
    try:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = [t.name for t in (await session.list_tools()).tools]
                result["tools"] = tools
                if "proteus_logic_capture" not in tools:
                    raise RuntimeError("proteus_logic_capture is not registered")
                ok("launch", payload(await session.call_tool(
                    "proteus_launch", {"project_path": str(project), "timeout": 45})))
                placed = ok("place_logic_analyser", payload(await session.call_tool(
                    "proteus_place", {"device": "LOGIC ANALYSER", "x": 1000, "y": 1000})))
                instrument = placed.get("verification", {}).get("instrument", {})
                if int(instrument.get("pin_count", 0)) != 48:
                    raise RuntimeError(f"unexpected LOGIC ANALYSER pin count: {instrument}")
                inspected = ok("inspect", payload(await session.call_tool(
                    "proteus_inspect_project", {"project_path": str(project)})))
                comps = [c for c in inspected.get("components", [])
                         if c.get("device", "").upper() == "$ILOGIC ANALYSER"]
                if not comps or len(comps[0].get("pins", {})) != 48:
                    raise RuntimeError(f"SDF missing LOGIC ANALYSER pins: {comps}")
                shot = ok("screenshot", payload(await session.call_tool(
                    "proteus_screenshot", {"target": "main",
                    "output_path": str(OUTPUT / f"logic_analyser_{stamp}.png")})))
                result.update({"place": placed, "inspect": {"sdf_path": inspected.get("sdf_path"),
                              "instrument": comps[0]}, "screenshot": shot, "success": True})
    except Exception as exc:
        result["success"] = False
        result["error"] = {"type": type(exc).__name__, "message": str(exc)}
        raise
    finally:
        result["finished_at"] = datetime.now().isoformat(timespec="seconds")
        RESULTS.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"success": result.get("success", False), "results": str(RESULTS),
                          "error": result.get("error")}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
