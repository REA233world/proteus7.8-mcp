"""High level Proteus operations used by the MCP server."""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import tempfile
import time
from pathlib import Path

import win32api
import win32con
import win32gui
import win32process

from . import coords, dsn, dsnwrite, sdf, win

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "templates" / "blank.pdsprj"
SCHEMATIC_TAB = 8511  # global toolbar: Schematic Capture
CLOSE_PROJECT = 518
CMD_LOGIC_ANALYSER = 553  # Debug > 4. VSM Logic Analyser
SHOTS = Path(os.environ.get("PROTEUS_MCP_OUT", ROOT / "output"))


class Session:
    def __init__(self):
        self.p: win.Proteus | None = None
        self.view: coords.ViewMap | None = None
        self.view_key = None
        self.project: str | None = None

    # ---------------------------------------------------------------- basics
    def proteus(self, launch=None) -> win.Proteus:
        if self.p and win32gui.IsWindow(self.p.main):
            try:
                self.p.refresh()
                return self.p
            except win.ProteusError:
                pass
        main = win.find_main()
        if main and " - Schematic Capture" not in win32gui.GetWindowText(main) and                 win32gui.GetWindowText(main).count(" - ") == 1:
            # a project is open but its schematic tab is not: open it (global toolbar button)
            win32gui.PostMessage(main, win32con.WM_COMMAND, SCHEMATIC_TAB, 0)
            time.sleep(2.5)
        self.p = win.attach(launch)
        self.view = None
        return self.p

    @staticmethod
    def is_file_dialog(h):
        return win.find_child(h, cls="ComboBoxEx32") is not None or win.find_child(h, cls="DirectUIHWND") is not None

    def wait_file_dialog(self, timeout=15, save_changes=False):
        p = self.proteus()
        t = time.time()
        while time.time() - t < timeout:
            for h, title in win.dialogs_of(p.pid):
                if win32gui.GetClassName(h) == "#32770" and self.is_file_dialog(h):
                    time.sleep(0.2)
                    return h
            self.close_popups(accept=save_changes)
            time.sleep(0.2)
        raise win.ProteusError("file dialog did not appear")

    def close_popups(self, accept=False):
        """Dismiss stray message boxes owned by Proteus (never file dialogs). Returns their texts."""
        p = self.proteus()
        out = []
        for h, title in win.dialogs_of(p.pid):
            if win32gui.GetClassName(h) != "#32770" or self.is_file_dialog(h):
                continue
            if title in ("Netlist Compiler",):
                continue
            msg = " | ".join(win.text(c) for c in win._children(h)
                             if win32gui.GetClassName(c) == "Static" and "=" not in win.text(c)[:3])
            out.append(f"{title}: {msg}".strip())
            ids = ([208, 1, 6] if accept else [209, 2, 7]) + [208, 1, 2]
            for cid in ids:
                b = win.dlg_item(h, cid)
                if b:
                    win.click_button(h, cid)
                    break
            time.sleep(0.3)
        return out

    def current_project(self):
        p = self.proteus()
        try:
            from . import local_core as _local_core
            project = _local_core.current_project(p.main)
            if project:
                self.project = project
                return project
        except Exception:
            pass
        return self.project

    def _ensure_schematic(self):
        """Return a handle whose schematic canvas is present; restore root sheet if needed."""
        try:
            return self.proteus()
        except win.ProteusError:
            main = win.find_main()
            if not main:
                raise
            win32gui.PostMessage(main, win32con.WM_COMMAND, 448, 0)
            time.sleep(1.8)
            self.p = None
            return self.proteus()

    def status(self):
        p = self.proteus()
        return {
            "title": p.title,
            "project": self.current_project(),
            "simulation": p.sim_state(),
            "devices_in_selector": p.list_items("DEVICES"),
            "dialogs": [t for _, t in win.dialogs_of(p.pid)],
            "view_calibrated": bool(self.view),
        }

    # -------------------------------------------------------------- projects
    def open(self, path):
        path = str(Path(path).resolve())
        if not os.path.exists(path):
            raise win.ProteusError(f"{path} does not exist")
        if not win.find_main():
            self.p = win.attach(path)
        else:
            p = self.proteus()
            p.command(win.CMD["open_project"], post=True, wait=0.5)
            # a "save changes?" prompt may come first -> answer No
            d = self.wait_file_dialog(save_changes=False)
            win.file_dialog_set(d, path)
            self._wait_title(Path(path).stem)
        self.project = path
        self.view = None
        return self.status()

    def _wait_title(self, stem, timeout=30):
        t = time.time()
        while time.time() - t < timeout:
            time.sleep(0.5)
            self.close_popups(accept=True)
            p = self.proteus()
            if p.title.lower().startswith(stem.lower() + " -"):
                time.sleep(1)
                p.refresh()
                return
        raise win.ProteusError(f"project {stem} did not finish loading (title: {self.proteus().title})")

    def new(self, path, open_it=True):
        path = Path(path).resolve()
        if path.suffix.lower() != ".pdsprj":
            path = path.with_suffix(".pdsprj")
        if path.exists():
            raise win.ProteusError(f"{path} already exists")
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(TEMPLATE, path)
        return self.open(path) if open_it else {"created": str(path)}

    def save(self, path=None):
        p = self.proteus()
        if not path:
            # WM_COMMAND(308) is unreliable for this ISIS build when invoked
            # from a background MCP worker.  Ctrl+S is the verified native
            # save path; callers still reopen and inspect the saved DSN.
            with win.Foreground(p):
                win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
                win32api.keybd_event(0x53, 0, 0, 0)
                time.sleep(0.05)
                win32api.keybd_event(0x53, 0, 2, 0)
                win32api.keybd_event(win32con.VK_CONTROL, 0, 2, 0)
            time.sleep(1.0)
            self.close_popups(accept=True)
            return self.current_project()
        path = str(Path(path).resolve())
        p.command(win.CMD["save_as"], post=True, wait=0.5)
        d = self.wait_file_dialog()
        win.file_dialog_set(d, path)
        time.sleep(1.0)
        self.close_popups(accept=True)  # overwrite?
        self._wait_title(Path(path).stem)
        self.project = path
        return path

    # -------------------------------------------------------------- netlist
    def netlist(self):
        p = self.proteus()
        out = Path(tempfile.gettempdir()) / f"proteus_mcp_{os.getpid()}.SDF"
        if out.exists():
            out.unlink()
        p.command(win.CMD["netlist"], post=True, wait=0.3)
        d = win.wait_dialog("Netlist Compiler", p.pid, timeout=10, cls="#32770")
        if not d:
            raise win.ProteusError("Netlist Compiler dialog did not appear")
        for cid in (513, 1025, 1537, 2049, 2560):  # File, Logical, Whole design, Flatten, SDF
            win.click_button(d, cid)
        win32gui.PostMessage(d, win32con.WM_COMMAND, 1, 0)
        f = self.wait_file_dialog()  # titled "Complile Netlist" (sic)
        win.file_dialog_set(f, str(out))
        t = time.time()
        while time.time() - t < 15 and not out.exists():
            time.sleep(0.2)
        time.sleep(0.3)
        self.close_popups(accept=True)
        if not out.exists():
            raise win.ProteusError("netlist was not written")
        text = out.read_text(encoding="latin-1")
        return sdf.parse(text), text

    def design(self, save=True):
        """Parts with absolute pin coordinates (saves the project first)."""
        if save:
            self.save()
        path = self.current_project()
        D = dsn.Design(path)
        nl, _ = self.netlist()
        D.assign_refs(sdf.eid_map(nl))
        return D, nl

    def parts_report(self, D: dsn.Design):
        out = []
        for part in D.parts:
            dev = D.devices.get(part.device)
            pins = {}
            if dev:
                for pd in dev.pins:
                    key = pd.name if pd.name else pd.number
                    if pd.elec == 7 and not pd.number:  # hidden power pins of gates
                        continue
                    pins[key] = {"xy": part.pin_xy(pd), "num": pd.number, "type": dsn.ELEC.get(pd.elec, pd.elec)}
            out.append({"ref": sdf._short(part.ref) if part.ref else f"#eid{part.eid}", "device": part.device, "xy": (part.x, part.y),
                        "rotation": -part.rot10 / 10 if part.rot10 else 0, "mirror": part.mirror, "pins": pins})
        return out

    # -------------------------------------------------------------- view
    def ensure_view(self, fg):
        p = self.proteus()
        _, _, cw, ch = win32gui.GetClientRect(p.canvas)
        key = (cw, ch, p.title)
        # F8 is the actual Zoom Whole Sheet shortcut.  WM_COMMAND(331) is
        # silently ignored by this ISIS build and leaves the calibration map
        # stale when the user has panned or zoomed.
        fg.key(win32con.VK_F8)
        time.sleep(0.8)
        if self.view and self.view_key == key:
            return self.view
        cache = SHOTS / "calibration.json"
        skey = f"{cw}x{ch}|{p.title}"
        try:
            data = json.loads(cache.read_text())
        except Exception:
            data = {}
        # Calibration can become stale after window activation or sheet zoom.
        # Prefer a fresh calibration, but fall back to an exact-title cached map
        # when ISIS temporarily stops painting the status coordinate cell.
        try:
            self.view, obs = coords.calibrate(p, fg)
            data[skey] = self.view.as_dict()
            SHOTS.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(data, indent=1))
            self.view_key = key
            self.calibration_cached = False
            return self.view
        except win.ProteusError as exc:
            cached = data.get(skey)
            cached_from = p.title
            if not cached:
                # ISIS occasionally stops painting the coordinate readout
                # while the sheet itself remains at the same whole-sheet zoom.
                # Reuse the most recent map for the same countdown-family
                # window and canvas size; callers still verify the object/dialog.
                family = p.title.split(" - ", 1)[0].split("_", 1)[0].casefold()
                matches = [(k, v) for k, v in data.items()
                           if tuple(v.get("canvas", ())) == (cw, ch)
                           and k.split("|", 1)[-1].split(" - ", 1)[0].split("_", 1)[0].casefold() == family]
                if matches:
                    cached_from, cached = matches[-1]
                else:
                    # Last-resort GUI fallback: the caller verifies the exact
                    # dialog title before changing anything.
                    same_size = [(k, v) for k, v in data.items()
                                 if tuple(v.get("canvas", ())) == (cw, ch)]
                    if same_size:
                        cached_from, cached = same_size[-1]
            if cached and tuple(cached.get("canvas", ())) == (cw, ch):
                self.view = coords.ViewMap(cached["ax"], cached["bx"], cached["ay"], cached["by"],
                                           tuple(cached["canvas"]))
                self.view_key = key
                self.calibration_cached = True
                self.calibration_warning = str(exc)
                self.calibration_cached_from = cached_from
                return self.view
            raise

    def px(self, x, y):
        return self.view.to_px(x, y)

    # -------------------------------------------------------------- devices
    @staticmethod
    def _click_task_dialog_button(hwnd, labels):
        try:
            import uiautomation as auto
            root = auto.ControlFromHandle(hwnd)
            nodes = []
            def walk(c):
                nodes.append(c)
                for ch in c.GetChildren():
                    walk(ch)
            walk(root)
            wanted = [x.casefold() for x in labels]
            for c in nodes:
                if c.ControlTypeName == "ButtonControl" and any(x in c.Name.casefold() for x in wanted):
                    c.Click()
                    return True
        except Exception:
            pass
        return False

    def _dismiss_blocking_dialogs(self, pid, timeout=2.0):
        end = time.time() + timeout
        while time.time() < end:
            found = False
            for hwnd, title in win.dialogs_of(pid):
                if title == "确认另存为":
                    found = True
                    self._click_task_dialog_button(hwnd, ("是", "Yes"))
                    time.sleep(0.3)
                elif title == "ISIS Professional":
                    found = True
                    win.click_button(hwnd, 208)
                    time.sleep(0.3)
                elif title in ("内部错误", "Internal Error"):
                    found = True
                    b = win.find_button(hwnd, "确定") or win.dlg_item(hwnd, 1)
                    if b:
                        win.click_button(hwnd, win32gui.GetDlgCtrlID(b))
                    time.sleep(0.3)
            if not found:
                return
            time.sleep(0.15)

    def _menu_command(self, command_id):
        p = self.proteus()
        main = p.main
        menu = win32gui.GetMenu(main)
        if not menu:
            raise win.ProteusError("找不到 Proteus 主菜单")
        for i in range(win32gui.GetMenuItemCount(menu)):
            sub = win32gui.GetSubMenu(menu, i)
            if not sub:
                continue
            for j in range(win32gui.GetMenuItemCount(sub)):
                if int(ctypes.windll.user32.GetMenuItemID(sub, j)) == int(command_id):
                    ctypes.windll.user32.SendMessageW(main, win32con.WM_COMMAND, int(command_id), sub)
                    time.sleep(0.2)
                    win32gui.PostMessage(main, 0x01F5, j, sub)
                    return
        raise win.ProteusError(f"菜单命令未找到: {command_id}")

    def pick(self, name):
        """Pick one exact library device and wait until it is readable in DEVICES."""
        name = str(name).strip()
        p = self._ensure_schematic()
        pid = p.pid
        # Do not cache a pane entry: ISIS repaints DEVICES lazily after a
        # project switch and after Pick Devices closes.
        for _ in range(8):
            try:
                items = p.list_items("DEVICES")
            except Exception:
                items = []
            exact = next((x for x in items if x.casefold() == name.casefold()), None)
            if exact:
                p.set_mode("component")
                return exact
            time.sleep(0.2)

        last_error = None
        for attempt in range(3):
            self._dismiss_blocking_dialogs(pid)
            p = self._ensure_schematic(); p.refresh()
            try:
                self._menu_command(win.CMD["pick_parts"])
            except Exception as exc:
                last_error = f"menu command failed: {exc}"
                time.sleep(0.5)
                continue
            d = win.wait_dialog("Pick Devices", pid, timeout=20, cls="#32770")
            if not d:
                last_error = "Pick Devices dialog did not appear"
                time.sleep(0.5)
                continue
            time.sleep(0.35)
            edit = win.find_child(d, cls="Edit", cid=769) or win.find_child(d, cls="Edit")
            if not edit:
                win.click_button(d, 2)
                last_error = "keyword box not found in Pick Devices"
                continue
            win.type_into(edit, name)
            time.sleep(0.9)
            exact_cb = win.find_child(d, cls="Button", cid=1024)
            if exact_cb and not win32gui.SendMessage(exact_cb, 0x00F0, 0, 0):
                win.click_button(d, 1024)
            items = []
            for _ in range(40):
                time.sleep(0.15)
                try:
                    import uiautomation as auto
                    root = auto.ControlFromHandle(d)
                    lists = []
                    def walk(c):
                        if c.ControlTypeName == "ListControl":
                            lists.append(c)
                        for ch in c.GetChildren():
                            walk(ch)
                    walk(root)
                    items = []
                    for lst in lists:
                        items.extend(c for c in lst.GetChildren()
                                     if c.ControlTypeName == "ListItemControl")
                except Exception:
                    items = []
                if items:
                    break
            exact = [c for c in items if c.Name.casefold() == name.casefold()]
            if not exact:
                names = [c.Name for c in items]
                win.click_button(d, 2)
                last_error = f"no exact picker item for {name!r}; matches={names}"
                continue
            exact[0].Click()
            time.sleep(0.25)
            try:
                import uiautomation as auto
                root = auto.ControlFromHandle(d)
                ok = None
                def find_ok(c):
                    nonlocal ok
                    if ok is not None:
                        return
                    if c.ControlTypeName == "ButtonControl" and "确定" in c.Name:
                        ok = c
                        return
                    for ch in c.GetChildren():
                        find_ok(ch)
                find_ok(root)
                if ok is None:
                    raise win.ProteusError("OK button not found")
                ok.Click()
            except Exception:
                win.click_button(d, 1)
            for _ in range(60):
                time.sleep(0.2)
                if not (win32gui.IsWindow(d) and win32gui.IsWindowVisible(d)):
                    break
            if win32gui.IsWindow(d) and win32gui.IsWindowVisible(d):
                win.click_button(d, 2)
                last_error = "Pick Devices did not close after OK"
                continue
            for _ in range(100):
                time.sleep(0.2)
                try:
                    p = self._ensure_schematic(); p.refresh()
                    p.set_mode("component")
                    pane = p.list_items("DEVICES")
                except Exception:
                    pane = []
                hit = next((x for x in pane if x.casefold() == name.casefold()), None)
                if hit:
                    return hit
            last_error = f"{name!r} was added but did not appear in DEVICES pane"
        raise win.ProteusError(f"Pick Devices failed for {name!r}: {last_error}")

    def select_by_ref(self, ref):
        """Select one exact element (for example U1:A) with Find and Select."""
        p = self.proteus()
        pid = p.pid
        self._dismiss_blocking_dialogs(pid)
        self._menu_command(win.CMD["find_select"])
        d = win.wait_dialog("查找与选中", pid, timeout=12, cls="#32770")
        if not d:
            d = win.wait_dialog("Find and Select", pid, timeout=8, cls="#32770")
        if not d:
            raise win.ProteusError("Find and Select dialog did not appear")
        time.sleep(0.3)
        prop = win.find_child(d, cls="Edit", cid=257)
        text = win.find_child(d, cls="Edit", cid=513)
        if not prop or not text:
            win.click_button(d, 2)
            raise win.ProteusError("Find and Select fields not found")
        win.type_into(prop, "REF")
        win.type_into(text, str(ref))
        win.click_button(d, 1024)  # equals
        whole = win.find_child(d, cls="Button", cid=1280)
        if whole and not win32gui.SendMessage(whole, 0x00F0, 0, 0):
            win.click_button(d, 1280)
        win.click_button(d, 1792)  # new search
        win.click_button(d, 182)  # find
        lv = win.find_child(d, cls="SysListView32", cid=2048)
        if not lv:
            win.click_button(d, 2)
            raise win.ProteusError("Find and Select results list not found")
        count = 0
        for _ in range(40):
            time.sleep(0.15)
            count = int(win32gui.SendMessage(lv, 0x1004, 0, 0))
            if count:
                break
        if count != 1:
            win.click_button(d, 2)
            raise win.ProteusError(f"Find and Select returned {count} rows for {ref!r}")
        try:
            import uiautomation as auto
            root = auto.ControlFromHandle(d)
            chosen = None
            def walk(c):
                nonlocal chosen
                if chosen is not None:
                    return
                if c.ControlTypeName == "ListItemControl" and c.Name.casefold() == str(ref).casefold():
                    chosen = c
                    return
                for ch in c.GetChildren():
                    walk(ch)
            walk(root)
            if chosen is not None:
                chosen.Click()
                time.sleep(0.2)
        except Exception:
            pass
        win.click_button(d, 1)  # 完成
        for _ in range(30):
            time.sleep(0.15)
            if not (win32gui.IsWindow(d) and win32gui.IsWindowVisible(d)):
                break
        return {"ref": str(ref), "result_rows": count}

    def delete_selected(self):
        p = self.proteus()
        with win.Foreground(p) as fg:
            fg.key(win32con.VK_DELETE)
            time.sleep(0.5)
        return {"deleted": True}

    def delete_by_ref(self, ref):
        selected = self.select_by_ref(ref)
        self.delete_selected()
        return {"selected": selected, "deleted": True}

    def set_orientation(self, rotation=0, mirror=""):
        """rotation: degrees counter-clockwise (0/90/180/270); mirror: '', 'x' or 'y'."""
        p = self.proteus()
        tb = p.toolbars["Orientation"]
        edit = win.find_child(win32gui.GetParent(tb), cls="Edit")

        def angle():
            s = "".join(ch for ch in win.text(edit) if ch in "-0123456789")
            return int(s or 0) % 360
        want = int(rotation) % 360
        for _ in range(4):
            if angle() == want:
                break
            p.toolbar_command("Orientation", win.ORIENT["ccw"], wait=0.1)
        for m, cid in (("x", win.ORIENT["mirror_x"]), ("y", win.ORIENT["mirror_y"])):
            on = p.button_checked("Orientation", cid)
            if on != (m in (mirror or "")):
                p.toolbar_command("Orientation", cid, wait=0.1)
        return angle()


    # -------------------------------------------------------------- placing
    TERMINAL_NODE = {"DEFAULT": (100, 0), "INPUT": (100, 0), "OUTPUT": (-100, 0), "BIDIR": (-100, 0),
                     "POWER": (0, -100), "GROUND": (0, 100), "CHASSIS": (0, 100), "BUS": (0, 100),
                     "NC": (100, 0), "DYNAMIC": (100, 0)}

    def node_of(self, kind, item, x, y, rotation=0, mirror=""):
        if kind == "terminal":
            off = self.TERMINAL_NODE.get(item.upper(), (0, 0))
        else:  # generators / probes connect at their origin
            off = (0, 0)
        m = (1 if "x" in (mirror or "") else 0) | (2 if "y" in (mirror or "") else 0)
        dx, dy = dsn.tf(off[0], off[1], int(rotation) * 10, m)
        return int(x + dx), int(y + dy)

    def place(self, item, x, y, kind="component", rotation=0, mirror="", fields=None, report=True):
        """Place one object with its origin at (x, y) thou. Returns its node / pins."""
        x, y = int(round(x / 10.0) * 10), int(round(y / 10.0) * 10)
        p = self.proteus()
        before = None
        if kind in ("component", "instrument") and report:
            D0, _ = self.design()
            before = {pt.eid for pt in D0.parts}
        if kind == "component":
            self.pick(item)
        p.set_mode(kind)
        time.sleep(0.4)
        p = self._ensure_schematic(); p.refresh()
        pane = win.MODE_PANE.get(kind, "DEVICES")
        name = p.select_item(pane, item)
        self.set_orientation(rotation, mirror)
        with win.Foreground(p) as fg:
            self.ensure_view(fg)
            p.set_mode(kind)
            p.select_item(pane, name)
            if kind == "instrument":
                # WM_COMMAND selection changes the listbox but does not arm
                # instrument placement.  A physical UIA list-item click does.
                try:
                    import uiautomation as auto
                    root = auto.ControlFromHandle(p.main)
                    item = root.ListItemControl(Name=name)
                    if not item.Exists(1):
                        raise win.ProteusError(f"instrument item {name!r} not found")
                    item.Click()
                    time.sleep(0.35)
                except Exception as exc:
                    raise win.ProteusError(f"could not arm instrument {name!r}: {exc}") from exc
            px, py = self.px(x, y)
            fg.key(win32con.VK_ESCAPE)
            # small box around the symbol body: big enough to see the new object,
            # small enough not to include neighbours (which may change selection colour)
            if kind in ("generator", "probe"):
                cx, cy = self.px(x + 120, y + 60)
            else:
                cx, cy = px, py
            r = int(abs(self.view.ax) * 220)
            box = (int(cx - r), int(cy - r), int(cx + r), int(cy + r))
            fg.move(px, py)
            time.sleep(0.3)
            ref_img = win.client_capture(p.canvas).crop(box)
            placed = False
            for attempt in range(3):
                fg.click(px, py, settle=0.35)
                fg.click(px, py, settle=0.5)
                fg.key(win32con.VK_ESCAPE)
                time.sleep(0.2)
                if self._changed(ref_img, win.client_capture(p.canvas).crop(box)):
                    placed = True
                    break
                p.set_mode(kind)
                p.select_item(pane, name)
        p.set_mode("select")
        self.set_orientation(0, "")
        # Background PrintWindow comparisons are advisory only. The caller
        # must verify the new object through a saved project and native SDF.
        out = {"placed": name, "kind": kind, "at": (x, y), "image_changed": placed}
        if kind in ("terminal", "generator", "probe"):
            out["node"] = self.node_of(kind, name, x, y, rotation, mirror)
            if fields:
                if kind == "terminal":
                    tx, ty = x, y
                else:  # click the generator/probe symbol, not its connection tip
                    hx, hy = dsn.tf(150, 50, int(rotation) * 10, 0)
                    tx, ty = x + hx, y + hy
                out["edited"] = self.edit((tx, ty), fields)
        elif report:
            D, _ = self.design()
            new = [pt for pt in D.parts if pt.eid not in before]
            if not new:
                raise win.ProteusError(f"{name} was not placed at {x},{y} (spot occupied or off-sheet?)")
            refs = {pt.ref or f"#eid{pt.eid}" for pt in new}
            rep = [r for r in self.parts_report(D) if r["ref"] in refs]
            out["parts"] = rep
            if fields:
                out["edited"] = self.edit(rep[0]["ref"], fields, D=D)
        return out

    @staticmethod
    def _changed(a, b, thresh=40):
        from PIL import ImageChops
        diff = ImageChops.difference(a.convert("L"), b.convert("L")).point(lambda v: 255 if v > 40 else 0)
        return sum(1 for v in diff.getdata() if v) > thresh

    # -------------------------------------------------------------- editing
    def body_point(self, D, ref):
        """A point inside a part's body (centre of its pins' bounding box)."""
        part = D.part(ref)
        dev = D.devices.get(part.device)
        pts = []
        for pd in dev.pins if dev else []:
            if pd.elec == 7 and not pd.number:
                continue
            bx, by = dsn.tf(pd.x, pd.y, part.rot10, part.mirror)
            pts.append((part.x + bx, part.y + by))
        if not pts:
            return part.x, part.y
        xs, ys = [q[0] for q in pts], [q[1] for q in pts]
        return (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2

    def _target_xy(self, target, D=None):
        if isinstance(target, (list, tuple)):
            return float(target[0]), float(target[1]), D
        if "," in str(target):
            a, b = str(target).split(",")
            return float(a), float(b), D
        if D is None:
            D, _ = self.design()
        x, y = self.body_point(D, self._ref(D, target))
        return x, y, D

    def edit(self, target, fields=None, checks=None, D=None):
        """Open the properties dialog of a part (ref) or object at (x,y), set fields by caption.

        fields: {"Part Reference": "U7", "Frequency (Hz)": "1k", ...} (trailing ':' optional)
        checks: {"Hidden": True, "Frequency (Hz)": True} for check boxes / radio buttons.
        With no fields/checks the dialog is read and cancelled."""
        p = self.proteus()
        x, y, D = self._target_xy(target, D)
        p.set_mode("select")
        before = {h for h, _ in win.dialogs_of(p.pid)}
        d = None
        with win.Foreground(p) as fg:
            self.ensure_view(fg)
            fg.key(win32con.VK_ESCAPE)
            for attempt in range(3):
                fg.click(*self.px(x, y), double=True, settle=0.5)
                t = time.time()
                while time.time() - t < 2 and not d:
                    for h, title in win.dialogs_of(p.pid):
                        if h not in before and win32gui.GetClassName(h) == "#32770":
                            d = h
                    time.sleep(0.15)
                if d:
                    break
        if not d:
            raise win.ProteusError(f"no properties dialog opened at {x},{y}")
        title = win32gui.GetWindowText(d)
        f, c = win.dialog_fields(d)
        norm = {k.rstrip(":").strip().lower(): v for k, v in f.items()}
        cnorm = {k.rstrip(":?").strip().lower(): v for k, v in c.items()}
        missing = []
        for k, v in (checks or {}).items():
            h = cnorm.get(k.rstrip(":?").strip().lower())
            if h:
                win.set_check(h, v)
            else:
                missing.append(k)
        for k, v in (fields or {}).items():
            h = norm.get(k.rstrip(":").strip().lower())
            if h:
                win.type_into(h, v)
            else:
                missing.append(k)
        values = {k: win.text(v) for k, v in f.items()}
        if missing:
            win.click_button(d, 2)
            raise win.ProteusError(f"fields {missing} not in '{title}'. Available: {list(values)} "
                                   f"checks: {list(c)}")
        win.click_button(d, 1 if (fields or checks) else 2)
        time.sleep(0.5)
        errs = self.close_popups(accept=True)
        return {"dialog": title, "values": values, "checks": list(c), "messages": errs}

    def _ref(self, D, ref):
        """Accept refs like 'U1:A', 'LOGIC ANALYSER', '$ILOGIC ANALYSER#000E'."""
        refs = [pt.ref for pt in D.parts if pt.ref]
        if ref in refs:
            return ref
        key = ref.upper().replace("$I", "")
        hits = [r for r in refs if r.upper() == key or r.upper().replace("$I", "").split("#")[0] == key]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise win.ProteusError(f"{ref!r} is ambiguous: {hits}")
        raise win.ProteusError(f"no part {ref!r}; parts: {refs}")

    def delete(self, target, D=None):
        p = self.proteus()
        x, y, D = self._target_xy(target, D)
        p.set_mode("select")
        with win.Foreground(p) as fg:
            self.ensure_view(fg)
            fg.key(win32con.VK_ESCAPE)
            fg.click(*self.px(x, y), settle=0.4)
            fg.key(win32con.VK_DELETE)
            time.sleep(0.4)
        return {"deleted_at": (x, y)}

    # -------------------------------------------------------------- wiring
    def resolve_point(self, D: dsn.Design, pt):
        if isinstance(pt, (list, tuple)):
            return int(pt[0]), int(pt[1]), None
        s = str(pt).strip()
        if "," in s and s.replace(",", "").replace("-", "").replace(" ", "").replace(".", "").replace("+", "").isdigit():
            a, b = s.split(",")
            return int(float(a)), int(float(b)), None
        ref, _, pin = s.rpartition(".")
        if not ref:
            raise win.ProteusError(f"point {s!r} must be 'REF.PIN' or 'x,y'")
        part = D.part(self._ref(D, ref))
        dev = D.devices[part.device]
        cands = [pd for pd in dev.pins if pd.name == pin] or [pd for pd in dev.pins if pd.number == pin] \
            or [pd for pd in dev.pins if pd.name.upper() == pin.upper()]
        if not cands:
            raise win.ProteusError(f"{part.ref} ({part.device}) has no pin {pin!r}; pins: "
                                   f"{[pd.name or pd.number for pd in dev.pins]}")
        x, y = part.pin_xy(cands[0])
        return x, y, (part, cands[0])

    def wire(self, points, D=None):
        """points: 'REF.PIN' strings and/or [x, y] corners (thou). Ends on a free point = dangling end."""
        if len(points) < 2:
            raise win.ProteusError("a wire needs at least two points")
        if D is None:
            D, _ = self.design(save=True)
        pts = [self.resolve_point(D, q) for q in points]
        p = self.proteus()
        p.set_mode("select")
        with win.Foreground(p) as fg:
            self.ensure_view(fg)
            fg.key(win32con.VK_ESCAPE)
            for i, (x, y, pin) in enumerate(pts):
                px, py = self.px(x, y)
                last = i == len(pts) - 1
                fg.click(px, py, double=(last and pin is None), settle=0.35)
            fg.key(win32con.VK_ESCAPE)
        return [(x, y) for x, y, _ in pts]

    def wires(self, connections):
        """Several wires with one design read. connections: [[pt, pt, ...], ...]."""
        D, _ = self.design(save=True)
        return [self.wire(c, D) for c in connections]

    def label(self, target, name, length=200, D=None):
        """Attach a wire label. target 'REF.PIN' -> draw a short stub out of the pin and label it.
        target [x, y] -> click an existing wire at that point."""
        if D is None:
            D, _ = self.design(save=True)
        x, y, pin = self.resolve_point(D, target)
        p = self.proteus()
        if pin:
            part, pd = pin
            bx, by = dsn.tf(pd.x, pd.y, part.rot10, part.mirror)
            bx, by = part.x + bx, part.y + by
            dx, dy = (x > bx) - (x < bx), (y > by) - (y < by)
            ex, ey = x + dx * length, y + dy * length
            p.set_mode("select")
            with win.Foreground(p) as fg:
                self.ensure_view(fg)
                fg.key(win32con.VK_ESCAPE)
                fg.click(*self.px(x, y), settle=0.35)
                fg.click(*self.px(ex, ey), double=True, settle=0.4)
                fg.key(win32con.VK_ESCAPE)
            lx, ly = (x + ex) / 2, (y + ey) / 2
        else:
            lx, ly = x, y
        p.set_mode("label")
        d = None
        with win.Foreground(p) as fg:
            self.ensure_view(fg)
            p.set_mode("label")
            for attempt in range(3):
                fg.click(*self.px(lx, ly), settle=0.5)
                d = win.wait_dialog("Wire Label", p.pid, timeout=1.5)
                if d:
                    break
        if not d:
            p.set_mode("select")
            raise win.ProteusError(f"no wire under {lx},{ly} to label")
        e = win.find_child(d, cls="Edit", cid=1001)
        win.type_into(e, name)
        win32gui.SendMessage(win.find_child(d, cls="Button", cid=1), win32con.BM_CLICK, 0, 0)
        time.sleep(0.4)
        p.set_mode("select")
        return {"label": name, "at": (lx, ly)}

    OFFLINE_FIELDS = {"part value", "part reference"}

    def offline_ok(self, spec):
        """Can this part spec be written straight into the file (no mouse)?"""
        fields = {k.lower() for k in (spec.get("fields") or {})}
        return (spec.get("kind", "component") == "component" and not spec.get("mirror")
                and int(spec.get("rotation", 0)) % 90 == 0 and fields <= self.OFFLINE_FIELDS)

    def build_offline(self, parts=(), wires=(), labels=(), reload=True):
        """Write components, wires and wire labels straight into ROOT.DSN, then reload the project.
        parts: [{"item", "x", "y", "rotation", "fields": {"Part Value", "Part Reference"}}] (components
        only; devices not in the design yet are picked from the library first).
        wires: [[pt, pt, ...]]; labels: [{"target": pt, "name": str}]; pt = 'REF.PIN' or [x, y].
        A label on a pin draws a 200-thou stub; a label on [x, y] goes on a wire from this batch."""
        D, nl = self.design(save=True)
        missing = sorted({p["item"] for p in parts or [] if p["item"] not in D.devices})
        if missing:
            for dev in missing:
                self.pick(dev)
            D, nl = self.design(save=True)
            still = [d for d in missing if d not in D.devices]
            if still:
                raise win.ProteusError(f"could not add {still} to the design")
        path = self.current_project()
        w = dsnwrite.Writer(path)
        w.D.assign_refs(sdf.eid_map(nl))
        new = []
        try:
            for p in parts or []:
                f = {k.lower(): v for k, v in (p.get("fields") or {}).items()}
                ref = w.part(p["item"], int(p["x"]), int(p["y"]), int(p.get("rotation", 0)) % 360 * 10, 0,
                             ref=f.get("part reference"), value=f.get("part value"))
                new.append({"placed": p["item"], "ref": ref, "at": [p["x"], p["y"]]})

            def pt(q):
                if isinstance(q, str) and "." in q and not q.replace(",", "").replace("-", "").isdigit():
                    ref, _, pin = q.rpartition(".")
                    xy = w.new_pin(ref, pin)
                    if xy:
                        return xy
                return self.resolve_point(D, q)[:2]

            for pts in wires or []:
                w.wire([pt(q) for q in pts])
            for l in labels or []:
                xy = pt(l["target"])
                if w.pin_at(xy):
                    w.label_pin(xy, l["name"])
                else:
                    w.label_on(xy, l["name"])
        except (dsnwrite.WriteError, KeyError) as e:
            raise win.ProteusError(str(e))
        info = w.save(path)
        info["parts"] = new
        if reload:
            self.reload()
        return info

    def connect_offline(self, wires=(), labels=(), reload=True):
        return self.build_offline((), wires, labels, reload)

    def reload(self):
        """Re-open the current project from disk after an offline edit. Opening the project that
        is already open crashes ISIS 8.10, so close it first."""
        path = self.current_project()
        stem = Path(path).stem.lower()
        main = self.proteus().main
        pid = self.p.pid
        win32gui.PostMessage(main, win32con.WM_COMMAND, CLOSE_PROJECT, 0)
        t = time.time()
        while time.time() - t < 15:
            time.sleep(0.4)
            for h, title in win.dialogs_of(pid):  # "save changes?" -> No (already saved)
                if win32gui.GetClassName(h) == "#32770" and not self.is_file_dialog(h):
                    for cid in (7, 2):
                        if win.dlg_item(h, cid):
                            win.click_button(h, cid)
                            break
            if not win32gui.GetWindowText(main).lower().startswith(stem + " -"):
                break
        else:
            raise win.ProteusError("could not close the project for reloading")
        self.p = None
        time.sleep(0.5)
        win32gui.PostMessage(main, win32con.WM_COMMAND, win.CMD["open_project"], 0)
        d = None
        t = time.time()
        while time.time() - t < 15 and not d:
            time.sleep(0.3)
            d = next((h for h, _ in win.dialogs_of(pid)
                      if win32gui.GetClassName(h) == "#32770" and self.is_file_dialog(h)), None)
        if not d:
            raise win.ProteusError("open dialog did not appear while reloading")
        win.file_dialog_set(d, path)
        t = time.time()
        while time.time() - t < 30:
            time.sleep(0.5)
            if any("Fatal" in title for _, title in win.dialogs_of(pid)):
                raise win.ProteusError(f"ISIS rejected the offline-edited file (backup: {path}.offline.bak)")
            if win32gui.GetWindowText(main).lower().startswith(stem + " -"):
                time.sleep(1.5)
                break
        self.proteus()
        self.view = None
        return path

    # -------------------------------------------------------------- simulation
    def sim(self, action):
        """play | pause | stop | step/resume/execute (Debug menu commands)."""
        p = self.proteus()
        if action not in win.DEBUG:
            raise win.ProteusError(f"action must be one of {list(win.DEBUG)}")
        before = p.sim_state()
        if action == "play" and before == "paused":
            command = win.DEBUG["execute"]
        elif action == "play" and before == "running":
            return {"simulation": "running", "messages": self.close_popups(accept=True),
                    "windows": self.popup_windows(), "command": None}
        else:
            command = win.DEBUG[action]
        p.command(command, post=True, wait=0.5)
        # A start may first enter a paused debug/initialisation state.  Keep
        # polling until the native status reaches ANIMATING.
        if action == "play":
            deadline = time.time() + 8.0
            while time.time() < deadline:
                live = p.sim_state()
                if live == "running":
                    break
                if live == "paused":
                    p.command(win.DEBUG["execute"], post=True, wait=0.35)
                time.sleep(0.25)
        want = {"play": "running", "pause": "paused", "stop": "stopped"}.get(action)
        t = time.time()
        while want and time.time() - t < 15 and p.sim_state() != want:
            time.sleep(0.2)
        time.sleep(0.3)
        return {"simulation": p.sim_state(), "messages": self.close_popups(accept=True),
                "windows": self.popup_windows(), "command": command}

    def popup_windows(self):
        p = self.proteus()
        out = []

        def cb(h, _):
            if (win32gui.IsWindowVisible(h) and h != p.main and
                    win.win32process.GetWindowThreadProcessId(h)[1] == p.pid and win32gui.GetWindowText(h)):
                out.append(win32gui.GetWindowText(h))
        win32gui.EnumWindows(cb, None)
        return out

    def run_for(self, seconds=2.0, pause=True):
        p = self.proteus()
        if p.sim_state() != "running":
            self.sim("play")
        time.sleep(float(seconds))
        if pause:
            self.sim("pause")
        return {"simulation": p.sim_state(), "messages": self.close_popups(accept=True),
                "windows": self.popup_windows()}

    def _popup(self, title):
        p = self.proteus()
        hits = []

        def cb(h, _):
            if (win32gui.IsWindowVisible(h) and title.lower() in win32gui.GetWindowText(h).lower()
                    and win.win32process.GetWindowThreadProcessId(h)[1] == p.pid):
                hits.append(h)
        win32gui.EnumWindows(cb, None)
        return hits[0] if hits else None

    def _analyser_window(self, timeout=12.0, open_if_missing=True):
        """Find the real DLA window, reopening it from Debug > VSM Logic Analyser."""
        h = self._popup("Logic Analyser")
        if h:
            return h
        if not open_if_missing:
            return None
        p = self.proteus()
        try:
            p.command(CMD_LOGIC_ANALYSER, post=True, wait=0.5)
        except Exception:
            pass
        deadline = time.time() + float(timeout)
        while time.time() < deadline:
            h = self._popup("Logic Analyser")
            if h:
                return h
            time.sleep(0.2)
        return None

    @staticmethod
    def _hslider_state(control):
        """Read the HSLIDER state field from the fixed Proteus 7.8 DLA control."""
        try:
            pid = win32process.GetWindowThreadProcessId(control)[1]
            obj = win32gui.GetWindowLong(control, -21)
            if not pid or not obj:
                return None
            kernel32 = ctypes.windll.kernel32
            process = kernel32.OpenProcess(0x0410, False, pid)
            if not process:
                return None
            try:
                value = ctypes.c_int()
                read = ctypes.c_size_t()
                if not kernel32.ReadProcessMemory(ctypes.c_void_p(process),
                                                  ctypes.c_void_p(obj + 0x1C),
                                                  ctypes.byref(value), 4, ctypes.byref(read)):
                    return None
                return value.value if read.value == 4 else None
            finally:
                kernel32.CloseHandle(process)
        except Exception:
            return None

    @staticmethod
    def _message_click(control, x=None, y=None, settle=0.12):
        cw, ch = win32gui.GetClientRect(control)[2:]
        if x is None:
            x = max(1, cw // 2)
        if y is None:
            y = max(1, ch // 2)
        lp = ((int(y) & 0xffff) << 16) | (int(x) & 0xffff)
        win32gui.SendMessage(control, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, lp)
        time.sleep(0.04)
        win32gui.SendMessage(control, win32con.WM_LBUTTONUP, 0, lp)
        time.sleep(settle)

    def _set_hslider_state(self, control, state):
        """Set one trigger slider and require an in-process read-back."""
        state = int(state)
        if state not in range(5):
            raise win.ProteusError(f"trigger state must be 0..4, got {state}")
        cw, ch = win32gui.GetClientRect(control)[2:]
        center = round((cw - 4) * (state + 0.5) / 5.0)
        candidates = [center, max(2, min(cw - 2, 5 + state * 20)), max(2, min(cw - 2, center + 4))]
        seen = []
        for x in dict.fromkeys(candidates):
            self._message_click(control, x=x, y=max(1, ch // 2), settle=0.12)
            actual = self._hslider_state(control)
            seen.append({"x": x, "state": actual})
            if actual == state:
                return {"requested": state, "actual": actual, "x": x}
        raise win.ProteusError(
            f"trigger slider state did not read back: requested={state}, attempts={seen}")

    @staticmethod
    def _capture_button_state(control):
        im = win.capture(control).convert("RGB")
        box = (3, 3, max(4, im.width - 3), max(4, im.height - 3))
        px = list(im.crop(box).getdata())
        if not px:
            return "idle", (0, 0, 0)
        r = sum(q[0] for q in px) / len(px)
        g = sum(q[1] for q in px) / len(px)
        b = sum(q[2] for q in px) / len(px)
        if g > r + 10 and g > b + 4:
            return "green", (round(r), round(g), round(b))
        if r > g + 7 and r > b + 7 and r > 65:
            return "armed", (round(r), round(g), round(b))
        return "idle", (round(r), round(g), round(b))

    @staticmethod
    def _raw_control_click(control):
        cw, ch = win32gui.GetClientRect(control)[2:]
        lp = (((max(1, ch // 2)) & 0xffff) << 16) | ((max(1, cw // 2)) & 0xffff)
        win32gui.SendMessage(control, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, lp)
        win32gui.SendMessage(control, win32con.WM_LBUTTONUP, 0, lp)

    def analyser_capture(self, timeout=20.0, capture_seconds=2.0,
                         resolution: str | None = None,
                         trigger_states: dict[int, int] | None = None):
        """Configure the DLA trigger, wait for a real capture, and screenshot it.

        DLA HSLIDER states are fixed in Proteus 7.8:
        0=any, 1=low, 2=low-high/rise, 3=high, 4=high-low/fall.
        LEDBTN3/Capture stores 0=idle and non-zero=armed/capturing at +0x1C.
        """
        p = self.proteus()
        if p.sim_state() != "running":
            self.sim("play")
        if p.sim_state() != "running":
            raise win.ProteusError("simulation did not reach running state for Logic Analyser capture")
        h = self._analyser_window(timeout=12.0)
        if not h:
            raise win.ProteusError("no VSM Logic Analyser window (place the instrument and start simulation)")

        controls = {win32gui.GetDlgCtrlID(c): c for c in win._children(h)}
        wanted = {channel: 0 for channel in range(16)}
        wanted.update({int(k): int(v) for k, v in (trigger_states or {0: 2}).items()})
        trigger_readback = {}
        trigger_clicks = {}
        for channel in range(16):
            control = controls.get(100 + channel)
            if not control:
                raise win.ProteusError(f"Logic Analyser trigger control A{channel} not found")
            trigger_clicks[f"A{channel}"] = self._set_hslider_state(control, wanted[channel])
            trigger_readback[f"A{channel}"] = self._hslider_state(control)

        resolution_value = ""
        if resolution:
            edit = controls.get(146)
            if not edit:
                raise win.ProteusError("Capture Resolution edit control 146 not found")
            win.type_into(edit, str(resolution))
            win.post_key(edit, win32con.VK_RETURN)
            time.sleep(0.35)
            resolution_value = win.text(edit)
            if resolution_value.casefold() != str(resolution).casefold():
                raise win.ProteusError(
                    f"Capture Resolution did not read back: requested={resolution!r}, actual={resolution_value!r}")

        baseline_image = win.capture(h)
        SHOTS.mkdir(parents=True, exist_ok=True)
        stem = f"logic_capture_{time.strftime('%Y%m%d_%H%M%S')}_{int(time.time_ns() % 1_000_000):06d}"
        before_shot = SHOTS / f"{stem}_before.png"
        shot = SHOTS / f"{stem}.png"
        baseline_image.save(before_shot)

        capture = controls.get(140)
        cursors = controls.get(142)
        if not capture:
            raise win.ProteusError("Logic Analyser Capture control 140 not found")

        # Normalize a previous armed state before starting a new capture.
        initial_internal = self._hslider_state(capture)
        if initial_internal not in (None, 0):
            self._raw_control_click(capture)
            deadline = time.time() + 1.0
            while time.time() < deadline and self._hslider_state(capture) not in (None, 0):
                time.sleep(0.01)
        before_internal = self._hslider_state(capture)

        arm_started = time.time()
        self._raw_control_click(capture)
        internal_timeline = []
        visual_timeline = []
        seen_armed = seen_green = completed = transition_verified = False
        last_internal = object()
        last_visual = None
        last_visual_time = 0.0
        while time.time() - arm_started < max(0.5, float(timeout)):
            elapsed = round(time.time() - arm_started, 4)
            internal = self._hslider_state(capture)
            if internal is not None and internal != last_internal:
                internal_timeline.append({"time": elapsed, "state": internal})
                last_internal = internal
                if internal != 0:
                    seen_armed = True
                    seen_green = seen_green or internal >= 2
                elif seen_armed:
                    completed = True
                    transition_verified = True
                    break
            now = time.time()
            if internal is None or now - last_visual_time >= 0.05:
                last_visual_time = now
                visual = self._capture_button_state(capture)
                if visual[0] != last_visual:
                    visual_timeline.append({"time": elapsed, "state": visual[0], "rgb": visual[1]})
                    last_visual = visual[0]
                    if visual[0] in {"armed", "green"}:
                        seen_armed = True
                        seen_green = seen_green or visual[0] == "green"
                        if visual[0] == "green":
                            win.capture(h).save(SHOTS / f"{stem}_capturing.png")
                    elif (internal is None and visual[0] == "idle" and
                          seen_armed and elapsed >= 0.002):
                        completed = True
                        break
            time.sleep(0.001)

        time.sleep(max(0.0, min(float(capture_seconds), 5.0)))
        paused_after_capture = False
        try:
            if self.proteus().sim_state() == "running":
                self.sim("pause")
                paused_after_capture = True
        except Exception:
            paused_after_capture = False
        time.sleep(0.35)
        h = self._analyser_window(timeout=3.0) or h
        image = win.capture(h)
        image.save(shot)

        plot_box = (100, 25, max(101, int(image.width * 0.60)), max(26, int(image.height * 0.70)))

        def bright_trace_pixels(img):
            px = list(img.convert("RGB").crop(plot_box).getdata())
            return sum(1 for r, g, b in px if g >= 120 and g > r + 25 and g > b + 10)

        baseline_trace_pixels = bright_trace_pixels(baseline_image)
        trace_pixels = bright_trace_pixels(image)
        before_px = list(baseline_image.convert("RGB").crop(plot_box).getdata())
        after_px = list(image.convert("RGB").crop(plot_box).getdata())
        changed_pixels = sum(1 for a, b in zip(before_px, after_px)
                             if max(abs(a[i] - b[i]) for i in range(3)) > 25)
        trace_present = trace_pixels >= 1000
        fresh_plot = transition_verified or changed_pixels >= 100 or baseline_trace_pixels < 1000
        waveform_visible = bool(completed and trace_present and fresh_plot)
        return {
            "window": win32gui.GetWindowText(h),
            "capture_control_id": 140,
            "cursors_control_id": 142 if cursors else None,
            "commands": {"capture": "WM_LBUTTONDOWN/WM_LBUTTONUP", "show_window": CMD_LOGIC_ANALYSER},
            "resolution": resolution_value,
            "trigger_readback": trigger_readback,
            "trigger_clicks": trigger_clicks,
            "capture_state_before": before_internal,
            "capture_internal_timeline": internal_timeline,
            "capture_visual_timeline": visual_timeline,
            "completed": completed,
            "transition_verified": transition_verified,
            "seen_armed": seen_armed,
            "seen_green": seen_green,
            "waveform_visible": waveform_visible,
            "baseline_trace_pixels": baseline_trace_pixels,
            "trace_pixels": trace_pixels,
            "changed_pixels": changed_pixels,
            "paused_after_capture": paused_after_capture,
            "simulation": self.proteus().sim_state(),
            "screenshot": str(shot),
            "baseline_screenshot": str(before_shot),
        }

    # -------------------------------------------------------------- capture
    def screenshot(self, what="canvas", path=None, scale=1.0, crop=None):
        """what: 'canvas', 'window', or part of a popup window title (e.g. 'Logic Analyser').
        crop: [x1, y1, x2, y2] in schematic thou (canvas only, needs a calibrated view)."""
        p = self.proteus()
        SHOTS.mkdir(parents=True, exist_ok=True)
        if what == "window":
            with win.Unminimized(p.main):
                im = win.capture(p.main)
        elif what == "canvas":
            with win.Unminimized(p.main):
                im = win.client_capture(p.canvas)
            if crop and self.view:
                a = self.view.to_px(crop[0], crop[1])
                b = self.view.to_px(crop[2], crop[3])
                im = im.crop((int(min(a[0], b[0])), int(min(a[1], b[1])),
                              int(max(a[0], b[0])), int(max(a[1], b[1]))))
        else:
            hits = []

            def cb(h, _):
                if (win32gui.IsWindowVisible(h) and what.lower() in win32gui.GetWindowText(h).lower()
                        and win.win32process.GetWindowThreadProcessId(h)[1] == p.pid):
                    hits.append(h)
            win32gui.EnumWindows(cb, None)
            if not hits:
                raise win.ProteusError(f"no Proteus window titled like {what!r}; open: {self.popup_windows()}")
            im = win.composite_capture(hits[0])
        if scale != 1.0:
            im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))))
        stem = "".join(ch if ch.isalnum() else "_" for ch in what)
        path = Path(path) if path else SHOTS / f"{stem}_{time.strftime('%H%M%S')}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        im.save(path)
        return str(path), im
