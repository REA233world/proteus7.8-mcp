r"""Extended V1.0 regression for GUI/primitives.

Run with the project virtual-environment Python.  Every test input is copied
to ./workspace; source projects are never modified. Fixture projects come
from PROTEUS_MCP_TEST_EXPERIMENT / PROTEUS_MCP_TEST_COUNTDOWN (see
tests/README.md); the suite skips when they are not configured.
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
RESULTS = OUTPUT / "v1_extended_results.json"
EXPERIMENT = Path(os.environ["PROTEUS_MCP_TEST_EXPERIMENT"]) if os.environ.get("PROTEUS_MCP_TEST_EXPERIMENT") else None
COUNTDOWN = Path(os.environ["PROTEUS_MCP_TEST_COUNTDOWN"]) if os.environ.get("PROTEUS_MCP_TEST_COUNTDOWN") else None


def payload(result) -> dict:
    if not result.content:
        return {"is_error": result.is_error, "content": []}
    first = result.content[0]
    text = getattr(first, "text", None)
    if text is None:
        return {"is_error": result.is_error, "content": [c.model_dump() for c in result.content]}
    return json.loads(text)


def ok(name: str, data: dict) -> dict:
    if data.get("success") is False or data.get("is_error"):
        raise RuntimeError(f"{name} failed: {json.dumps(data, ensure_ascii=False)[:3000]}")
    return data


async def main() -> None:
    missing = [name for name, path in (("PROTEUS_MCP_TEST_EXPERIMENT", EXPERIMENT),
                                       ("PROTEUS_MCP_TEST_COUNTDOWN", COUNTDOWN))
               if path is None or not path.is_file()]
    if missing:
        print(json.dumps({"skipped": True, "reason": "fixture projects not configured",
                          "missing_env": missing}, ensure_ascii=False))
        return
    WORK.mkdir(parents=True, exist_ok=True)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    exp_copy = WORK / f"experiment1_v1_extended_{stamp}.DSN"
    count_copy = WORK / f"basketball24_v1_extended_{stamp}.DSN"
    shutil.copy2(EXPERIMENT, exp_copy)
    shutil.copy2(COUNTDOWN, count_copy)
    env = os.environ.copy()
    env.update({
        "PROTEUS_MCP_WORKSPACE": str(OUTPUT),
        "PROTEUS_MCP_LOCAL": str(WORK),
        "PYTHONUTF8": "1",
    })
    params = StdioServerParameters(command=str(PYTHON), args=["-X", "utf8", str(RUNNER)],
                                   env=env, cwd=str(SERVER))
    results = {"started_at": datetime.now().isoformat(timespec="seconds"),
               "copies": {"experiment": str(exp_copy), "countdown": str(count_copy)}}
    try:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                results["tools"] = [t.name for t in tools.tools]
                ok("launch_experiment", payload(await session.call_tool(
                    "proteus_launch", {"project_path": str(exp_copy), "timeout": 45})))
                base = ok("inspect_experiment", payload(await session.call_tool(
                    "proteus_inspect_project", {})))
                results["experiment_initial"] = {"summary": base.get("summary"),
                                                 "sdf": base.get("sdf_path")}
                state_read = ok("logicstate_read", payload(await session.call_tool(
                    "proteus_read_property", {"ref": "LOGICSTATE#0005"})))
                results["logicstate_read"] = state_read
                state_write = ok("logicstate_write", payload(await session.call_tool(
                    "set_property_live", {"ref": "LOGICSTATE#0005", "properties": {"STATE": "0"}})))
                results["logicstate_write"] = state_write
                if not state_write.get("verified"):
                    raise RuntimeError("LOGICSTATE write did not verify")
                probe = ok("logicprobe_place", payload(await session.call_tool(
                    "proteus_place", {"device": "LOGICPROBE", "x": -300, "y": 1000})))
                results["logicprobe_place"] = {"ref": probe.get("ref"), "verified": probe.get("verified"),
                                               "summary": probe.get("verification", {}).get("summary")}
                probe_read = ok("logicprobe_read", payload(await session.call_tool(
                    "proteus_read_property", {"ref": probe.get("ref", "")})))
                results["logicprobe_read"] = probe_read
                analyzer = ok("logic_analyzer_place", payload(await session.call_tool(
                    "proteus_place", {"device": "LOGIC ANALYSER", "x": 1000, "y": 1000})))
                results["logic_analyzer_place"] = analyzer

                ok("launch_countdown", payload(await session.call_tool(
                    "proteus_launch", {"project_path": str(count_copy), "timeout": 45})))
                clock = ok("dclock_place", payload(await session.call_tool(
                    "proteus_place", {"device": "DCLOCK", "x": -3500, "y": -1000, "ref": "CLOCK"})))
                results["dclock_place"] = clock
                # Attach the generator before using the GUI property dialog:
                # this preserves the writable one-wire slot in Proteus 7.8.
                clock_wire = ok("dclock_wire", payload(await session.call_tool(
                    "proteus_wire", {"points": [[-3500, -1000], [-2400, 900]]})))
                results["dclock_wire"] = clock_wire
                if not clock_wire.get("verification", {}).get("generator_wire", {}).get("verified"):
                    raise RuntimeError("DCLOCK wire-slot verification failed")
                clock_read = ok("dclock_read", payload(await session.call_tool(
                    "proteus_read_property", {"ref": "CLOCK"})))
                results["dclock_read"] = clock_read
                clock_write = ok("dclock_write", payload(await session.call_tool(
                    "set_property_live", {"ref": "CLOCK", "properties": {"PERIOD": "2m"}})))
                results["dclock_write"] = clock_write
                if not clock_write.get("verified"):
                    raise RuntimeError("DCLOCK property write did not verify")
                wire_label = ok("existing_wire_label", payload(await session.call_tool(
                    "proteus_label", {"target": "350,2400", "name": "EXT_NET"})))
                results["existing_wire_label"] = wire_label
                final = ok("inspect_countdown_final", payload(await session.call_tool(
                    "proteus_inspect_project", {})))
                results["countdown_final"] = {"summary": final.get("summary"),
                                              "ext_net": [n for n in final.get("nets", []) if n.get("net") == "EXT_NET"],
                                              "sdf": final.get("sdf_path")}
                if not results["countdown_final"]["ext_net"]:
                    raise RuntimeError("EXT_NET missing from SDF")
                results["success"] = True
    except Exception as exc:
        results["success"] = False
        results["error"] = {"type": type(exc).__name__, "message": str(exc)}
        raise
    finally:
        results["finished_at"] = datetime.now().isoformat(timespec="seconds")
        RESULTS.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"success": results.get("success", False), "results": str(RESULTS),
                          "error": results.get("error")}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
