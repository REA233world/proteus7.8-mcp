"""Proteus 7.8 local automation core used by the MCP server.

Verified against Proteus 7.8 SP2 (ISIS.EXE):
- main window class: LX_ISIS_DClkNoDC
- Debug commands: start=195, pause=196, stop=197
- Find/edit component: command 32
- Netlist compiler: command 59; output window Save As button id=144
"""
from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import ctypes
import win32api
import win32con
import win32gui
import win32process
import win32ui
from PIL import Image

from . import sdf, win

BASE = Path(__file__).resolve().parent.parent
PROTEUS_ROOT = Path(os.environ.get("PROTEUS_HOME", r"C:\Program Files (x86)\Labcenter Electronics\Proteus 7 Professional"))
PROTEUS_BIN = PROTEUS_ROOT / "BIN"
PROTEUS_EXE = Path(os.environ.get("PROTEUS_EXE", PROTEUS_BIN / "ISIS.EXE"))
SAMPLES_ROOT = Path(os.environ.get("PROTEUS_SAMPLES", PROTEUS_ROOT / "SAMPLES"))
OUTPUT_ROOT = Path(os.environ.get("PROTEUS_MCP_WORKSPACE", BASE / "output"))
WORKSPACE_ROOT = Path(os.environ.get("PROTEUS_MCP_LOCAL", BASE / "workspace"))
DIAGNOSTICS_ROOT = OUTPUT_ROOT / "diagnostics"
EVIDENCE_ROOT = OUTPUT_ROOT / "evidence"
STATE_FILE = BASE / "state.json"
U = ctypes.windll.user32

CMD_OPEN = 307
CMD_SAVE = 308
CMD_SAVE_AS = 309
CMD_FIND_EDIT = 32
CMD_NETLIST = 59
CMD_SIM_START = 195
CMD_SIM_EXECUTE = 192
CMD_SIM_PAUSE = 196
CMD_SIM_STOP = 197
BM_CLICK = 0x00F5
WM_COMMAND = 0x0111
WM_SETTEXT = 0x000C
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_INITMENUPOPUP = 0x0117
WM_INITMENUPOPUP = 0x0117
CMD_CLOSE_PROJECT = 314

DEVICE_WHITELIST = frozenset({
    # Basic parts
    "RES", "CAP", "LED", "BUTTON", "SWITCH", "POWER", "GROUND", "INPUT", "OUTPUT", "DEFAULT",
    # Combinational logic
    "74LS00", "74LS02", "74LS04", "74LS08", "74LS10", "74LS11", "74LS20", "74LS27",
    "74LS30", "74LS32", "74LS86", "74LS138", "74LS139", "74LS148", "74LS151",
    "74LS153", "74LS157", "74LS283", "74LS85",
    # Sequential logic
    "74LS74", "74LS76", "74LS112", "74LS160", "74LS161", "74LS163", "74LS190",
    "74LS191", "74LS192", "74LS193", "74LS273", "74LS374",
    # Display and observation
    "74LS47", "74LS48", "74LS247", "74LS248", "7SEG-COM-ANODE", "7SEG-COM-CATHODE",
    "7SEG-BCD", "LOGICPROBE",
    # Stimulus and instruments
    "LOGICSTATE", "DCLOCK", "PULSE", "LOGIC ANALYSER", "OSCILLOSCOPE",
})

TRIGGER_MODE_ALIASES = {
    0: ("any", "don't care", "dontcare", "x", "任意", "无关"),
    1: ("low", "0", "低", "低电平"),
    2: ("low-high", "rising", "rise", "上升", "上升沿"),
    3: ("high", "1", "高", "高电平"),
    4: ("high-low", "falling", "fall", "下降", "下降沿"),
}
TRIGGER_MODE_STATE = {alias.casefold(): state for state, aliases in TRIGGER_MODE_ALIASES.items()
                      for alias in aliases}


GUI_PLACE_KINDS = {
    "DCLOCK": "generator",
    "PULSE": "generator",
    "LOGICSTATE": "component",
    "LOGICPROBE": "component",
    "LOGIC ANALYSER": "instrument",
    "OSCILLOSCOPE": "instrument",
}


class ProteusError(RuntimeError):
    pass


class VerificationError(ProteusError):
    def __init__(self, message: str, details: dict[str, Any]):
        super().__init__(message)
        self.details = details


def _dpi_aware() -> None:
    try:
        U.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass


_dpi_aware()


def _state() -> dict[str, Any]:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(data: dict[str, Any]) -> None:
    BASE.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def _update_state(**values: Any) -> dict[str, Any]:
    data = _state()
    data.update(values)
    data["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _save_state(data)
    return data


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _timestamped_backup(path: Path, label: str = "offline") -> Path:
    """Copy a project before writing and retain every timestamped backup."""
    path = path.resolve()
    backup = path.with_name(f"{path.stem}.{label}.{_stamp()}.bak")
    shutil.copy2(path, backup)
    return backup


def _diagnostic_path(stage: str) -> Path:
    DIAGNOSTICS_ROOT.mkdir(parents=True, exist_ok=True)
    return DIAGNOSTICS_ROOT / f"{stage}_{_stamp()}.json"


def write_diagnostic(stage: str, exc: BaseException, project: str = "", extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Persist a compact failure report and a real Proteus screenshot when possible."""
    DIAGNOSTICS_ROOT.mkdir(parents=True, exist_ok=True)
    EVIDENCE_ROOT.mkdir(parents=True, exist_ok=True)
    shot = ""
    main = find_main()
    if main:
        shot_path = EVIDENCE_ROOT / f"failure_{stage}_{_stamp()}.png"
        try:
            _capture(main).save(shot_path)
            shot = str(shot_path)
        except Exception:
            shot = ""
    diagnostics = _diagnostic_path(stage)
    payload = {
        "success": False,
        "type": type(exc).__name__,
        "stage": stage,
        "message": str(exc),
        "project": project or ("" if not find_main() else current_project(find_main())),
        "diagnostics": str(diagnostics),
        "screenshot": shot,
        "proteus": status() if find_main() else {"running": False},
        "traceback": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
    }
    if extra:
        payload["details"] = extra
    diagnostics.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def failure_payload(stage: str, exc: BaseException, project: str = "", extra: dict[str, Any] | None = None) -> dict[str, Any]:
    if extra is None and isinstance(exc, VerificationError):
        extra = exc.details
    try:
        return write_diagnostic(stage, exc, project, extra)
    except Exception as report_exc:
        return {
            "success": False,
            "type": type(exc).__name__,
            "stage": stage,
            "message": str(exc),
            "project": project,
            "diagnostics": "",
            "diagnostic_error": str(report_exc),
        }


def _focus_window(hwnd: int) -> None:
    """Bring a legacy Win32 window to the foreground for UI-command dispatch."""
    try:
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win32gui.BringWindowToTop(hwnd)
        current = ctypes.windll.kernel32.GetCurrentThreadId()
        target = win32process.GetWindowThreadProcessId(hwnd)[0]
        attached = False
        if current != target:
            attached = bool(ctypes.windll.user32.AttachThreadInput(current, target, True))
        try:
            win32gui.SetForegroundWindow(hwnd)
            win32gui.SetFocus(hwnd)
        finally:
            if attached:
                ctypes.windll.user32.AttachThreadInput(current, target, False)
    except Exception:
        pass


def _pid(hwnd: int) -> int:
    return win32process.GetWindowThreadProcessId(hwnd)[1]


def _top_windows() -> list[tuple[int, str, str, int, bool]]:
    out: list[tuple[int, str, str, int, bool]] = []

    def cb(hwnd: int, _extra: Any) -> bool:
        try:
            out.append((hwnd, win32gui.GetClassName(hwnd), win32gui.GetWindowText(hwnd), _pid(hwnd), bool(win32gui.IsWindowVisible(hwnd))))
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, None)
    return out


def find_main() -> int | None:
    candidates = []
    for hwnd, cls, title, pid, visible in _top_windows():
        if not visible:
            continue
        if cls.startswith("LX_ISIS_") and "ISIS Professional" in title and "NETLIST" not in title.upper():
            candidates.append((0 if cls == "LX_ISIS_DClkNoDC" else 1, hwnd))
    return sorted(candidates)[0][1] if candidates else None


def find_netlist_window(pid: int | None = None) -> int | None:
    for hwnd, _cls, title, wpid, visible in _top_windows():
        if visible and title.upper().startswith("NETLIST") and "ISIS PROFESSIONAL" in title.upper():
            if pid is None or pid == wpid:
                return hwnd
    return None


def _dlg_item(hwnd: int, control_id: int) -> int:
    try:
        return int(win32gui.GetDlgItem(hwnd, control_id) or 0)
    except Exception:
        return 0


def find_dialog(pid: int, predicate: Callable[[int], bool], timeout: float = 15.0) -> int | None:
    end = time.time() + timeout
    while time.time() < end:
        for hwnd, cls, _title, wpid, visible in _top_windows():
            if visible and wpid == pid and cls == "#32770" and predicate(hwnd):
                return hwnd
        time.sleep(0.1)
    return None


def _control_text(hwnd: int) -> str:
    n = int(U.SendMessageW(hwnd, WM_GETTEXTLENGTH, 0, 0))
    buf = ctypes.create_unicode_buffer(max(n + 1, 4096))
    U.SendMessageW(hwnd, WM_GETTEXT, len(buf), buf)
    return buf.value


def _control_set_text(hwnd: int, value: str) -> None:
    U.SendMessageW(hwnd, WM_SETTEXT, 0, ctypes.c_wchar_p(str(value)))


def _click_control(hwnd: int, post: bool = False) -> None:
    fn = win32gui.PostMessage if post else win32gui.SendMessage
    fn(hwnd, BM_CLICK, 0, 0)


def _post_command(hwnd: int, command_id: int) -> None:
    win32gui.PostMessage(hwnd, WM_COMMAND, command_id, 0)




def _menu_enabled(main: int, command_id: int) -> bool:
    """Read a menu command state without allowing an unresponsive ISIS UI to block MCP."""
    menu = win32gui.GetMenu(main)
    if not menu:
        return False
    # Ask ISIS to refresh menu flags, but abort if its UI thread is busy or
    # showing a modal dialog. A synchronous SendMessage here can hang forever.
    result = ctypes.c_size_t()
    for i in range(win32gui.GetMenuItemCount(menu)):
        sub = win32gui.GetSubMenu(menu, i)
        if sub:
            U.SendMessageTimeoutW(
                main, WM_INITMENUPOPUP, sub, i,
                0x0002,  # SMTO_ABORTIFHUNG
                750,
                ctypes.byref(result),
            )
    state = int(U.GetMenuState(menu, command_id, 0))
    return bool(state & 0x100) and not bool(state & 0x3)


def current_project(main: int | None = None) -> str:
    main = main or find_main()
    data = _state()
    fallback = data.get("last_project") or ""
    if not main:
        return fallback
    title = win32gui.GetWindowText(main)
    stem = title.split(" - ")[0].strip() if " - " in title else ""
    try:
        menu = win32gui.GetMenu(main)
        file_menu = win32gui.GetSubMenu(menu, 0)
        for i in range(win32gui.GetMenuItemCount(file_menu)):
            buffer = ctypes.create_unicode_buffer(4096)
            U.GetMenuStringW(file_menu, i, buffer, len(buffer), 0x400)
            text = buffer.value
            match = re.match(r"^&?1\s+(.+?)\s*$", text)
            if not match:
                continue
            candidate = match.group(1).strip()
            if candidate.endswith("..."):
                break
            path = Path(candidate)
            if path.suffix.lower() not in {".dsn", ".pdsprj"}:
                path = path.with_suffix(".DSN")
            if path.exists() and (not stem or path.stem.casefold() == stem.casefold()):
                return str(path)
    except Exception:
        pass
    if stem and fallback and Path(fallback).stem.casefold() == stem.casefold():
        return fallback
    return ""

def _live_sim_state(main: int) -> str:
    """Read ISIS Debug menu state rather than trusting the persisted action log."""
    try:
        return win.Proteus(main).sim_state()
    except Exception:
        return "unknown"


def status() -> dict[str, Any]:
    main = find_main()
    data = _state()
    if not main:
        return {
            "running": False,
            "proteus_exe": str(PROTEUS_EXE),
            "proteus_installed": PROTEUS_EXE.exists(),
            "simulation": "stopped" if data.get("pid") else "unknown",
            "last_project": data.get("last_project"),
            "supported_devices": sorted(DEVICE_WHITELIST),
            "gui_fallback_devices": sorted(GUI_PLACE_KINDS),
            "native_validation": "ISIS SDF",
            "message": "Proteus 未运行。调用 proteus_launch 启动并加载工程。",
        }
    project = current_project(main)
    title = win32gui.GetWindowText(main)
    project_open = bool(project) and " - " in title
    pid = _pid(main)
    sim = _live_sim_state(main) if project_open else "stopped"
    if project_open and sim == "unknown" and data.get("pid") == pid:
        sim = data.get("simulation", "unknown")
    stop_enabled = _menu_enabled(main, CMD_SIM_STOP) if project_open else False
    return {
        "running": True,
        "pid": pid,
        "title": title,
        "project": project,
        "window_handle": main,
        "simulation": sim,
        "simulation_menu": {
            "start_enabled": _menu_enabled(main, CMD_SIM_START) if project_open else False,
            "stop_enabled": stop_enabled,
        },
        "supported_devices": sorted(DEVICE_WHITELIST),
        "gui_fallback_devices": sorted(GUI_PLACE_KINDS),
        "native_validation": "ISIS SDF",
        "backup_policy": "timestamped .offline/.property backups",
        "proteus_exe": str(PROTEUS_EXE),
        "simulation_state_source": "ISIS Debug menu",
    }


def _wait_for_title(stem: str, pid: int | None = None, timeout: float = 30.0) -> int | None:
    end = time.time() + timeout
    while time.time() < end:
        main = find_main()
        if main:
            title = win32gui.GetWindowText(main)
            if stem.casefold() in title.casefold() and (pid is None or _pid(main) == pid):
                time.sleep(3.0)
                return main
        time.sleep(0.2)
    return None


def _close_instrument_windows(pid: int, title_part: str = "Logic Analyser") -> int:
    """Close project-bound VSM popups before loading a different design."""
    closed = 0
    for hwnd, cls, title, wpid, visible in _top_windows():
        if visible and wpid == pid and title_part.casefold() in title.casefold():
            try:
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                closed += 1
            except Exception:
                pass
    if closed:
        time.sleep(0.35)
    return closed


def _open_project_via_menu(path: Path, timeout: float = 30.0) -> int:
    main = find_main()
    if not main:
        raise ProteusError("Proteus 未运行")
    pid = _pid(main)
    _close_chooser_dialogs(pid)
    _close_edit_dialogs(pid)
    _close_instrument_windows(pid)
    _focus_window(main)
    _post_command(main, CMD_OPEN)
    dialog = find_dialog(pid, lambda h: bool(_dlg_item(h, 1152) and _dlg_item(h, 1)), timeout=8.0)
    if not dialog:
        raise ProteusError("未检测到“打开设计”文件对话框；可能存在未保存修改提示")
    _control_set_text(_dlg_item(dialog, 1152), str(path))
    time.sleep(0.15)
    _click_control(_dlg_item(dialog, 1), post=True)
    # A same-stem copy has the same window title, so wait for the file dialog
    # to close and let ISIS finish replacing its document before checking it.
    dialog_deadline = time.time() + 10.0
    while time.time() < dialog_deadline and win32gui.IsWindow(dialog):
        time.sleep(0.15)
    time.sleep(1.5)
    opened = _wait_for_title(path.stem, pid, timeout)
    if not opened:
        raise ProteusError(f"工程打开超时: {path}")
    return opened


def launch(project_path: str = "", timeout: float = 30.0) -> dict[str, Any]:
    path = Path(project_path).expanduser().resolve() if project_path else None
    if path and not path.exists():
        raise ProteusError(f"工程不存在: {path}")
    if not PROTEUS_EXE.exists():
        raise ProteusError(f"Proteus 可执行文件不存在: {PROTEUS_EXE}")

    main = find_main()
    if main:
        if path:
            current = current_project(main)
            same_project = bool(current) and os.path.normcase(str(Path(current).resolve())) == os.path.normcase(str(path.resolve()))
            if not same_project:
                try:
                    _open_project_via_menu(path, timeout)
                except Exception:
                    win32api.ShellExecute(0, "open", str(PROTEUS_EXE), f'"{path}"', str(PROTEUS_BIN), 1)
                    _wait_for_title(path.stem, _pid(main), timeout)
        main = find_main() or main
    else:
        args = [str(PROTEUS_EXE), str(path)] if path else [str(PROTEUS_EXE)]
        subprocess.Popen(args, cwd=str(PROTEUS_BIN))
        main = _wait_for_title(path.stem if path else "ISIS", None, timeout)
        if main is None:
            raise ProteusError("Proteus 已启动但未在超时内检测到主窗口")

    _update_state(pid=_pid(main), last_project=str(path) if path else current_project(main), simulation="stopped")
    result = status()
    if path:
        result["requested_project"] = str(path)
        result["loaded"] = path.stem.casefold() in win32gui.GetWindowText(main).casefold()
    return result


def _safe_working_project() -> Path:
    """Return an editable workspace copy; copy source projects before any mutation."""
    project = current_project(find_main())
    if not project:
        raise ProteusError("没有打开工程")
    path = Path(project).resolve()
    if path.suffix.lower() not in {".dsn", ".dbk"}:
        raise ProteusError(f"V1.0 仅支持独立 .DSN 工程: {path}")
    if _is_within(path, WORKSPACE_ROOT) or _is_within(path, OUTPUT_ROOT):
        return path
    WORKSPACE_ROOT.mkdir(parents=True, exist_ok=True)
    target = WORKSPACE_ROOT / f"{path.stem}_mcp_{_stamp()}{path.suffix}"
    shutil.copy2(path, target)
    launch(str(target))
    return target


def _file_identity(path: Path) -> dict[str, Any]:
    import hashlib
    path = Path(path)
    stat = path.stat()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return {"path": str(path.resolve()), "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns, "sha256": digest}


def _resolve_mutation_project(project_path: str = "") -> tuple[Path, dict[str, Any]]:
    """Resolve the caller's target file and make it the currently open project.

    Returns (actual_path, metadata).  When no project_path is supplied, a
    caller-owned project outside the MCP workspace is copied to a workspace
    copy first, preserving the historical safety behavior.  A supplied path is
    always treated as the final delivery file and is never silently replaced
    by a different working copy.
    """
    if project_path:
        path = Path(project_path).expanduser().resolve()
        if path.suffix.lower() not in {".dsn", ".dbk"}:
            raise ProteusError(f"V1.0 仅支持独立 .DSN 工程: {path}")
        if not path.is_file():
            raise ProteusError(f"目标工程不存在: {path}")
        main = find_main()
        current = Path(current_project(main)).resolve() if main and current_project(main) else None
        if current != path:
            launch(str(path), timeout=60.0)
        return path, {"requested_path": str(path), "actual_path": str(path),
                      "path_mode": "caller", "path_rewritten": False}
    main = find_main()
    project = current_project(main)
    if not project:
        raise ProteusError("没有打开工程")
    path = Path(project).resolve()
    if path.suffix.lower() not in {".dsn", ".dbk"}:
        raise ProteusError(f"V1.0 仅支持独立 .DSN 工程: {path}")
    if _is_within(path, WORKSPACE_ROOT) or _is_within(path, OUTPUT_ROOT):
        return path, {"requested_path": str(path), "actual_path": str(path),
                      "path_mode": "workspace", "path_rewritten": False}
    WORKSPACE_ROOT.mkdir(parents=True, exist_ok=True)
    target = WORKSPACE_ROOT / f"{path.stem}_mcp_{_stamp()}{path.suffix}"
    shutil.copy2(path, target)
    launch(str(target), timeout=60.0)
    return target, {"requested_path": str(path), "actual_path": str(target),
                    "path_mode": "workspace_copy", "path_rewritten": True}


def _dismiss_save_prompts(pid: int) -> None:
    for hwnd, cls, title, wpid, visible in _top_windows():
        if not visible or wpid != pid or cls != "#32770":
            continue
        no_button = _dlg_item(hwnd, 7)
        if no_button and any(word in title.casefold() for word in ("save", "保存", "修改")):
            _click_control(no_button, post=True)
            time.sleep(0.2)


def _restart_with_project(path: Path, timeout: float = 45.0) -> int:
    """Close the current sheet/app view, then reopen the persisted project."""
    path = path.resolve()
    main = find_main()
    if main:
        pid = _pid(main)
        _dismiss_save_prompts(pid)
        # Clear stale internal-error/message dialogs before closing.
        for hwnd, cls, title, wpid, visible in _top_windows():
            if visible and wpid == pid and cls == "#32770":
                ok = _dlg_item(hwnd, 208) or _dlg_item(hwnd, 1)
                if ok and not _dlg_item(hwnd, 1152):
                    _click_control(ok, post=True)
        time.sleep(0.3)
        win32gui.PostMessage(main, win32con.WM_CLOSE, 0, 0)
        end = time.time() + 15
        while time.time() < end:
            current = find_main()
            if not current:
                break
            title = win32gui.GetWindowText(current)
            if current != main or "UNTITLED" in title.upper():
                break
            if not title.casefold().startswith(path.stem.casefold() + " -"):
                break
            _dismiss_save_prompts(pid)
            time.sleep(0.2)
        current = find_main()
        if current and win32gui.GetWindowText(current).casefold().startswith(path.stem.casefold() + " -"):
            raise ProteusError("Proteus 工程关闭未完成，无法执行重开校验")

    time.sleep(0.5)
    current = find_main()
    opened = None
    if current and win32gui.IsWindow(current):
        try:
            _open_project_via_menu(path, timeout)
            opened = _wait_for_title(path.stem, _pid(find_main()) if find_main() else None, timeout)
        except Exception:
            # ISIS 7.8 sometimes leaves a short-lived UNTITLED window while
            # its process is exiting. Fall back to a clean process launch.
            time.sleep(1.0)
            current = find_main()
            if current and win32gui.IsWindow(current):
                raise
    if not opened:
        subprocess.Popen([str(PROTEUS_EXE), str(path)], cwd=str(PROTEUS_BIN))
        opened = _wait_for_title(path.stem, None, timeout)
    if not opened:
        raise ProteusError(f"ISIS 重新打开工程超时: {path}")
    _update_state(pid=_pid(opened), last_project=str(path), simulation="stopped")
    return opened

def _dismiss_message_dialogs(pid: int) -> None:
    """Dismiss stale legacy message boxes that can swallow the next menu command."""
    for hwnd, cls, title, wpid, visible in _top_windows():
        if not visible or wpid != pid or cls != "#32770":
            continue
        if _dlg_item(hwnd, 1152) or _dlg_item(hwnd, 2560):
            continue
        button = _dlg_item(hwnd, 208) or _dlg_item(hwnd, 1)
        if button:
            _click_control(button, post=True)
    time.sleep(0.25)



def _clear_netlist_window(pid: int) -> None:
    hwnd = find_netlist_window(pid)
    if hwnd:
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        time.sleep(0.4)


def _invoke_menu_command(main: int, command_id: int) -> None:
    """Post a real menu command through WM_MENUCOMMAND.

    Proteus 7.8 returns internal resource error 0xE008 for a bare
    WM_COMMAND(59), while an actual menu selection works. WM_MENUCOMMAND must
    be posted (not synchronously sent) for its owner-drawn menus.
    """
    menu = win32gui.GetMenu(main)
    if not menu:
        raise ProteusError("找不到 Proteus 主菜单")
    for i in range(win32gui.GetMenuItemCount(menu)):
        sub = win32gui.GetSubMenu(menu, i)
        if not sub:
            continue
        for j in range(win32gui.GetMenuItemCount(sub)):
            if int(U.GetMenuItemID(sub, j)) == int(command_id):
                # 7.8 needs the command context primed with the owning menu
                # before the posted WM_MENUCOMMAND is dispatched.
                U.SendMessageW(main, WM_COMMAND, command_id, sub)
                time.sleep(0.2)
                win32gui.PostMessage(main, 0x01F5, j, sub)
                return
    raise ProteusError(f"菜单命令未找到: {command_id}")

def _compile_and_export_netlist() -> tuple[Path, str, dict[str, Any]]:
    main = find_main()
    if not main:
        raise ProteusError("Proteus 未运行，无法导出网表")
    pid = _pid(main)
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    out = OUTPUT_ROOT / f"netlist_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.sdf"

    # Dismiss stale result/message windows so we know the next compiler dialog is ours.
    _clear_netlist_window(pid)
    compiler = None
    for _attempt in range(2):
        _dismiss_message_dialogs(pid)
        _invoke_menu_command(main, CMD_NETLIST)
        compiler = find_dialog(pid, lambda h: bool(_dlg_item(h, 2560)), timeout=8.0)
        if compiler:
            break
    if not compiler:
        raise ProteusError("未检测到 Proteus 网络表编译窗口")

    # Scope=Schematic, Mode=Logical, Whole design, Flatten, Format=SDF.
    for cid in (512, 1025, 1537, 2049, 2560):
        control = _dlg_item(compiler, cid)
        if control:
            _click_control(control)
            time.sleep(0.05)
    _click_control(_dlg_item(compiler, 1))

    netlist_hwnd = None
    end = time.time() + 15
    while time.time() < end:
        netlist_hwnd = find_netlist_window(pid)
        if netlist_hwnd:
            break
        time.sleep(0.15)
    if not netlist_hwnd:
        raise ProteusError("网络表编译完成但未找到 NETLIST 结果窗口")

    save_as = _dlg_item(netlist_hwnd, 144)
    if not save_as:
        raise ProteusError("NETLIST 窗口未找到 Save As 按钮")
    _click_control(save_as, post=True)
    save_dialog = find_dialog(pid, lambda h: bool(_dlg_item(h, 1152)), timeout=12.0)
    if not save_dialog:
        raise ProteusError("未检测到网表 Save Text 对话框")
    edit = _dlg_item(save_dialog, 1152)
    save_button = _dlg_item(save_dialog, 1)
    _control_set_text(edit, str(out))
    time.sleep(0.15)
    _click_control(save_button, post=True)

    end = time.time() + 12
    while time.time() < end and (not out.exists() or out.stat().st_size == 0):
        time.sleep(0.15)
    if not out.exists() or out.stat().st_size == 0:
        raise ProteusError(f"网表文件未生成: {out}")

    text = out.read_text(encoding="latin-1")
    parsed = sdf.parse(text)
    win32gui.PostMessage(netlist_hwnd, win32con.WM_CLOSE, 0, 0)
    return out, text, parsed
def _net_facts(parsed: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str], dict[str, str]]:
    nets = sdf.connectivity(parsed)
    unconnected = sdf.unconnected(parsed)
    pin_net: dict[str, str] = {}
    for net in parsed.get("nets", []):
        name = net.get("name", "")
        for node in net.get("nodes", []):
            ref = sdf._short(node.get("ref", ""))
            pin = node.get("pin", "")
            if ref and pin:
                pin_net[f"{ref}.{pin}"] = name
    return nets, unconnected, pin_net


def _verify_expected(parsed: dict[str, Any], expected: dict[str, Any] | None = None) -> dict[str, Any]:
    expected = expected or {}
    nets, unconnected, pin_net = _net_facts(parsed)
    parts = []
    for part in parsed.get("parts", []):
        parts.append({"ref": sdf._short(part.get("ref", "")), "device": part.get("device", ""), "value": part.get("value", "")})
    by_ref = {p["ref"]: p for p in parts}
    checks: list[dict[str, Any]] = []
    for wanted in expected.get("parts", []):
        ref = str(wanted.get("ref", ""))
        device = str(wanted.get("device", ""))
        if device.casefold() == "dclock":
            # Proteus SDF intentionally omits generator objects; they are
            # verified separately from the DSN generator record.
            continue
        actual = by_ref.get(ref)
        ok = bool(actual) and (not device or actual["device"].casefold() == device.casefold())
        checks.append({"kind": "part", "ref": ref, "device": device, "actual": actual, "ok": ok})
    for spec in expected.get("wires", []):
        endpoints = []
        for point in spec:
            text = str(point).strip()
            if "." in text and "," not in text:
                endpoints.append(text)
        endpoint_nets = {point: pin_net.get(point) for point in endpoints}
        distinct = {net for net in endpoint_nets.values() if net}
        ok = len(endpoints) >= 2 and len(distinct) == 1 and all(endpoint_nets.get(p) for p in endpoints)
        checks.append({"kind": "wire", "endpoints": endpoints, "nets": endpoint_nets, "ok": ok})
    named = {str(net.get("name", "")).casefold(): net for net in parsed.get("nets", [])}
    for label in expected.get("labels", []):
        name = str(label.get("name", ""))
        target = str(label.get("target", ""))
        net = named.get(name.casefold())
        pins = set()
        for node in (net or {}).get("nodes", []):
            pins.add(f"{sdf._short(node.get('ref', ''))}.{node.get('pin', '')}")
        ok = bool(net) and (not target or "." not in target or target in pins)
        checks.append({"kind": "label", "name": name, "target": target, "net_pins": sorted(pins), "ok": ok})
    min_parts = expected.get("min_parts")
    if min_parts is not None:
        checks.append({"kind": "min_parts", "requested": int(min_parts), "actual": len(parts), "ok": len(parts) >= int(min_parts)})
    return {
        "verified": all(item["ok"] for item in checks),
        "checks": checks,
        "parts": parts,
        "nets": nets,
        "unconnected_pins": unconnected,
        "summary": {"parts": len(parts), "nets": len(nets), "unconnected": len(unconnected)},
    }


def _evidence_screenshot(stage: str) -> str:
    main = find_main()
    if not main:
        return ""
    EVIDENCE_ROOT.mkdir(parents=True, exist_ok=True)
    path = EVIDENCE_ROOT / f"{stage}_{_stamp()}.png"
    _capture(main).save(path)
    return str(path)


def _verify_saved_project(path: Path, expected: dict[str, Any] | None, stage: str) -> dict[str, Any]:
    _restart_with_project(path)
    sdf_path, text, parsed = _compile_and_export_netlist()
    details = _verify_expected(parsed, expected)
    details["sdf_path"] = str(sdf_path)
    details["project"] = str(path)
    details["evidence_screenshot"] = _evidence_screenshot(stage)
    if not details["verified"]:
        raise VerificationError("原生 SDF 校验未通过", details)
    return details


def inspect_project(project_path: str = "") -> dict[str, Any]:
    path = Path(project_path).expanduser().resolve() if project_path else None
    main = find_main()
    if path and (not main or not current_project(main) or
                 Path(current_project(main)).resolve() != path):
        launch(str(path))
    elif not main:
        raise ProteusError("Proteus 未运行；请传入要打开的 .DSN 路径")
    sdf_path, text, parsed = _compile_and_export_netlist()
    nets = sdf.connectivity(parsed)
    pin_map: dict[str, dict[str, str]] = {}
    for net in parsed.get("nets", []):
        for node in net.get("nodes", []):
            ref = sdf._short(node.get("ref", ""))
            pin = node.get("pin", "")
            if ref and pin:
                pin_map.setdefault(ref, {})[pin] = net.get("name", "")
    components = []
    for part in parsed.get("parts", []):
        ref = sdf._short(part.get("ref", ""))
        components.append({
            "ref": ref,
            "raw_ref": part.get("ref", ""),
            "device": part.get("device", ""),
            "value": part.get("value", ""),
            "properties": part.get("props", {}),
            "pins": pin_map.get(ref, {}),
        })
    return {
        "project": current_project(find_main()),
        "sdf_path": str(sdf_path),
        "format": "ISIS SCHEMATIC DESCRIPTION FORMAT",
        "components": components,
        "nets": nets,
        "unconnected_pins": sdf.unconnected(parsed),
        "summary": {
            "components": len(components),
            "nets": len(nets),
            "sdf_bytes": len(text.encode("latin-1", "replace")),
        },
        "verified": True,
        "verification": "网表由 Proteus 7.8 原生编译并导出，器件和连接关系来自真实 SDF。",
    }


def list_samples(query: str = "", limit: int = 100) -> dict[str, Any]:
    limit = max(1, min(int(limit), 500))
    q = query.strip().casefold()
    rows = []
    if SAMPLES_ROOT.exists():
        for path in SAMPLES_ROOT.rglob("*.DSN"):
            if any(part.endswith(".bak") for part in path.parts):
                continue
            rel = path.relative_to(SAMPLES_ROOT)
            category = str(rel.parent)
            haystack = f"{path.stem} {category}".casefold()
            if q and q not in haystack:
                continue
            rows.append({
                "name": path.stem,
                "category": category,
                "path": str(path),
                "size": path.stat().st_size,
                "modified": datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds"),
            })
    rows.sort(key=lambda x: (x["category"].casefold(), x["name"].casefold()))
    return {
        "root": str(SAMPLES_ROOT),
        "query": query,
        "total_matched": len(rows),
        "returned": min(len(rows), limit),
        "samples": rows[:limit],
    }


def sim_control(action: str) -> dict[str, Any]:
    action = action.strip().lower()
    if action not in {"start", "pause", "stop"}:
        raise ProteusError("action 必须是 start、pause 或 stop")
    main = find_main()
    if not main:
        raise ProteusError("Proteus 未运行")
    pid = _pid(main)
    _close_chooser_dialogs(pid)
    _close_edit_dialogs(pid)
    before = _live_sim_state(main)
    command = None
    if action == "start":
        if before == "paused":
            command = CMD_SIM_EXECUTE
        elif before != "running":
            command = CMD_SIM_START
    elif action == "pause":
        if before != "paused":
            command = CMD_SIM_PAUSE
    else:
        if before != "stopped":
            command = CMD_SIM_STOP
    if command is not None:
        _focus_window(main)
        _post_command(main, command)
        time.sleep(0.7)
    # Some designs (especially MCU debug sessions) first enter PAUSED while
    # initializing.  Keep observing the real status bar and Execute until the
    # public start operation actually reaches ANIMATING.
    if action == "start":
        deadline = time.time() + 8.0
        while time.time() < deadline:
            live = _live_sim_state(main)
            if live == "running":
                break
            if live == "paused":
                _focus_window(main)
                _post_command(main, CMD_SIM_EXECUTE)
            time.sleep(0.3)
    desired = {"start": "running", "pause": "paused", "stop": "stopped"}[action]
    deadline = time.time() + 8.0
    live = _live_sim_state(main)
    while time.time() < deadline and live != desired:
        time.sleep(0.2)
        live = _live_sim_state(main)
    stop_enabled = _menu_enabled(main, CMD_SIM_STOP)
    _update_state(pid=pid, simulation=live, last_sim_action=action)
    return {
        "action": action,
        "command_id": command,
        "simulation_before": before,
        "simulation": live,
        "stop_menu_enabled": stop_enabled,
        "verified": live == desired,
        "note": "状态来自 ISIS Debug 菜单；暂停/继续使用原生 Execute/Pause 命令。",
    }


def start_sim() -> dict[str, Any]:
    return sim_control("start")


def pause_sim() -> dict[str, Any]:
    return sim_control("pause")


def stop_sim() -> dict[str, Any]:
    return sim_control("stop")


def _find_edit_dialog(pid: int, timeout: float = 12.0) -> int:
    dialog = find_dialog(pid, lambda h: bool(_dlg_item(h, 1025) and _dlg_item(h, 2817)), timeout=timeout)
    if not dialog:
        raise ProteusError("未检测到元件属性对话框")
    return dialog


def _close_chooser_dialogs(pid: int) -> None:
    for hwnd, cls, _title, wpid, visible in _top_windows():
        if visible and wpid == pid and cls == "#32770" and _dlg_item(hwnd, 257) and not _dlg_item(hwnd, 1025):
            cancel = _dlg_item(hwnd, 2)
            if cancel:
                _click_control(cancel)
    time.sleep(0.15)


def _close_edit_dialogs(pid: int) -> None:
    for hwnd, cls, _title, wpid, visible in _top_windows():
        if visible and wpid == pid and cls == "#32770" and _dlg_item(hwnd, 1025):
            cancel = _dlg_item(hwnd, 2)
            if cancel:
                _click_control(cancel)
    time.sleep(0.2)


def _open_component_edit(ref: str) -> int:
    main = find_main()
    if not main:
        raise ProteusError("Proteus 未运行")
    pid = _pid(main)
    _close_chooser_dialogs(pid)
    _close_edit_dialogs(pid)
    _focus_window(main)
    time.sleep(0.2)
    win32gui.SendMessage(main, win32con.WM_COMMAND, CMD_FIND_EDIT, 0)
    chooser = find_dialog(pid, lambda h: bool(_dlg_item(h, 257) and _dlg_item(h, 1)), timeout=8.0)
    if not chooser:
        raise ProteusError("未检测到“查找并编辑元件”对话框")
    edit = _dlg_item(chooser, 257)
    _control_set_text(edit, ref)
    time.sleep(0.1)
    _click_control(_dlg_item(chooser, 1), post=True)
    return _find_edit_dialog(pid)


def _read_edit_dialog(dialog: int) -> dict[str, Any]:
    def text(cid: int) -> str:
        control = _dlg_item(dialog, cid)
        return _control_text(control) if control else ""

    return {
        "ref": text(257),
        "value": text(513),
        "child_model": text(769),
        "model_file": text(2817),
        "other_properties_text": text(1025),
    }


def _properties_to_dict(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        match = re.match(r"^\s*([^=\r\n]+?)\s*=\s*(.*)$", line)
        if match:
            out[match.group(1).strip()] = match.group(2).strip()
    return out


def _set_property_line(text: str, key: str, value: str) -> str:
    lines = text.splitlines()
    target = key.strip().casefold()
    replaced = False
    for i, line in enumerate(lines):
        match = re.match(r"^(\s*([^=\r\n]+?)\s*=\s*)(.*)$", line)
        if match and match.group(2).strip().casefold() == target:
            lines[i] = f"{match.group(1)}{value}"
            replaced = True
            break
    if not replaced:
        if lines and lines[-1].strip():
            lines.append(f"{key}={value}")
        elif lines:
            lines[-1] = f"{key}={value}"
        else:
            lines = [f"{key}={value}"]
    return "\r\n".join(lines) + ("\r\n" if text.endswith(("\r\n", "\n")) else "")


def _set_generator_property(ref: str, properties: dict[str, Any], backup: str, project: str) -> dict[str, Any]:
    from . import dsnwrite
    w = dsnwrite.Writer(project)
    row = _generator_for_ref(w, ref)
    if row is None:
        raise ProteusError(f"找不到 DCLOCK 生成器 {ref!r}")
    target = (int(row["x"]), int(row["y"]) + 100)
    session = _gui_session()
    pid = _pid(find_main())

    def edit_generator(fields: dict[str, str]) -> dict[str, Any]:
        # The DCLOCK dialog occasionally fails to appear immediately after a
        # prior modal or save.  Retry after dismissing stale legacy popups.
        last_error = None
        for attempt in range(2):
            if attempt:
                _dismiss_message_dialogs(pid)
                time.sleep(0.6)
            try:
                return session.edit(target, fields=fields)
            except win.ProteusError as exc:
                if "no properties dialog opened" not in str(exc):
                    raise
                last_error = exc
        raise last_error

    before = edit_generator({})
    if not properties:
        return {"ref": row.get("name", ref), "before": before, "read_only": True,
                "generator": row, "verified": True}
    fields: dict[str, str] = {}
    requested: dict[str, str] = {}
    for raw_key, raw_value in properties.items():
        key = str(raw_key)
        value = str(raw_value)
        norm = re.sub(r"[^A-Z0-9]", "", key.upper())
        if norm in {"NAME", "GENERATORNAME", "REF", "REFERENCE", "DESIGNATOR"}:
            fields["激励源名称:"] = value
            requested["name"] = value
        elif norm in {"FREQUENCY", "FREQ", "HZ"}:
            hz = float(value.replace("k", "e3").replace("m", "e-3"))
            if hz <= 0:
                raise ProteusError("DCLOCK 频率必须大于 0")
            seconds = 1.0 / hz
            fields["周期(秒):"] = f"{seconds:g}"
            requested["period"] = fields["周期(秒):"]
        elif norm in {"PERIOD", "PERIODS", "WIDTH"}:
            fields["周期(秒):"] = value
            requested["period"] = value
        else:
            raise ProteusError(f"DCLOCK 不支持属性 {key!r}；支持 NAME/FREQUENCY/PERIOD")
    edit_generator(fields)
    _save_current_project()
    _dismiss_message_dialogs(pid)
    after = edit_generator({})
    values = {str(k).casefold(): str(v).strip() for k, v in (after.get("values") or {}).items()}
    comparisons = []
    if "name" in requested:
        actual = values.get("激励源名称:", "")
        comparisons.append({"property": "name", "requested": requested["name"], "actual": actual,
                            "ok": actual == requested["name"]})
    if "period" in requested:
        actual = values.get("周期(秒):", "")
        comparisons.append({"property": "period", "requested": requested["period"], "actual": actual,
                            "ok": actual == requested["period"]})
    verified = all(item["ok"] for item in comparisons) if comparisons else False
    if not verified:
        raise VerificationError("DCLOCK 属性回读校验失败", {"ref": ref, "before": before,
                                                           "after": after, "comparisons": comparisons})
    return {"ref": after.get("values", {}).get("激励源名称:", row.get("name", ref)),
            "before": before, "after": after, "comparisons": comparisons,
            "generator": row, "verified": True, "backup": backup}


def _logicstate_live(ref: str, properties: dict[str, Any], backup: str):
    """Read or change LOGICSTATE directly in the DSN, then verify by SDF."""
    if not str(ref).upper().startswith("LOGICSTATE"):
        return None
    from . import dsn, dsnwrite
    project = current_project(find_main())
    if not project:
        raise ProteusError("Proteus 未运行")
    sdf_path, text, parsed = _compile_and_export_netlist()
    w = dsnwrite.Writer(project)
    # DSN's low-byte EID is not the SDF EID for primitive state symbols.
    # The #0005/#0006 suffix does match the stored primitive instance number.
    suffix = re.search(r"#([0-9A-Fa-f]+)$", str(ref))
    instance = int(suffix.group(1), 16) if suffix else None
    part = next((p for p in w.D.parts if p.device == "LOGICSTATE"
                 and instance is not None and (int(p.raw_eid) & 0xFFFF) == instance), None)
    if part is None:
        states = [p for p in w.D.parts if p.device == "LOGICSTATE"]
        if suffix and states:
            part = states[max(0, min(len(states) - 1, instance - 5))] if instance is not None else states[0]
    if part is None:
        raise ProteusError(f"找不到 LOGICSTATE {ref!r}")
    component = next((c for c in parsed.get("parts", [])
                      if sdf._short(c.get("ref", "")).casefold() == str(ref).casefold()), None)
    before_props = dict((component or {}).get("props", {}))
    if not properties:
        return {"ref": str(ref), "before": before_props, "read_only": True,
                "sdf_path": str(sdf_path), "verified": True}
    wanted = None
    for key, value in properties.items():
        if re.sub(r"[^A-Z0-9]", "", str(key).upper()) in {"STATE", "VALUE"}:
            wanted = str(value).strip()
        else:
            raise ProteusError(f"LOGICSTATE 不支持属性 {key!r}；支持 STATE")
    if wanted not in {"0", "1"}:
        raise ProteusError("LOGICSTATE.STATE 只能是 0 或 1")
    lo = max(0, int(part.offset) - 900)
    matches = list(re.finditer(rb"\{STATE=[01]\}", w.data[lo:int(part.offset)]))
    if not matches:
        raise ProteusError(f"LOGICSTATE {ref!r} 的属性文本未找到")
    hit = matches[-1]
    at = lo + hit.start()
    before = hit.group().decode("latin-1")
    w.data[at:at + len(hit.group())] = ("{STATE=%s}" % wanted).encode("latin-1")
    w.save_existing(project, backup=False)
    _restart_with_project(Path(project))
    verify_sdf, verify_text, verify_parsed = _compile_and_export_netlist()
    after_component = next((c for c in verify_parsed.get("parts", [])
                            if sdf._short(c.get("ref", "")).casefold() == str(ref).casefold()), None)
    after = dict((after_component or {}).get("props", {}))
    actual = str(after.get("STATE", ""))
    if actual != wanted:
        raise VerificationError("LOGICSTATE 属性回读校验失败",
                                {"ref": ref, "before": before, "requested": wanted,
                                 "after": after, "sdf_path": str(verify_sdf)})
    return {"ref": str(ref), "before": {"STATE": before[7:-1]},
            "after": {"STATE": actual}, "requested": wanted, "backup": backup,
            "sdf_path": str(verify_sdf), "verified": True}


def _logicprobe_live(ref: str, properties: dict[str, Any]):
    """LOGICPROBE is an observation primitive; expose its SDF facts read-only."""
    if not str(ref).upper().startswith("LOGICPROBE"):
        return None
    if properties:
        raise ProteusError("LOGICPROBE 没有可写的状态属性；请使用 SDF 网络/引脚事实读取")
    sdf_path, text, parsed = _compile_and_export_netlist()
    component = next((c for c in parsed.get("parts", [])
                      if sdf._short(c.get("ref", "")).casefold() == str(ref).casefold()), None)
    if component is None:
        raise ProteusError(f"找不到 LOGICPROBE {ref!r}")
    return {"ref": sdf._short(component.get("ref", "")), "before": dict(component.get("props", {})),
            "read_only": True, "sdf_path": str(sdf_path), "verified": True}


def set_property_live(ref: str, properties: dict[str, Any] | None = None,
                      project_path: str = "") -> dict[str, Any]:
    properties = dict(properties or {})
    backup = ""
    resolved_path: Path | None = None
    path_meta: dict[str, Any] | None = None
    before_identity: dict[str, Any] | None = None
    if properties:
        resolved_path, path_meta = _resolve_mutation_project(project_path)
        before_identity = _file_identity(resolved_path)
        backup = str(_timestamped_backup(resolved_path, "property"))
    elif project_path:
        resolved_path, path_meta = _resolve_mutation_project(project_path)

    def finish(result: dict[str, Any]) -> dict[str, Any]:
        if resolved_path is not None:
            result.setdefault("project", str(resolved_path))
        if path_meta:
            result.update(path_meta)
        if before_identity is not None and resolved_path is not None:
            after_identity = _file_identity(resolved_path)
            result.setdefault("file_before", before_identity)
            result.setdefault("file_after", after_identity)
            result.setdefault("file_changed", before_identity.get("sha256") != after_identity.get("sha256"))
        return result
    try:
        from . import dsnwrite
        project = current_project(find_main())
        w = dsnwrite.Writer(project)
        generator = _generator_for_ref(w, ref)
    except Exception:
        generator = None
    if generator is not None:
        return finish(_set_generator_property(ref, properties, backup, current_project(find_main())))
    logicstate = _logicstate_live(ref, properties, backup)
    if logicstate is not None:
        return finish(logicstate)
    logicprobe = _logicprobe_live(ref, properties)
    if logicprobe is not None:
        return finish(logicprobe)
    dialog = _open_component_edit(ref)
    before = _read_edit_dialog(dialog)
    if not properties:
        _click_control(_dlg_item(dialog, 2))
        time.sleep(0.2)
        return finish({"ref": before["ref"], "before": before, "read_only": True})

    props_text = before["other_properties_text"]
    changes: dict[str, str] = {}
    for raw_key, raw_value in properties.items():
        key = str(raw_key)
        value = str(raw_value)
        norm = re.sub(r"[^A-Z0-9]", "", key.upper())
        changes[key] = value
        if norm in {"REF", "REFERENCE", "REFDES", "DESIGNATOR"}:
            _control_set_text(_dlg_item(dialog, 257), value)
        elif norm == "VALUE":
            _control_set_text(_dlg_item(dialog, 513), value)
        elif norm in {"MODEL", "CHILD", "CHILDMODEL"}:
            control = _dlg_item(dialog, 769)
            if control:
                _control_set_text(control, value)
            else:
                props_text = _set_property_line(props_text, key, value)
        elif norm in {"MODFILE", "MODELFILE", "LISAMODELFILE"}:
            _control_set_text(_dlg_item(dialog, 2817), value)
        else:
            props_text = _set_property_line(props_text, key, value)
    props_control = _dlg_item(dialog, 1025)
    if props_control:
        _control_set_text(props_control, props_text)

    _click_control(_dlg_item(dialog, 1), post=True)
    time.sleep(0.8)

    # Read back from a fresh dialog, then cancel it.
    verify_dialog = _open_component_edit(ref)
    after = _read_edit_dialog(verify_dialog)
    _click_control(_dlg_item(verify_dialog, 2))
    time.sleep(0.2)

    after_props = _properties_to_dict(after["other_properties_text"])
    comparisons = []
    for raw_key, raw_value in properties.items():
        key = str(raw_key)
        value = str(raw_value)
        norm = re.sub(r"[^A-Z0-9]", "", key.upper())
        if norm in {"REF", "REFERENCE", "REFDES", "DESIGNATOR"}:
            actual = after["ref"]
        elif norm == "VALUE":
            actual = after["value"]
        elif norm in {"MODEL", "CHILD", "CHILDMODEL"}:
            actual = after["child_model"]
        elif norm in {"MODFILE", "MODELFILE", "LISAMODELFILE"}:
            actual = after["model_file"]
        else:
            actual = next((v for k, v in after_props.items() if k.casefold() == key.casefold()), None)
        comparisons.append({"property": key, "requested": value, "actual": actual, "ok": actual == value})

    verified = all(item["ok"] for item in comparisons)
    if not verified:
        raise VerificationError("属性回读校验失败", {"ref": ref, "comparisons": comparisons, "before": before, "after": after})
    _save_current_project()
    return finish({
        "ref": after["ref"] or ref,
        "before": before,
        "after": after,
        "changes": changes,
        "comparisons": comparisons,
        "verified": True,
        "backup": backup,
    })


def _capture(hwnd: int) -> Image.Image:
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        raise ProteusError("窗口尺寸无效，无法截图")
    hdc = win32gui.GetWindowDC(hwnd)
    dc = win32ui.CreateDCFromHandle(hdc)
    mem = dc.CreateCompatibleDC()
    bitmap = win32ui.CreateBitmap()
    bitmap.CreateCompatibleBitmap(dc, width, height)
    mem.SelectObject(bitmap)
    U.PrintWindow(hwnd, mem.GetSafeHdc(), 2)
    info = bitmap.GetInfo()
    image = Image.frombuffer("RGB", (info["bmWidth"], info["bmHeight"]), bitmap.GetBitmapBits(True), "raw", "BGRX", 0, 1).copy()
    win32gui.DeleteObject(bitmap.GetHandle())
    mem.DeleteDC()
    dc.DeleteDC()
    win32gui.ReleaseDC(hwnd, hdc)
    return image


def _assign_refs_by_device_order(design, parsed: dict[str, Any]) -> dict[str, Any]:
    """Assign native SDF refs to DSN parts without trusting the legacy EID byte.

    GUI-created Proteus 7.8 files encode the SDF EID with a different low-byte
    bias than the original parser assumed.  The SDF part order within each
    device type is stable and matches the DSN placement order, so use that as
    the primary mapping and retain EID mapping only as a cross-check.
    """
    by_sdf: dict[str, list[str]] = {}
    for part in parsed.get("parts", []):
        by_sdf.setdefault(str(part.get("device", "")).casefold(), []).append(sdf._short(part.get("ref", "")))
    by_dsn: dict[str, list[Any]] = {}
    for part in design.parts:
        by_dsn.setdefault(str(part.device).casefold(), []).append(part)
    assigned = 0
    mismatches = {}
    for device, parts in by_dsn.items():
        refs = by_sdf.get(device, [])
        if len(refs) == len(parts):
            for part, ref in zip(parts, refs):
                if ref:
                    part.ref = ref
                    assigned += 1
        else:
            mismatches[device] = {"sdf": refs, "dsn": len(parts)}
    return {"assigned": assigned, "mismatches": mismatches}


def parts_report() -> dict:
    from . import dsn
    project = current_project(find_main())
    if not project:
        raise ProteusError("没有可读取的工程")
    sdf_path, text, parsed = _compile_and_export_netlist()
    design = dsn.Design(project)
    assignment = _assign_refs_by_device_order(design, parsed)
    if assignment["mismatches"]:
        design.assign_refs(sdf.eid_map(parsed))
    eid_props = {int(p["props"].get("EID", "0"), 16): p.get("props", {}) for p in parsed.get("parts", []) if p.get("props", {}).get("EID")}
    parts = []
    for part in design.parts:
        dev = design.devices.get(part.device)
        pins = []
        if dev:
            for pd in dev.pins:
                if pd.elec == 7 and not pd.number:
                    continue
                x, y = part.pin_xy(pd)
                pins.append({"name": pd.name, "number": pd.number, "xy": [x, y], "type": dsn.ELEC.get(pd.elec, pd.elec)})
        props = eid_props.get(part.eid, {})
        parts.append({"ref": part.ref or f"{part.device}#{part.eid}", "device": part.device,
                      "x": part.x, "y": part.y, "rotation": -part.rot10 / 10 if part.rot10 else 0,
                      "mirror": part.mirror, "pins": pins, "properties": props})
    return {"project": project, "sdf_path": str(sdf_path), "count": len(parts), "parts": parts,
            "ref_assignment": assignment}


def pick_device(name: str, project_path: str = "") -> dict[str, Any]:
    """Pick one exact device and verify it appears in the DEVICES pane."""
    path: Path | None = None
    meta: dict[str, Any] | None = None
    if project_path:
        path, meta = _resolve_mutation_project(project_path)
    else:
        project = current_project(find_main())
        if project:
            path = Path(project).resolve()
    session = _gui_session()
    picked = session.pick(name)
    pane = session.proteus().list_items("DEVICES")
    exact = next((x for x in pane if x.casefold() == str(picked).casefold()), None)
    if not exact:
        raise VerificationError("Pick Devices 后 DEVICES 面板未出现完全同名器件",
                                {"device": name, "picked": picked, "pane": pane,
                                 "pane_name": "DEVICES"})
    result = {
        "success": True,
        "device": exact,
        "requested_device": name,
        "pane": "DEVICES",
        "pane_name": "DEVICES",
        "pane_items": pane,
        "exact_match": True,
        "verified": True,
    }
    if path is not None:
        result["project"] = str(path)
        result.setdefault("requested_path", str(path))
        result.setdefault("actual_path", str(path))
        result.setdefault("path_mode", "current")
        result.setdefault("path_rewritten", False)
    if meta:
        result.update(meta)
    return result


def remove_component(ref: str, project_path: str = "") -> dict[str, Any]:
    """Delete exactly one element by full reference, then prove the result by SDF.

    This intentionally uses Proteus' native Find and Select by REF instead of
    deleting at a guessed coordinate.  Multi-unit packages such as U1:A and
    U1:B remain independent.  Any failed or ambiguous operation restores the
    timestamped backup before returning an error.
    """
    path, meta = _resolve_mutation_project(project_path)
    before_identity = _file_identity(path)
    backup = Path(_timestamped_backup(path, "remove"))
    before = parts_report()
    refs = [p["ref"] for p in before.get("parts", [])]
    wanted = str(ref).strip().casefold()
    hits = [r for r in refs if r.casefold() == wanted]
    if len(hits) != 1:
        raise ProteusError(f"删除目标必须唯一且存在: {ref!r}; 命中={hits}; 当前器件={refs}")
    target = hits[0]
    try:
        session = _gui_session()
        selection = session.delete_by_ref(target)
        _save_current_project()
        _restart_with_project(path)
        after = parts_report()
        after_refs = [p["ref"] for p in after.get("parts", [])]
        target_removed = target not in after_refs
        count_ok = len(after_refs) == len(refs) - 1
        others_ok = set(refs) - {target} == set(after_refs)
        sdf_ok = bool(after.get("sdf_path") and Path(after["sdf_path"]).is_file())
        verification = {
            "target": target,
            "target_removed": target_removed,
            "count_before": len(refs),
            "count_after": len(after_refs),
            "count_ok": count_ok,
            "others_preserved": others_ok,
            "refs_before": refs,
            "refs_after": after_refs,
            "sdf_path": after.get("sdf_path"),
            "sdf_ok": sdf_ok,
            "selection": selection,
        }
        if not (target_removed and count_ok and others_ok and sdf_ok):
            raise VerificationError("按对象删除后的 SDF/器件计数校验未通过", verification)
    except Exception as exc:
        shutil.copy2(backup, path)
        try:
            _restart_with_project(path)
        except Exception as restore_exc:
            verification = {"target": target, "backup": str(backup),
                            "restore_error": f"{type(restore_exc).__name__}: {restore_exc}"}
        else:
            verification = {"target": target, "backup": str(backup), "restored": True}
        if isinstance(exc, VerificationError) and isinstance(getattr(exc, "details", None), dict):
            verification.update(exc.details)
        raise VerificationError("按对象删除失败，已恢复备份工程", verification) from exc
    after_identity = _file_identity(path)
    return {
        "success": True,
        "deleted": True,
        "ref": target,
        "project": str(path),
        "backup": str(backup),
        "before": before,
        "after": after,
        "verification": verification,
        "verified": True,
        "file_before": before_identity,
        "file_after": after_identity,
        "file_changed": before_identity.get("sha256") != after_identity.get("sha256"),
        **meta,
    }


def _writer_for_current():
    from . import dsnwrite
    project = current_project(find_main())
    if not project:
        raise ProteusError("没有打开工程")
    return project, dsnwrite.Writer(project)


def _part_map(w):
    out = {}
    for part in w.D.parts:
        try:
            ref = w.part_object(part)["ref"]
            if ref:
                out[ref] = part
        except Exception:
            pass
    return out


def _resolve_point(w, point):
    if isinstance(point, (list, tuple)) and len(point) == 2:
        return int(round(float(point[0]))), int(round(float(point[1])))
    text = str(point).strip()
    if "," in text and "." not in text:
        a, b = text.split(",", 1)
        return int(round(float(a))), int(round(float(b)))
    ref, _, pin = text.rpartition(".")
    if not ref:
        raise ProteusError(f"无效连接点: {point}")
    if ref in _part_map(w):
        part = _part_map(w)[ref]
        dev = w.D.devices.get(part.device)
        if not dev:
            raise ProteusError(f"器件定义缺失: {part.device}")
        cands = [pd for pd in dev.pins if pd.name == pin or pd.number == pin]
        cands += [pd for pd in dev.pins if pd.name.upper() == pin.upper() or pd.number.upper() == pin.upper()]
        if not cands:
            raise ProteusError(f"{ref} 没有引脚 {pin}")
        return part.pin_xy(cands[0])
    xy = w.new_pin(ref, pin)
    if not xy:
        raise ProteusError(f"找不到新器件引脚 {ref}.{pin}")
    return xy


def _canonical_device(device: str) -> str:
    needle = str(device).strip().casefold()
    for supported in DEVICE_WHITELIST:
        if supported.casefold() == needle:
            return supported
    raise ProteusError(f"器件 {device!r} 不在 V1.0 白名单内")


def _finish_mutation(path: Path, backup: Path, operation: dict[str, Any], expected: dict[str, Any],
                     stage: str, path_meta: dict[str, Any] | None = None,
                     before_identity: dict[str, Any] | None = None) -> dict[str, Any]:
    verification = _verify_saved_project(path, expected, stage)
    result = {
        "success": True,
        "project": str(path),
        "backup": str(backup),
        "operation": operation,
        "verified": True,
        "verification": verification,
    }
    if path_meta:
        result.update(path_meta)
    if before_identity is not None:
        after_identity = _file_identity(path)
        result["file_before"] = before_identity
        result["file_after"] = after_identity
        result["file_changed"] = before_identity.get("sha256") != after_identity.get("sha256")
    return result


def _writer_for_current():
    from . import dsnwrite
    project = _safe_working_project()
    return str(project), dsnwrite.Writer(project)


def _part_map(w):
    out = {}
    for part in w.D.parts:
        try:
            ref = w.part_object(part)["ref"]
            if ref:
                out[ref] = part
        except Exception:
            pass
    return out


def _resolve_point(w, point):
    if isinstance(point, (list, tuple)) and len(point) == 2:
        return int(round(float(point[0]))), int(round(float(point[1])))
    text = str(point).strip()
    if "," in text and "." not in text:
        a, b = text.split(",", 1)
        return int(round(float(a))), int(round(float(b)))
    ref, _, pin = text.rpartition(".")
    if not ref:
        raise ProteusError(f"无效连接点: {point}")
    parts = _part_map(w)
    if ref in parts:
        part = parts[ref]
        dev = w.D.devices.get(part.device)
        if not dev:
            raise ProteusError(f"器件定义缺失: {part.device}")
        cands = [pd for pd in dev.pins if pd.name == pin or pd.number == pin]
        cands += [pd for pd in dev.pins if pd.name.upper() == pin.upper() or pd.number.upper() == pin.upper()]
        if not cands:
            raise ProteusError(f"{ref} 没有引脚 {pin}")
        return part.pin_xy(cands[0])
    xy = w.new_pin(ref, pin)
    if not xy:
        raise ProteusError(f"找不到新器件引脚 {ref}.{pin}")
    return xy


def _save_writer(w, project: str) -> dict[str, Any]:
    return w.save(project, backup=False)


def _save_existing(w, project: str) -> dict[str, Any]:
    return w.save_existing(project, backup=False)


def _generator_for_ref(w, ref: str):
    """Find a valid DCLOCK generator row, without hijacking a standard part ref."""
    rows = w.generators()
    key = str(ref).strip().casefold()
    exact = [g for g in rows if str(g.get("name", "")).casefold() == key]
    if exact:
        return exact[0]
    # A generator name is not a standard component reference.  Only use the
    # single-generator fallback when the caller did not name a normal part.
    try:
        if ref in _part_map(w):
            return None
    except Exception:
        pass
    if len(rows) == 1:
        return rows[0]
    return None


def _verify_generators(path: Path, specs: list[dict[str, Any]]) -> dict[str, Any]:
    from . import dsnwrite
    w = dsnwrite.Writer(path)
    rows = w.generators()
    checks = []
    for spec in specs:
        x, y = int(spec["x"]), int(spec["y"])
        wanted = str(spec.get("ref", "")).casefold()
        hits = [g for g in rows if int(g.get("x", 0)) == x and int(g.get("y", 0)) == y
                and (not wanted or str(g.get("name", "")).casefold() == wanted)]
        hit = hits[0] if hits else None
        slot_value = 0
        if hit and hit.get("slot"):
            slot_value = struct.unpack_from("<I", w.data, int(hit["slot"]))[0]
        checks.append({"ref": spec.get("ref", ""), "device": "DCLOCK",
                       "at": [x, y], "generator": hit, "slot": slot_value,
                       "ok": bool(hit)})
    return {"verified": all(c["ok"] for c in checks), "checks": checks, "generators": rows}


def _verify_generator_wire(path: Path, points: list[list[int]]) -> dict[str, Any]:
    """Verify DCLOCK's one-wire slot points to a real wire record in the DSN."""
    from . import dsnwrite
    w = dsnwrite.Writer(path)
    wire_offsets = []
    pos = 0
    while True:
        offset = w.data.find(dsnwrite.WIRE_PREFIX, pos)
        if offset < 0:
            break
        wire_offsets.append(offset)
        pos = offset + 1
    wanted = {(int(p[0]), int(p[1])) for p in points}
    rows = w.generators()
    checks = []
    for row in rows:
        xy = (int(row["x"]), int(row["y"]))
        if xy not in wanted:
            continue
        slot_value = struct.unpack_from("<I", w.data, int(row["slot"]))[0] if row.get("slot") else 0
        checks.append({"generator": row, "slot": slot_value, "wire_offsets": wire_offsets,
                       "ok": slot_value in wire_offsets})
    return {"verified": bool(checks) and all(c["ok"] for c in checks), "checks": checks,
            "generators": rows}


def place_component(device: str, x: float, y: float, rotation: int = 0, mirror: str = "",
                    ref: str = "", value: str = "", project_path: str = "") -> dict:
    device = _canonical_device(device)
    path, path_meta = _resolve_mutation_project(project_path)
    before_identity = _file_identity(path)
    backup = Path(_timestamped_backup(path, "place"))

    def finish(result: dict[str, Any]) -> dict[str, Any]:
        result.setdefault("success", True)
        result.setdefault("project", str(path))
        result.setdefault("backup", str(backup))
        result.update(path_meta)
        after_identity = _file_identity(path)
        result.setdefault("file_before", before_identity)
        result.setdefault("file_after", after_identity)
        result.setdefault("file_changed", before_identity.get("sha256") != after_identity.get("sha256"))
        return result

    if device == "LOGIC ANALYSER":
        if rotation or mirror:
            raise ProteusError("LOGIC ANALYSER 当前仅支持 0 度、无镜像放置")
        from . import dsnwrite
        w = dsnwrite.Writer(path)
        marker = b"\x14\x00\x10$ILOGIC ANALYSER"
        circuit = bytes(w.data).find(b"ISIS CIRCUIT FILE")
        before_count = bytes(w.data).count(marker, circuit)
        label = w.instrument(int(x), int(y), ref=ref or "LOGIC ANALYSER")
        info = _save_writer(w, str(path))
        _restart_with_project(path)
        sdf_path, text, parsed = _compile_and_export_netlist()
        hits = [part for part in parsed.get("parts", [])
                if part.get("device", "").upper() == "$ILOGIC ANALYSER"]
        if len(hits) <= before_count:
            raise VerificationError("LOGIC ANALYSER 重开后原生 SDF 未发现新增实例",
                                    {"before_count": before_count, "parts": parsed.get("parts", []),
                                     "sdf_path": str(sdf_path)})
        selected = hits[-1]
        pins = {}
        selected_ref = selected.get("ref", "")
        for net in parsed.get("nets", []):
            for node in net.get("nodes", []):
                if node.get("ref") == selected_ref and node.get("pin"):
                    pins[node["pin"]] = net.get("name", "")
        if not pins:
            raise VerificationError("LOGIC ANALYSER 原生 SDF 未返回通道引脚",
                                    {"part": selected, "sdf_path": str(sdf_path)})
        details = _verify_expected(parsed, {})
        details.update({
            "sdf_path": str(sdf_path), "project": str(path),
            "instrument": {"ref": label, "device": "$ILOGIC ANALYSER",
                           "sdf_ref": selected_ref, "pin_count": len(pins),
                           "pins": pins,
                           "template": "real Proteus 7.8 LOGIC ANALYSER object"},
            "evidence_screenshot": _evidence_screenshot("place"),
        })
        return finish({
            "success": True, "project": str(path), "backup": str(backup),
            "operation": {"placed": [{"ref": label, "device": device,
                                      "sdf_ref": selected.get("ref"),
                                      "at": [int(x), int(y)]}], **info},
            "verified": True, "verification": details, "ref": label,
            "device": device, "at": [int(x), int(y)],
        })
    if device == "DCLOCK":
        from . import dsnwrite
        w = dsnwrite.Writer(path)
        label = w.generator(int(x), int(y), label=ref or "CLOCK")
        info = _save_writer(w, str(path))
        details = _verify_saved_project(path, {"parts": []}, "place")
        generator = _verify_generators(path, [{"ref": label, "x": int(x), "y": int(y)}])
        if not generator["verified"]:
            raise VerificationError("DCLOCK 生成器对象回读校验失败", generator)
        details["generator"] = generator
        details["native_validation"] = "ISIS SDF 编译通过；DCLOCK 为 Proteus 原生不导出对象，另以 DSN generator 记录回读"
        return finish({
            "success": True, "project": str(path), "backup": str(backup),
            "operation": {"placed": [{"ref": label, "device": "DCLOCK", "at": [int(x), int(y)]}], **info},
            "verified": True, "verification": details, "ref": label, "device": "DCLOCK", "at": [int(x), int(y)],
        })
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            return finish(_gui_place_device(path, backup, device, x, y, rotation, mirror, ref, value))
        except VerificationError as exc:
            last_error = exc
            time.sleep(0.6)
    if last_error is not None:
        raise last_error
    raise ProteusError(f"无法放置器件 {device}")


def wire_points(points: list, project_path: str = "") -> dict:
    from . import dsnwrite
    path, path_meta = _resolve_mutation_project(project_path)
    before_identity = _file_identity(path)
    w = dsnwrite.Writer(path)
    backup = Path(_timestamped_backup(path))
    pts = [_resolve_point(w, p) for p in points]
    generators = w.generators()
    generator_nodes = {(int(g["x"]), int(g["y"])) for g in generators}
    unwritable = [g for g in generators if (int(g["x"]), int(g["y"])) in
                  {(int(p[0]), int(p[1])) for p in pts} and g.get("slot") is None]
    if unwritable:
        raise ProteusError("DCLOCK 属性编辑后未保留可写 wire-slot；请先连线再改属性，或重新放置 DCLOCK")
    w.wire(pts)
    info = _save_writer(w, project)
    generator_wire = any((int(p[0]), int(p[1])) in generator_nodes for p in pts)
    expected = {"wires": [] if generator_wire else [points]}
    result = _finish_mutation(path, backup, {"points": pts, "wire_requests": points, **info}, expected, "wire",
                              path_meta=path_meta, before_identity=before_identity)
    if generator_wire:
        verification = _verify_generator_wire(path, pts)
        if not verification["verified"]:
            raise VerificationError("DCLOCK 导线槽回读校验失败", verification)
        result["verification"]["generator_wire"] = verification
        result["native_validation"] = "SDF 编译通过；DCLOCK 导线另以 DSN generator wire-slot 回读"
    return result


def label_pin(target, name: str, length: int = 200, project_path: str = "") -> dict:
    from . import dsnwrite
    path, path_meta = _resolve_mutation_project(project_path)
    before_identity = _file_identity(path)
    w = dsnwrite.Writer(path)
    backup = Path(_timestamped_backup(path))
    xy = _resolve_point(w, target)
    if w.pin_at(xy) is not None:
        w.label_pin(xy, name, int(length))
        info = _save_writer(w, project)
        operation = {"target": target, "label": name, "xy": xy, "mode": "pin_stub", **info}
    else:
        change = w.label_existing(xy, name)
        info = _save_existing(w, project)
        operation = {"target": target, "label": name, "xy": xy, "mode": "existing_wire", **change, **info}
    expected = {"labels": [{"target": target, "name": name}]}
    return _finish_mutation(path, backup, operation, expected, "label",
                            path_meta=path_meta, before_identity=before_identity)


def build_circuit(parts: list | None = None, wires: list | None = None, labels: list | None = None,
                  project_path: str = "") -> dict:
    part_specs = list(parts or [])
    wire_specs = list(wires or [])
    label_specs = list(labels or [])
    for spec in part_specs:
        _canonical_device(spec["device"])


    if part_specs:
        placed = []
        backups = []
        for spec in part_specs:
            one = place_component(spec["device"], spec["x"], spec["y"], spec.get("rotation", 0),
                                  spec.get("mirror", ""), spec.get("ref", ""), spec.get("value", ""),
                                  project_path=project_path)
            placed.append(one)
            if one.get("backup"):
                backups.append(one["backup"])
        if wire_specs or label_specs:
            result = build_circuit(parts=[], wires=wire_specs, labels=label_specs, project_path=project_path)
        else:
            result = placed[-1]
        result["placed_parts"] = placed
        result["part_backups"] = backups
        result.setdefault("success", True)
        result.setdefault("verified", all(p.get("verified", False) for p in placed))
        return result
    path, path_meta = _resolve_mutation_project(project_path)
    before_identity = _file_identity(path)
    backup = Path(_timestamped_backup(path))

    gui_parts = []
    from . import dsn, dsnwrite
    design = dsn.Design(path)
    for spec in part_specs:
        device = _canonical_device(spec["device"])
        first_instance = not any(part.device.casefold() == device.casefold() for part in design.parts)
        if device in GUI_PLACE_KINDS or device not in design.devices or first_instance:
            gui_parts.append(spec)
    if gui_parts:
        for spec in gui_parts:
            device = _canonical_device(spec["device"])
            _gui_place_device(path, backup, device, spec["x"], spec["y"], spec.get("rotation", 0),
                              spec.get("mirror", ""), spec.get("ref", ""), spec.get("value", ""),
                              reopen=False)
        _save_current_project()
        _restart_with_project(path)

    w = dsnwrite.Writer(path)
    made = []
    for spec in part_specs:
        device = _canonical_device(spec["device"])
        if spec in gui_parts:
            continue
        ref = w.part(device, int(spec["x"]), int(spec["y"]), int(spec.get("rotation", 0)) % 360 * 10,
                     (1 if "x" in spec.get("mirror", "") else 0) | (2 if "y" in spec.get("mirror", "") else 0),
                     ref=spec.get("ref") or None, value=spec.get("value") or None)
        made.append({"ref": ref, "device": device, "at": [int(spec["x"]), int(spec["y"])]})
    generator_nodes = {(int(g["x"]), int(g["y"])) for g in w.generators()}
    resolved_wires = []
    for pts in wire_specs:
        resolved = [_resolve_point(w, p) for p in pts]
        resolved_wires.append(resolved)
        w.wire(resolved)
    generator_wire = any((int(p[0]), int(p[1])) in generator_nodes
                         for resolved in resolved_wires for p in resolved)
    for item in label_specs:
        xy = _resolve_point(w, item["target"])
        pin = w.pin_at(xy)
        has_wire = False
        if pin:
            slot = pin["slot"]
            if isinstance(slot, tuple):
                has_wire = slot in w.slot_patch
            else:
                import struct as _struct
                has_wire = bool(slot in w.slot_patch or _struct.unpack_from("<I", w.data, slot)[0])
        if has_wire:
            w.label_on(xy, item["name"])
        else:
            w.label_pin(xy, item["name"], int(item.get("length", 200)))
    info = _save_writer(w, str(path))

    expected = {
        "parts": [{"ref": item["ref"], "device": item["device"]} for item in made],
        "wires": [] if generator_wire else wire_specs,
        "labels": [{"target": item["target"], "name": item["name"]} for item in label_specs]
                  if not generator_wire else [],
    }
    operation = {"parts": made, "gui_parts": gui_parts, "wires": wire_specs, "labels": label_specs, **info}
    result = _finish_mutation(path, backup, operation, expected, "build",
                              path_meta=path_meta, before_identity=before_identity)
    if generator_wire:
        verification = _verify_generator_wire(path, [p for resolved in resolved_wires for p in resolved])
        if not verification["verified"]:
            raise VerificationError("DCLOCK 批量导线槽回读校验失败", verification)
        result["verification"]["generator_wire"] = verification
        result["native_validation"] = "SDF 编译通过；DCLOCK 导线另以 DSN generator wire-slot 回读"
    return result

_GUI_SESSION: Any = None


def _gui_session():
    global _GUI_SESSION
    os.environ.setdefault("PROTEUS_MCP_OUT", str(OUTPUT_ROOT))
    from . import controller
    if _GUI_SESSION is None:
        _GUI_SESSION = controller.Session()
    return _GUI_SESSION


def _save_current_project() -> None:
    main = find_main()
    if not main:
        raise ProteusError("Proteus 未运行，无法保存工程")
    _focus_window(main)
    # WM_COMMAND(308) is ignored in some ISIS 7.8 states.  Ctrl+S is the
    # verified native save shortcut and avoids silently returning with an
    # in-memory-only placement.
    win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
    win32api.keybd_event(0x53, 0, 0, 0)
    time.sleep(0.05)
    win32api.keybd_event(0x53, 0, 2, 0)
    win32api.keybd_event(win32con.VK_CONTROL, 0, 2, 0)
    time.sleep(1.2)
    for hwnd, cls, title, pid, visible in _top_windows():
        if visible and pid == _pid(main) and cls == "#32770":
            ok = _dlg_item(hwnd, 1) or _dlg_item(hwnd, 208)
            if ok:
                _click_control(ok, post=True)
                time.sleep(0.3)


def _gui_place_device(path: Path, backup: Path, device: str, x: float, y: float, rotation: int = 0,
                      mirror: str = "", ref: str = "", value: str = "", reopen: bool = True) -> dict[str, Any]:
    kind = GUI_PLACE_KINDS.get(device, "component")
    baseline: set[str] = set()
    baseline_instruments: set[tuple[str, str]] = set()
    if reopen:
        _, _, before = _compile_and_export_netlist()
        baseline = {sdf._short(part.get("ref", "")) for part in before.get("parts", [])}
        baseline_instruments = {(part.get("device", ""), part.get("raw_ref") or part.get("ref", ""))
                                for part in before.get("parts", [])}

    session = _gui_session()
    placed = session.place(device, x, y, kind=kind, rotation=rotation, mirror=mirror,
                           fields=None, report=False)
    _save_current_project()
    if not reopen:
        return {"device": device, "kind": kind, "at": [int(x), int(y)], "gui": placed}

    _restart_with_project(path)
    sdf_path, text, parsed = _compile_and_export_netlist()
    if kind == "instrument":
        wanted = "$I" + device.upper()
        new_instruments = []
        for part in parsed.get("parts", []):
            key = (part.get("device", ""), part.get("raw_ref") or part.get("ref", ""))
            if part.get("device", "").upper() == wanted and key not in baseline_instruments:
                new_instruments.append(part)
        if not new_instruments:
            raise VerificationError("GUI 放置后原生 SDF 未发现新虚拟仪器实例",
                                    {"device": device, "sdf_path": str(sdf_path),
                                     "before_instruments": sorted(baseline_instruments),
                                     "parts": parsed.get("parts", [])})
        selected = new_instruments[0]
        pins = selected.get("pins", {}) if isinstance(selected.get("pins"), dict) else selected.get("pins", [])
        details = _verify_expected(parsed, {})
        details.update({
            "sdf_path": str(sdf_path), "project": str(path),
            "instrument": {
                "device": device, "sdf_ref": selected.get("raw_ref") or selected.get("ref"),
                "pin_count": len(pins), "pins": pins,
                "note": "虚拟仪器实例和引脚来自 Proteus 原生 SDF；截图仅作真实窗口证据",
            },
            "evidence_screenshot": _evidence_screenshot("gui_place"),
        })
        return {"success": True, "project": str(path), "backup": str(backup),
                "operation": {"placed": [{"device": device,
                                          "sdf_ref": selected.get("raw_ref") or selected.get("ref"),
                                          "at": [int(x), int(y)]}], "kind": kind},
                "verified": True, "verification": details, "ref": device,
                "device": device, "at": [int(x), int(y)]}
    new_parts = []
    for part in parsed.get("parts", []):
        ref_now = sdf._short(part.get("ref", ""))
        if ref_now not in baseline and part.get("device", "").casefold() == device.casefold():
            new_parts.append({"ref": ref_now, "raw_ref": part.get("ref", ""), "device": part.get("device", "")})
    if not new_parts:
        details = {"device": device, "kind": kind, "sdf_path": str(sdf_path), "before_refs": sorted(baseline)}
        raise VerificationError("GUI 放置后原生 SDF 未发现新器件", details)

    selected = new_parts[0]
    property_changes = None
    if ref or value:
        props = {}
        if ref:
            props["REF"] = ref
        if value:
            props["VALUE"] = value
        property_changes = set_property_live(selected["ref"], props)
        if not property_changes.get("verified"):
            raise VerificationError("GUI 放置后的属性回读校验失败", property_changes)
        _save_current_project()
        _restart_with_project(path)
        sdf_path, text, parsed = _compile_and_export_netlist()
        selected["ref"] = property_changes.get("ref") or selected["ref"]

    expected = {"parts": [{"ref": selected["ref"], "device": selected["device"]}]}
    details = _verify_expected(parsed, expected)
    details["sdf_path"] = str(sdf_path)
    details["project"] = str(path)
    details["evidence_screenshot"] = _evidence_screenshot("gui_place")
    if not details["verified"]:
        raise VerificationError("GUI 放置后原生 SDF 校验未通过", details)
    return {
        "success": True,
        "project": str(path),
        "backup": str(backup),
        "operation": {"placed": new_parts, "kind": kind, "at": [int(x), int(y)], "properties": property_changes},
        "verified": True,
        "verification": details,
        "ref": selected["ref"],
        "device": selected["device"],
        "at": [int(x), int(y)],
    }
def _normalise_trigger_states(triggers: dict | None, trigger_channel: int,
                              trigger_mode: str) -> tuple[dict[int, int], dict[str, str]]:
    if triggers is None:
        triggers = {f"A{int(trigger_channel)}": trigger_mode}
    if not isinstance(triggers, dict):
        raise ProteusError("triggers 必须是 {A0..A15: any|low|rising|high|falling} 对象")
    states: dict[int, int] = {}
    labels: dict[str, str] = {}
    for raw_channel, raw_mode in triggers.items():
        key = str(raw_channel).strip().upper()
        if key.startswith("B"):
            raise ProteusError("V1.0 逻辑分析仪触发仅支持 A0-A15，总线 B0-B3 暂不纳入承诺")
        if key.startswith("A"):
            key = key[1:]
        try:
            channel = int(key)
        except ValueError:
            raise ProteusError(f"无效触发通道 {raw_channel!r}，应为 A0-A15")
        if not 0 <= channel <= 15:
            raise ProteusError(f"触发通道超出范围: {raw_channel!r}")
        if isinstance(raw_mode, int) and raw_mode in range(5):
            state = raw_mode
        else:
            mode = str(raw_mode).strip().casefold()
            state = TRIGGER_MODE_STATE.get(mode)
            if state is None:
                raise ProteusError(
                    f"无效触发模式 {raw_mode!r}；可用 any、low、rising、high、falling 或 0..4")
        states[channel] = state
        labels[f"A{channel}"] = str(raw_mode)
    return states, labels


def logic_capture(timeout: float = 20.0, capture_seconds: float = 2.0,
                  resolution: str | None = "0.5n", triggers: dict | None = None,
                  trigger_channel: int = 0, trigger_mode: str = "rising") -> dict[str, Any]:
    """Capture a real Logic Analyser waveform and require native SDF evidence."""
    trigger_states, trigger_labels = _normalise_trigger_states(
        triggers, trigger_channel, trigger_mode)
    session = _gui_session()
    capture = session.analyser_capture(timeout=timeout, capture_seconds=capture_seconds,
                                      resolution=resolution, trigger_states=trigger_states)
    inspection = inspect_project()
    analyser = next((part for part in inspection.get("components", [])
                     if part.get("device", "").upper() == "$ILOGIC ANALYSER"), None)
    if not analyser:
        raise VerificationError("原生 SDF 未发现 LOGIC ANALYSER 虚拟仪器实例",
                                {"capture": capture, "sdf_path": inspection.get("sdf_path")})
    pins = analyser.get("pins", {})
    if not pins:
        raise VerificationError("原生 SDF 中的 LOGIC ANALYSER 没有通道引脚",
                                {"capture": capture, "analyser": analyser,
                                 "sdf_path": inspection.get("sdf_path")})
    verified = bool(capture.get("waveform_visible"))
    result = {
        "success": verified,
        "project": inspection.get("project"),
        "sdf_path": inspection.get("sdf_path"),
        "capture": capture,
        "triggers": {
            "requested": trigger_labels,
            "states": {f"A{k}": v for k, v in sorted(trigger_states.items())},
            "readback": capture.get("trigger_readback"),
        },
        "instrument": {
            "ref": analyser.get("raw_ref") or analyser.get("ref"),
            "device": analyser.get("device"),
            "pin_count": len(pins),
            "pins": pins,
        },
        "native_validation": "Proteus 原生 SDF 确认仪器实例和引脚；截图来自真实 VSM Logic Analyser 窗口",
        "verified": verified,
    }
    if not verified:
        raise VerificationError("逻辑分析仪未完成真实触发采波或未检测到亮绿色波形轨迹", result)
    return result


def screenshot(target: str = "main", output_path: str = "") -> dict[str, Any]:
    main = find_main()
    if not main:
        raise ProteusError("Proteus 未运行")
    hwnd = main
    if target and target.lower() not in {"main", "window"}:
        pid = _pid(main)
        needle = target.casefold()
        for h, _cls, title, wpid, visible in _top_windows():
            if visible and wpid == pid and needle in title.casefold():
                hwnd = h
                break
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    if not output_path:
        output_path = str(OUTPUT_ROOT / f"proteus_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.png")
    path = Path(output_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    image = _capture(hwnd)
    image.save(path)
    return {"path": str(path), "width": image.width, "height": image.height, "title": win32gui.GetWindowText(hwnd)}
