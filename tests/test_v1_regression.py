r"""V1.0 regression through the real MCP stdio server.

Run with the project virtual-environment Python. The script only writes
workspace copies under ./workspace and evidence under ./output (override
with PROTEUS_MCP_LOCAL / PROTEUS_MCP_WORKSPACE). Fixture projects come from
PROTEUS_MCP_TEST_EXPERIMENT / PROTEUS_MCP_TEST_COUNTDOWN; see tests/README.md.
The suite skips when the fixtures are not configured.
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
RESULTS = OUTPUT / "v1_regression_results.json"
EXPERIMENT_SOURCE = Path(os.environ["PROTEUS_MCP_TEST_EXPERIMENT"]) if os.environ.get("PROTEUS_MCP_TEST_EXPERIMENT") else None
COUNTDOWN_SOURCE = Path(os.environ["PROTEUS_MCP_TEST_COUNTDOWN"]) if os.environ.get("PROTEUS_MCP_TEST_COUNTDOWN") else None


def payload(result) -> dict:
    if not result.content:
        return {"is_error": result.is_error, "content": []}
    first = result.content[0]
    text = getattr(first, "text", None)
    if text is None:
        return {"is_error": result.is_error, "content": [c.model_dump() for c in result.content]}
    return json.loads(text)


def require_ok(name: str, data: dict) -> dict:
    if data.get("success") is False or data.get("is_error"):
        raise RuntimeError(f"{name} failed: {json.dumps(data, ensure_ascii=False)[:2000]}")
    return data


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


async def main() -> None:
    missing = [name for name, path in (("PROTEUS_MCP_TEST_EXPERIMENT", EXPERIMENT_SOURCE),
                                       ("PROTEUS_MCP_TEST_COUNTDOWN", COUNTDOWN_SOURCE))
               if path is None or not path.is_file()]
    if missing:
        print(json.dumps({"skipped": True, "reason": "fixture projects not configured",
                          "missing_env": missing}, ensure_ascii=False))
        return
    WORK.mkdir(parents=True, exist_ok=True)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    ts = stamp()
    experiment_copy = WORK / f"experiment1_v1_regression_{ts}.DSN"
    countdown_copy = WORK / f"basketball24_v1_regression_{ts}.DSN"
    shutil.copy2(EXPERIMENT_SOURCE, experiment_copy)
    shutil.copy2(COUNTDOWN_SOURCE, countdown_copy)

    env = os.environ.copy()
    env.update({
        "PROTEUS_MCP_WORKSPACE": str(OUTPUT),
        "PROTEUS_MCP_LOCAL": str(WORK),
        "PYTHONUTF8": "1",
    })
    params = StdioServerParameters(
        command=str(PYTHON),
        args=["-X", "utf8", str(RUNNER)],
        env=env,
        cwd=str(SERVER),
    )
    results: dict = {
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "sources": {
            "experiment": str(EXPERIMENT_SOURCE),
            "countdown": str(COUNTDOWN_SOURCE),
        },
        "copies": {
            "experiment": str(experiment_copy),
            "countdown": str(countdown_copy),
        },
    }
    try:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                tools = await session.list_tools()
                results["server"] = init.server_info.model_dump()
                results["tools"] = [tool.name for tool in tools.tools]
                require_ok("status", payload(await session.call_tool("proteus_status", {})))

                launched = require_ok(
                    "launch_experiment",
                    payload(await session.call_tool("proteus_launch", {"project_path": str(experiment_copy)})),
                )
                results["experiment_launch"] = launched
                inspected = require_ok(
                    "inspect_experiment",
                    payload(await session.call_tool("proteus_inspect_project", {})),
                )
                results["experiment_inspect"] = {
                    "project": inspected.get("project"),
                    "summary": inspected.get("summary"),
                    "unconnected_pins": inspected.get("unconnected_pins"),
                    "verified": inspected.get("verified"),
                    "sdf_path": inspected.get("sdf_path"),
                }
                if inspected.get("summary", {}).get("components") != 4:
                    raise RuntimeError(f"unexpected experiment component count: {inspected.get('summary')}")

                prop = require_ok(
                    "property_read",
                    payload(await session.call_tool("proteus_read_property", {"ref": "U1:A"})),
                )
                results["property_read"] = prop
                prop_write = require_ok(
                    "property_write",
                    payload(await session.call_tool(
                        "set_property_live",
                        {"ref": "U1:A", "properties": {"VALUE": "74LS00"}},
                    )),
                )
                results["property_write"] = prop_write
                if not prop_write.get("verified"):
                    raise RuntimeError("property write did not verify")

                for action, tool_name in (("start", "proteus_start_sim"), ("pause", "proteus_pause_sim"), ("stop", "proteus_stop_sim")):
                    sim = require_ok(tool_name, payload(await session.call_tool(tool_name, {})))
                    results[f"sim_{action}"] = sim
                    if not sim.get("verified"):
                        raise RuntimeError(f"sim {action} did not verify")

                shot = require_ok(
                    "screenshot",
                    payload(await session.call_tool("proteus_screenshot", {"target": "main"})),
                )
                results["experiment_screenshot"] = shot

                launched2 = require_ok(
                    "launch_countdown",
                    payload(await session.call_tool("proteus_launch", {"project_path": str(countdown_copy)})),
                )
                results["countdown_launch"] = launched2
                base = require_ok(
                    "inspect_countdown_base",
                    payload(await session.call_tool("proteus_inspect_project", {})),
                )
                results["countdown_base"] = {
                    "summary": base.get("summary"),
                    "sdf_path": base.get("sdf_path"),
                }

                built = require_ok(
                    "build_countdown",
                    payload(await session.call_tool(
                        "proteus_build",
                        {
                            "parts": [
                                {"device": "RES", "x": 3500, "y": -2800, "ref": "R8", "value": "1k"}
                            ],
                            "wires": [["R8.1", "R8.2"]],
                            "labels": [{"target": "R8.1", "name": "A0"}],
                        },
                    )),
                )
                results["countdown_build"] = built
                final = require_ok(
                    "inspect_countdown_final",
                    payload(await session.call_tool("proteus_inspect_project", {})),
                )
                results["countdown_final"] = {
                    "summary": final.get("summary"),
                    "sdf_path": final.get("sdf_path"),
                    "unconnected_pins": final.get("unconnected_pins"),
                }
                r8 = next((p for p in final.get("components", []) if p.get("ref") == "R8"), None)
                if not r8 or set(r8.get("pins", {}).values()) != {"A0"}:
                    raise RuntimeError(f"R8 validation failed: {r8}")
                if not any(n.get("net") == "A0" for n in final.get("nets", [])):
                    raise RuntimeError("A0 net missing from final SDF")
                shot2 = require_ok(
                    "countdown_screenshot",
                    payload(await session.call_tool("proteus_screenshot", {"target": "main"})),
                )
                results["countdown_screenshot"] = shot2
                results["success"] = True
    except Exception as exc:
        results["success"] = False
        results["error"] = {"type": type(exc).__name__, "message": str(exc)}
        raise
    finally:
        results["finished_at"] = datetime.now().isoformat(timespec="seconds")
        RESULTS.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({
            "success": results.get("success", False),
            "results": str(RESULTS),
            "error": results.get("error"),
        }, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
