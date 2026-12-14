"""Proteus 7.8 MCP server for digital-circuit experiments."""
from __future__ import annotations

from functools import wraps

from . import local_core
from mcp.server.mcpserver import MCPServer

def _safe_tool(stage: str):
    """Return structured JSON for every tool failure instead of leaking MCP exceptions."""
    def decorate(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            try:
                result = fn(*args, **kwargs)
                if isinstance(result, dict):
                    result.setdefault("success", True)
                return result
            except Exception as exc:
                main = local_core.find_main()
                project = ""
                try:
                    project = local_core.current_project(main) if main else ""
                except Exception:
                    project = ""
                return local_core.failure_payload(stage, exc, project)
        return wrapped
    return decorate

mcp = MCPServer(
    "proteus",
    version="1.0.0",
    instructions=(
        "Proteus 7.8 digital-circuit assistant. Always verify live state before claiming success. "
        "Use proteus_inspect_project to obtain the native SDF netlist from Proteus itself. "
        "Use set_property_live with a component reference and verify its read-back. " 
        "Write tools accept project_path as the final delivery file and return requested_path/actual_path. "
        "Every mutation is verified by reopening the project and compiling a native SDF."
    ),
)


@mcp.tool()
@_safe_tool("status")
def proteus_status() -> dict:
    """检查 Proteus 是否运行，并返回当前工程、仿真状态和目标 ISIS 可执行文件。"""
    return local_core.status()


@mcp.tool()
@_safe_tool("open")
def proteus_launch(project_path: str = "", timeout: float = 30.0) -> dict:
    """启动 Proteus 7.8；如提供 project_path（.DSN），则加载该工程。"""
    return local_core.launch(project_path=project_path, timeout=timeout)


@mcp.tool()
@_safe_tool("inspect")
def proteus_inspect_project(project_path: str = "") -> dict:
    """用 Proteus 原生网表编译器读取工程，返回器件、参数、引脚和真实网络连接。"""
    return local_core.inspect_project(project_path=project_path)


@mcp.tool()
@_safe_tool("sim_start")
def proteus_start_sim() -> dict:
    """开始仿真；若当前处于暂停态则继续执行。"""
    return local_core.start_sim()


@mcp.tool()
@_safe_tool("sim_pause")
def proteus_pause_sim() -> dict:
    """暂停当前 Proteus 数字仿真。"""
    return local_core.pause_sim()


@mcp.tool()
@_safe_tool("sim_stop")
def proteus_stop_sim() -> dict:
    """停止当前 Proteus 数字仿真。"""
    return local_core.stop_sim()


@mcp.tool()
@_safe_tool("property_write")
def set_property_live(ref: str, properties: dict | None = None, project_path: str = "") -> dict:
    """按位号修改运行中工程的元件属性，并重新打开属性对话框回读校验。

    properties 示例：{"VALUE":"74LS00"}、{"STATE":"0"}、{"FREQUENCY":"1k"}。
    不传 properties 时只读取当前属性。
    """
    return local_core.set_property_live(ref=ref, properties=properties, project_path=project_path)


@mcp.tool()
@_safe_tool("property_read")
def proteus_read_property(ref: str, project_path: str = "") -> dict:
    """读取一个元件的当前属性；等价于 set_property_live(ref, {})。"""
    return local_core.set_property_live(ref=ref, properties={}, project_path=project_path)


@mcp.tool()
@_safe_tool("samples")
def proteus_list_samples(query: str = "", limit: int = 100) -> dict:
    """检索本机 Proteus 自带 .DSN 示例，可按名称或分类过滤。"""
    return local_core.list_samples(query=query, limit=limit)


@mcp.tool()
@_safe_tool("parts")
def proteus_parts() -> dict:
    """读取当前工程的完整器件、位号、坐标、引脚和参数。"""
    return local_core.parts_report()

@mcp.tool()
@_safe_tool("pick")
def proteus_pick(device: str, project_path: str = "") -> dict:
    """通过真实 Pick Devices / UIA 精确选择器件，并等待 DEVICES 面板出现完全同名项。"""
    return local_core.pick_device(device, project_path=project_path)


@mcp.tool()
@_safe_tool("remove")
def proteus_remove(ref: str, project_path: str = "") -> dict:
    """按完整位号删除单个单元（如 U1:A），并用重开后的原生 SDF 校验器件计数。"""
    return local_core.remove_component(ref, project_path=project_path)


@mcp.tool()
@_safe_tool("place")
def proteus_place(device: str, x: int, y: int, rotation: int = 0, mirror: str = "", ref: str = "", value: str = "", project_path: str = "") -> dict:
    """在指定 thou 坐标放置普通器件；可选位号、参数、旋转和镜像。"""
    return local_core.place_component(device, x, y, rotation, mirror, ref, value, project_path=project_path)


@mcp.tool()
@_safe_tool("wire")
def proteus_wire(points: list, project_path: str = "") -> dict:
    """连接引脚或坐标；points 可写 ["U3.Q0", "U4.D0"]，也可写 [[x,y], ...]。"""
    return local_core.wire_points(points, project_path=project_path)


@mcp.tool()
@_safe_tool("label")
def proteus_label(target: str, name: str, length: int = 200, project_path: str = "") -> dict:
    """在引脚上生成一段短线并添加网络标号。"""
    return local_core.label_pin(target, name, length, project_path=project_path)


@mcp.tool()
@_safe_tool("build")
def proteus_build(parts: list | None = None, wires: list | None = None, labels: list | None = None, project_path: str = "") -> dict:
    """批量放置器件、连接导线和添加标号；逐器件处理并使用重开后的原生 SDF 校验结果。"""
    return local_core.build_circuit(parts, wires, labels, project_path=project_path)

@mcp.tool()
@_safe_tool("screenshot")
def proteus_screenshot(target: str = "main", output_path: str = "") -> dict:
    """截取 Proteus 主窗口或指定标题的子窗口，默认保存到 PROTEUS_MCP_WORKSPACE/output。"""
    return local_core.screenshot(target=target, output_path=output_path)


@mcp.tool()
@_safe_tool("logic_capture")
def proteus_logic_capture(timeout: float = 20.0, capture_seconds: float = 2.0,
                          resolution: str = "0.5n", triggers: dict | None = None,
                          trigger_channel: int = 0, trigger_mode: str = "rising") -> dict:
    """采集真实逻辑分析仪波形，并用原生 SDF 验证仪器实例和通道引脚。

    triggers 示例：{"A0":"rising", "A1":"high"}。触发器模式支持
    any、low、rising、high、falling；未提供 triggers 时使用
    trigger_channel/trigger_mode，默认 A0 上升沿。
    """
    return local_core.logic_capture(timeout=timeout, capture_seconds=capture_seconds,
                                    resolution=resolution, triggers=triggers,
                                    trigger_channel=trigger_channel,
                                    trigger_mode=trigger_mode)


@mcp.tool()
@_safe_tool("sim")
def proteus_sim(action: str) -> dict:
    """统一仿真控制：start / pause / stop。"""
    return local_core.sim_control(action)


@mcp.tool()
@_safe_tool("open")
def proteus_open(project_path: str) -> dict:
    """proteus_launch 的别名，用于打开 .DSN 工程。"""
    return local_core.launch(project_path=project_path)


if __name__ == "__main__":
    mcp.run()
