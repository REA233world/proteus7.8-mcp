"""Low level Win32 plumbing for driving Proteus 8 ISIS.

Everything that can be done with window messages is done in the background.
Only canvas mouse work (placing, wiring) needs Proteus in the foreground,
because ISIS reads the real cursor position; those helpers save and restore
the user's cursor and foreground window.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as W
import os
import struct
import time

import win32api
import win32con
import win32gui
import win32process
import win32ui
from PIL import Image

U = ctypes.windll.user32
K = ctypes.windll.kernel32
# Proteus is system-DPI aware; work in physical pixels so coordinates agree.
try:
    U.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass

PDS_EXE = os.environ.get("PROTEUS_EXE", os.environ.get("PROTEUS_PDS", r"C:\Program Files (x86)\Labcenter Electronics\Proteus 8 Professional\BIN\ISIS.EXE"))

# ---- command ids (from the ISIS menu / toolbars of Proteus 8.10) -------------
CMD = {
    "new_project": 306, "open_project": 307, "save": 308, "save_as": 309, "close_project": 314,
    "undo": 336, "redo": 337, "select_all": 341, "clear_selection": 342,
    "cut": 338, "copy": 339, "paste": 340, "delete": 261,
    "redraw": 320, "toggle_grid": 327, "zoom_in": 329, "zoom_out": 330, "zoom_sheet": 331,
    "snap_10th": 326, "snap_50th": 4422, "snap_100": 8518, "snap_500": 12614,
    "annotate": 55, "erc": 57, "netlist": 59, "property_tool": 50,
    "simulate_graph": 83, "sim_log": 85, "export_graph": 86,
    "pick_parts": 208, "find_edit": 32, "find_select": 51,
}
MODE = {  # left "Mode" toolbar
    "select": 4096, "component": 4097, "junction": 4098, "label": 4099, "script": 4100,
    "bus": 4101, "subcircuit": 4102, "terminal": 4112, "pin": 4113, "graph": 4114,
    "tape": 4115, "generator": 4116, "probe": 4117, "instrument": 4118, "line": 4128,
}
ORIENT = {"cw": 277, "ccw": 276, "mirror_x": 278, "mirror_y": 279}
ANIM = {"play": 584, "step": 585, "pause": 586, "stop": 587}
DEBUG = {"play": 195, "execute": 192, "pause": 196, "stop": 197, "step": 198}
# which object-selector pane ISIS shows for each placement mode
MODE_PANE = {"component": "DEVICES", "terminal": "TERMINALS", "generator": "GENERATORS",
             "instrument": "INSTRUMENTS", "probe": "PROBES",
             "pin": "PINS", "graph": "GRAPHS"}


class ProteusError(RuntimeError):
    pass


# ---- window discovery ------------------------------------------------------
def _children(h):
    out = []
    win32gui.EnumChildWindows(h, lambda c, _: out.append(c), None)
    return out


def text(h) -> str:
    n = win32gui.SendMessage(h, win32con.WM_GETTEXTLENGTH, 0, 0)
    b = ctypes.create_unicode_buffer(n + 1)
    U.SendMessageW(h, win32con.WM_GETTEXT, n + 1, b)
    return b.value


def find_main():
    hits = []

    def cb(h, _):
        cls = win32gui.GetClassName(h)
        title = win32gui.GetWindowText(h)
        if win32gui.IsWindowVisible(h) and cls.startswith("LX_ISIS_") and "ISIS Professional" in title and "NETLIST" not in title.upper():
            hits.append(h)
    win32gui.EnumWindows(cb, None)
    return hits[0] if hits else None


class Proteus:
    """Handles to one running PDS.EXE main window."""

    def __init__(self, main):
        self.main = main
        self._last_sim = "unknown"
        self.refresh()

    def refresh(self):
        kids = _children(self.main)
        cls = {c: win32gui.GetClassName(c) for c in kids}
        self.canvas = None
        best = 0
        for c in kids:  # the schematic canvas is the biggest OwnDC child
            if cls[c] == "LX_ISIS_OwnDC":
                l, t, r, b = win32gui.GetWindowRect(c)
                if (r - l) * (b - t) > best:
                    best, self.canvas = (r - l) * (b - t), c
        self.toolbars = {}
        for c in kids:
            if cls[c] == "ToolbarWindow32":
                p = win32gui.GetParent(c)
                self.toolbars[win32gui.GetWindowText(p) or hex(p)] = c
        self.panes = {}
        for c in kids:
            t = win32gui.GetWindowText(c)
            if cls[c] == "LX_ISIS_DClkNoDC" and t.isupper():
                for k in _children(c):
                    if win32gui.GetClassName(k) == "ListBox":
                        self.panes[t] = k
        # status bar: the coordinate readout is the wide window right of "Root sheet"
        sb = [c for c in kids if cls[c] == "LX_ISIS_NoDC" and win32gui.GetParent(c) and
              win32gui.GetClassName(win32gui.GetParent(c)) == "ReBarWindow32"]
        sb = [c for c in sb if not win32gui.GetWindowText(c)]
        self.status_cells = sorted(sb, key=lambda c: win32gui.GetWindowRect(c)[0])
        if not self.canvas:
            raise ProteusError("Schematic canvas not found - is the Schematic Capture tab open?")

    # ---- simple state ----
    @property
    def title(self):
        return win32gui.GetWindowText(self.main)

    @property
    def pid(self):
        return win32process.GetWindowThreadProcessId(self.main)[1]

    def command(self, cid, wait=0.3, post=False):
        f = win32gui.PostMessage if post else win32gui.SendMessage
        f(self.main, win32con.WM_COMMAND, cid, 0)
        if cid == DEBUG["play"]:
            self._last_sim = "running"
        elif cid == DEBUG["execute"]:
            self._last_sim = "running"
        elif cid == DEBUG["pause"]:
            self._last_sim = "paused"
        elif cid == DEBUG["stop"]:
            self._last_sim = "stopped"
        time.sleep(wait)

    def toolbar_command(self, toolbar_title, cid, wait=0.3):
        tb = self.toolbars.get(toolbar_title)
        if not tb:
            raise ProteusError(f"toolbar {toolbar_title!r} not found")
        win32gui.SendMessage(win32gui.GetParent(tb), win32con.WM_COMMAND, cid, tb)
        time.sleep(wait)

    def button_checked(self, toolbar_title, cid):
        return bool(win32gui.SendMessage(self.toolbars[toolbar_title], 0x40A, cid, 0))

    def set_mode(self, mode):
        self.toolbar_command("Mode", MODE[mode])
        self.refresh()
        pane = MODE_PANE.get(mode)
        if self.button_checked("Mode", MODE[mode]) and (not pane or self.list_items(pane)):
            return
        # Some ISIS builds expose the virtual-instrument/generator panes
        # correctly but leave the toolbar button state stale.  UI Automation
        # click is the authoritative fallback.
        names = {
            "select": "选择模式", "component": "元件模式", "junction": "结点模式",
            "label": "连线标号模式", "script": "文字脚本模式", "bus": "总线模式",
            "subcircuit": "子电路模式", "terminal": "终端模式", "pin": "器件引脚模式",
            "graph": "图表模式", "tape": "录音机模式", "generator": "激励源模式",
            "probe": "电压探针模式", "instrument": "虚拟仪器模式",
            "line": "2D 图形直线模式",
        }
        try:
            import time
            import uiautomation as auto
            root = auto.ControlFromHandle(self.main)
            control = root.RadioButtonControl(Name=names[mode])
            if not control.Exists(1):
                raise ProteusError(f"mode control {names[mode]!r} not found")
            # UIAutomation's element-level Click is ignored by ISIS' owner-drawn
            # mode toolbar.  A physical click at the reported screen rectangle
            # is the reliable fallback (verified on Proteus 7.8 SP2).
            rect = control.BoundingRectangle
            auto.Click((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
            time.sleep(0.8)
            self.refresh()
        except Exception as exc:
            raise ProteusError(f"could not switch to {mode} mode: {exc}") from exc
        pane = MODE_PANE.get(mode)
        if self.button_checked("Mode", MODE[mode]) or (pane and self.list_items(pane)):
            return
        raise ProteusError(f"could not switch to {mode} mode")

    def list_items(self, pane="DEVICES"):
        lb = self.panes.get(pane)
        if not lb:
            return []
        out = []
        for i in range(win32gui.SendMessage(lb, win32con.LB_GETCOUNT, 0, 0)):
            n = win32gui.SendMessage(lb, win32con.LB_GETTEXTLEN, i, 0)
            b = ctypes.create_unicode_buffer(n + 1)
            U.SendMessageW(lb, win32con.LB_GETTEXT, i, b)
            out.append(b.value)
        return out

    def select_item(self, pane, name):
        items = self.list_items(pane)
        if name not in items:
            low = [i.lower() for i in items]
            if name.lower() not in low:
                raise ProteusError(f"{name!r} not in {pane} list: {items}")
            name = items[low.index(name.lower())]
        lb = self.panes[pane]
        i = items.index(name)
        win32gui.SendMessage(lb, win32con.LB_SETCURSEL, i, 0)
        par = win32gui.GetParent(lb)
        win32gui.SendMessage(par, win32con.WM_COMMAND, (win32con.LBN_SELCHANGE << 16) | U.GetDlgCtrlID(lb), lb)
        time.sleep(0.2)
        return name

    def _status_text(self) -> str:
        """OCR the real ISIS status cells; owner-drawn menu flags are unreliable."""
        try:
            import numpy as np
            from PIL import Image
            from . import coords
            images = [capture(c).convert("RGB") for c in self.status_cells[:2]]
            if not images:
                return ""
            width = sum(im.width for im in images)
            height = max(im.height for im in images)
            canvas = Image.new("RGB", (width, height))
            x = 0
            for im in images:
                canvas.paste(im, (x, 0))
                x += im.width
            canvas = canvas.resize((canvas.width * 2, canvas.height * 2))
            result, _ = coords.ocr()(np.array(canvas))
            return " ".join(str(row[1]) for row in (result or [])).strip()
        except Exception:
            return ""

    def sim_state(self):
        """running / paused / stopped, read from the real ISIS status bar."""
        status_text = self._status_text()
        upper = status_text.upper()
        if "ANIMATING" in upper or "RUNNING" in upper or "仿真中" in status_text:
            state = "running"
        elif "PAUSED" in upper or "暂停" in status_text:
            state = "paused"
        elif ("STOPPED" in upper or "实时仿真停止" in status_text or
              "NO MESSAGES" in upper and not self.menu_stop_enabled()):
            state = "stopped"
        else:
            # Fallback for a window whose owner-drawn cells cannot be read.
            if not self.menu_stop_enabled():
                state = "stopped"
            elif self._last_sim in {"running", "paused"}:
                state = self._last_sim
            else:
                m = win32gui.GetMenu(self.main)
                for i in range(win32gui.GetMenuItemCount(m)):
                    sub = win32gui.GetSubMenu(m, i)
                    if sub:
                        win32gui.SendMessage(self.main, 0x0117, sub, i)
                enabled = lambda cid: not (U.GetMenuState(m, cid, 0) & 3)
                state = "running" if enabled(DEBUG["pause"]) else (
                    "paused" if enabled(DEBUG["stop"]) else "stopped")
        self._last_sim = state
        return state

    def menu_stop_enabled(self) -> bool:
        m = win32gui.GetMenu(self.main)
        for i in range(win32gui.GetMenuItemCount(m)):
            sub = win32gui.GetSubMenu(m, i)
            if sub:
                win32gui.SendMessage(self.main, 0x0117, sub, i)
        return not bool(U.GetMenuState(m, DEBUG["stop"], 0) & 3)



def attach(launch_path=None, timeout=60) -> Proteus:
    h = find_main()
    if h:
        return Proteus(h)
    if not launch_path:
        raise ProteusError("Proteus is not running (pass a project path to launch it)")
    os.startfile(PDS_EXE) if launch_path is True else win32api.ShellExecute(0, "open", PDS_EXE, f'"{launch_path}"', None, 1)
    t = time.time()
    while time.time() - t < timeout:
        time.sleep(1)
        h = find_main()
        if h:
            time.sleep(1.5)
            return Proteus(h)
    raise ProteusError("timed out waiting for Proteus to start")


# ---- dialogs ---------------------------------------------------------------
def wait_window(pred, timeout=10.0, interval=0.15):
    t = time.time()
    while time.time() - t < timeout:
        hits = []

        def cb(h, _):
            if win32gui.IsWindowVisible(h) and pred(h):
                hits.append(h)
        win32gui.EnumWindows(cb, None)
        if hits:
            return hits[0]
        time.sleep(interval)
    return None


def wait_dialog(title_part, pid=None, timeout=10.0, cls=None):
    def pred(h):
        if title_part not in win32gui.GetWindowText(h):
            return False
        if cls and win32gui.GetClassName(h) != cls:
            return False
        return pid is None or win32process.GetWindowThreadProcessId(h)[1] == pid
    return wait_window(pred, timeout)


def dialogs_of(pid):
    out = []

    def cb(h, _):
        if (win32gui.IsWindowVisible(h) and win32process.GetWindowThreadProcessId(h)[1] == pid
                and win32gui.GetClassName(h) in ("#32770", "QWidget")):
            out.append((h, win32gui.GetWindowText(h)))
    win32gui.EnumWindows(cb, None)
    return out


def dlg_item(d, cid):
    return U.GetDlgItem(d, cid)


def click_button(d, cid):
    win32gui.SendMessage(dlg_item(d, cid), win32con.BM_CLICK, 0, 0)


def set_text(h, s):
    U.SendMessageW(h, win32con.WM_SETTEXT, 0, ctypes.c_wchar_p(s))


def find_child(d, cls=None, cid=None, title=None):
    for c in _children(d):
        if cls and win32gui.GetClassName(c) != cls:
            continue
        if cid is not None and U.GetDlgCtrlID(c) != cid:
            continue
        if title is not None and title not in win32gui.GetWindowText(c):
            continue
        return c
    return None


def file_dialog_set(d, path):
    """Fill the standard Win32 save/open dialog and accept it."""
    e = None
    cb = find_child(d, cls="ComboBoxEx32") or find_child(d, cls="ComboBox", cid=1148)
    if cb:
        e = find_child(cb, cls="Edit")
    if not e:
        e = find_child(d, cls="Edit", cid=1148) or find_child(d, cls="Edit")
    if not e:
        raise ProteusError("edit box of the file dialog not found")
    set_text(e, path)
    time.sleep(0.1)
    win32gui.PostMessage(d, win32con.WM_COMMAND, 1, 0)


def post_key(h, vk, char=False):
    try:
        if char:
            win32gui.PostMessage(h, win32con.WM_CHAR, vk, 0)
        else:
            win32gui.PostMessage(h, win32con.WM_KEYDOWN, vk, 0)
            time.sleep(0.02)
            win32gui.PostMessage(h, win32con.WM_KEYUP, vk, 0xC0000001)
    except win32gui.error:  # window closed by the key (e.g. Enter on a dialog)
        pass
    time.sleep(0.03)


def post_text(h, s):
    for ch in s:
        post_key(h, ord(ch), char=True)


# ---- capture -----------------------------------------------------------------
def capture(h) -> Image.Image:
    """PrintWindow capture: works while the window is covered by other windows."""
    l, t, r, b = win32gui.GetWindowRect(h)
    w, hgt = r - l, b - t
    hdc = win32gui.GetWindowDC(h)
    dc = win32ui.CreateDCFromHandle(hdc)
    mem = dc.CreateCompatibleDC()
    bm = win32ui.CreateBitmap()
    bm.CreateCompatibleBitmap(dc, w, hgt)
    mem.SelectObject(bm)
    U.PrintWindow(h, mem.GetSafeHdc(), 2)
    info = bm.GetInfo()
    im = Image.frombuffer("RGB", (info["bmWidth"], info["bmHeight"]), bm.GetBitmapBits(True), "raw", "BGRX", 0, 1)
    win32gui.DeleteObject(bm.GetHandle())
    mem.DeleteDC()
    dc.DeleteDC()
    win32gui.ReleaseDC(h, hdc)
    return im.copy()


def composite_capture(h) -> Image.Image:
    """Capture a window and paint every child separately on top (instrument popups draw their
    traces into child windows that PrintWindow on the parent leaves blank)."""
    im = capture(h)
    l, t, _, _ = win32gui.GetWindowRect(h)
    for c in _children(h):
        if not win32gui.IsWindowVisible(c):
            continue
        cl, ct, cr, cb = win32gui.GetWindowRect(c)
        if cr - cl < 2 or cb - ct < 2:
            continue
        try:
            im.paste(capture(c), (cl - l, ct - t))
        except Exception:
            pass
    return im


def client_capture(h) -> Image.Image:
    """Capture only the client area of a child window (e.g. the canvas)."""
    im = capture(h)
    l, t, _, _ = win32gui.GetWindowRect(h)
    cx, cy = win32gui.ClientToScreen(h, (0, 0))
    _, _, cw, ch = win32gui.GetClientRect(h)
    return im.crop((cx - l, cy - t, cx - l + cw, cy - t + ch))


# ---- foreground input --------------------------------------------------------
class Foreground:
    """Context manager: bring Proteus to front, restore user's window + cursor."""

    def __init__(self, p: Proteus):
        self.p = p

    def __enter__(self):
        self.prev = win32gui.GetForegroundWindow()
        self.cursor = win32api.GetCursorPos()
        win32gui.ShowWindow(self.p.main, win32con.SW_RESTORE)
        win32gui.BringWindowToTop(self.p.main)
        win32gui.BringWindowToTop(self.p.main)
        time.sleep(0.4)
        l, t, r, b = win32gui.GetWindowRect(self.p.main)
        if r - l < 800 or b - t < 600:
            win32gui.SetWindowPos(self.p.main, win32con.HWND_TOP, 30, 30, 1600, 900,
                                  win32con.SWP_SHOWWINDOW)
            time.sleep(0.4)
        me = K.GetCurrentThreadId()
        tid = win32process.GetWindowThreadProcessId(self.p.main)[0]
        attached = bool(U.AttachThreadInput(me, tid, True))
        try:
            try:
                win32gui.SetForegroundWindow(self.p.main)
            except Exception:
                pass
            try:
                win32gui.SetActiveWindow(self.p.main)
            except Exception:
                pass
            try:
                win32gui.SetFocus(self.p.canvas)
            except Exception:
                pass
        finally:
            if attached:
                U.AttachThreadInput(me, tid, False)
        time.sleep(0.35)
        # Windows may deny foreground activation to a background MCP worker.
        # Keep ISIS topmost and activate it with a harmless title-bar click.
        try:
            win32gui.SetWindowPos(self.p.main, win32con.HWND_TOPMOST, 0, 0, 0, 0,
                                  win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW)
            l, t, r, _ = win32gui.GetWindowRect(self.p.main)
            win32api.SetCursorPos((l + max(80, (r - l) // 2), t + 14))
            time.sleep(0.15)
            win32api.mouse_event(2, 0, 0, 0, 0)
            time.sleep(0.04)
            win32api.mouse_event(4, 0, 0, 0, 0)
            time.sleep(0.5)
            win32gui.SetFocus(self.p.canvas)
        except Exception:
            pass
        return self

    def __exit__(self, *a):
        try:
            win32api.SetCursorPos(self.cursor)
        except Exception:
            pass
        try:
            win32gui.SetWindowPos(self.p.main, win32con.HWND_NOTOPMOST, 0, 0, 0, 0,
                                  win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW)
        except Exception:
            pass
        if self.prev and self.prev != self.p.main and win32gui.IsWindow(self.prev):
            try:
                win32api.keybd_event(0x12, 0, 0, 0)
                win32api.keybd_event(0x12, 0, 2, 0)
                win32gui.SetForegroundWindow(self.prev)
            except Exception:
                pass

    # all coordinates are canvas client pixels (physical)
    def move(self, x, y, steps=3):
        sx, sy = win32gui.ClientToScreen(self.p.canvas, (int(x), int(y)))
        cx, cy = win32api.GetCursorPos()
        for i in range(1, steps + 1):
            win32api.SetCursorPos((cx + (sx - cx) * i // steps, cy + (sy - cy) * i // steps))
            time.sleep(0.02)
        time.sleep(0.05)

    def click(self, x, y, button="left", double=False, settle=0.25):
        self.move(x, y)
        down, up = (2, 4) if button == "left" else (8, 16)
        for _ in range(2 if double else 1):
            win32api.mouse_event(down, 0, 0, 0, 0)
            time.sleep(0.04)
            win32api.mouse_event(up, 0, 0, 0, 0)
            time.sleep(0.06)
        time.sleep(settle)

    def key(self, vk):
        win32api.keybd_event(vk, 0, 0, 0)
        time.sleep(0.03)
        win32api.keybd_event(vk, 0, 2, 0)
        time.sleep(0.05)


# ---- remote process memory (for toolbar enumeration) ------------------------
def toolbar_buttons(p: Proteus, tb):
    ph = K.OpenProcess(0x1F0FFF, 0, p.pid)
    K.VirtualAllocEx.restype = ctypes.c_void_p
    mem = K.VirtualAllocEx(ph, 0, 4096, 0x3000, 4)
    out = []
    try:
        for i in range(win32gui.SendMessage(tb, 0x418, 0, 0)):
            U.SendMessageW(tb, 0x417, i, ctypes.c_void_p(mem))
            b = ctypes.create_string_buffer(20)
            r = ctypes.c_size_t()
            K.ReadProcessMemory(ph, ctypes.c_void_p(mem), b, 20, ctypes.byref(r))
            out.append(struct.unpack("<ii", b.raw[:8])[1])
    finally:
        K.VirtualFreeEx(ph, ctypes.c_void_p(mem), 0, 0x8000)
        K.CloseHandle(ph)
    return out


def menu_tree(h):
    """Return [(path, id)] for every item of the window's menu bar."""
    out = []

    def walk(m, prefix):
        for i in range(win32gui.GetMenuItemCount(m)):
            b = ctypes.create_unicode_buffer(256)
            U.GetMenuStringW(m, i, b, 256, 0x400)
            name = b.value.split("\t")[0].replace("&", "").strip()
            sub = win32gui.GetSubMenu(m, i)
            if sub:
                walk(sub, prefix + name + "/")
            elif name:
                out.append((prefix + name, U.GetMenuItemID(m, i)))
    m = win32gui.GetMenu(h)
    if m:
        walk(m, "")
    return out


# ---- generic dialog field access ------------------------------------------------
def dialog_fields(d):
    """Map caption text -> control for visible edits/combos/checkboxes of a dialog.

    The caption of an edit is the visible Static/Button whose box sits left of it
    on the same row (ISIS dialogs are laid out that way)."""
    ctrls = [c for c in _children(d) if win32gui.IsWindowVisible(c)]
    caps = []
    edits = []
    checks = []
    for c in ctrls:
        cls = win32gui.GetClassName(c)
        t = win32gui.GetWindowText(c)
        style = win32gui.GetWindowLong(c, win32con.GWL_STYLE)
        if cls == "Edit" and not t.startswith("\x87"):
            edits.append(c)
        elif cls == "Edit":
            edits.append(c)
        elif cls == "ComboBox":
            edits.append(c)
        if cls in ("Static", "Button") and t and not t.startswith(("\x97", "\x93", "\x82", "\x9d")):
            caps.append((c, t))
            if cls == "Button" and (style & 0xF) in (2, 3, 4, 5, 6, 9):  # check boxes and radios
                checks.append((c, t))
    out = {}
    for e in edits:
        el, et, er, eb = win32gui.GetWindowRect(e)
        if win32gui.GetClassName(win32gui.GetParent(e)) == "ComboBox":
            continue
        ecy = (et + eb) / 2
        best, bd = None, 1e9
        for c, t in caps:
            l, tt, r, b = win32gui.GetWindowRect(c)
            if r <= el + 4 and tt - 6 <= ecy <= b + 6:
                dist = el - r
                if dist < bd:
                    best, bd = t, dist
        if not best:  # caption above the box
            for c, t in caps:
                l, tt, r, b = win32gui.GetWindowRect(c)
                if 0 <= et - b <= 30 and l - 10 <= el <= r and et - b < bd:
                    best, bd = t, et - b
        if best:
            key = best.replace("&", "").strip()
            out.setdefault(key, e)
    return out, {t.replace("&", "").strip(): c for c, t in checks}


def type_into(e, value):
    """Replace the contents of an edit/combobox as if typed (sends change notifications)."""
    if win32gui.GetClassName(e) == "ComboBox":
        inner = find_child(e, cls="Edit")
        if inner:
            e = inner
        else:  # drop-down list: select by text
            i = U.SendMessageW(e, win32con.CB_FINDSTRINGEXACT, -1, ctypes.c_wchar_p(str(value)))
            if i < 0:
                raise ProteusError(f"{value!r} is not an option of that list")
            win32gui.SendMessage(e, win32con.CB_SETCURSEL, i, 0)
            par = win32gui.GetParent(e)
            win32gui.SendMessage(par, win32con.WM_COMMAND, (win32con.CBN_SELCHANGE << 16) | U.GetDlgCtrlID(e), e)
            return
    win32gui.SendMessage(e, win32con.EM_SETSEL, 0, -1)
    win32gui.SendMessage(e, win32con.WM_CHAR, 8, 0)  # backspace clears the selection
    for ch in str(value):
        win32gui.SendMessage(e, win32con.WM_CHAR, ord(ch), 0)


def set_check(c, on):
    st = win32gui.SendMessage(c, win32con.BM_GETCHECK, 0, 0)
    style = win32gui.GetWindowLong(c, win32con.GWL_STYLE) & 0xF
    if style in (4, 9):  # radio
        if on and not st:
            win32gui.SendMessage(c, win32con.BM_CLICK, 0, 0)
        return
    if bool(st) != bool(on):
        win32gui.SendMessage(c, win32con.BM_CLICK, 0, 0)


def find_button(d, caption):
    cap = caption.replace("&", "").strip().lower()
    for c in _children(d):
        if win32gui.GetClassName(c) == "Button" and win32gui.IsWindowVisible(c) and \
                win32gui.GetWindowText(c).replace("&", "").strip().lower() == cap:
            return c
    return None


class Unminimized:
    """If the window is minimized, restore it fully transparent and click-through without
    activating it (so PrintWindow can render it), then minimize it again. The user sees nothing."""

    def __init__(self, h):
        self.h = h
        self.ex = None

    def __enter__(self):
        if win32gui.IsIconic(self.h):
            self.ex = win32gui.GetWindowLong(self.h, win32con.GWL_EXSTYLE)
            win32gui.SetWindowLong(self.h, win32con.GWL_EXSTYLE,
                                   self.ex | win32con.WS_EX_LAYERED | win32con.WS_EX_TRANSPARENT)
            win32gui.SetLayeredWindowAttributes(self.h, 0, 0, win32con.LWA_ALPHA)
            win32gui.ShowWindow(self.h, win32con.SW_SHOWNOACTIVATE)
            time.sleep(0.8)
        return self

    def __exit__(self, *exc):
        if self.ex is not None:
            win32gui.ShowWindow(self.h, win32con.SW_SHOWMINNOACTIVE)
            time.sleep(0.2)
            win32gui.SetWindowLong(self.h, win32con.GWL_EXSTYLE, self.ex)
        return False
