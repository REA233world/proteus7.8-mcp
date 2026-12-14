"""MCP server for Proteus 8 (ISIS schematic capture + VSM simulation).

Coordinates are schematic coordinates in thou (1/1000 inch), y pointing up,
(0,0) = sheet centre — the same numbers ISIS shows in its status bar.
Use multiples of 100 so pins land on the 0.1 inch grid.
"""
from __future__ import annotations

import io
import json
import threading
import traceback

try:  # mcp >= 2
    from mcp.server.mcpserver import MCPServer as FastMCP, Image
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP, Image

from . import sdf, win
from .controller import Session

mcp = FastMCP("proteus", instructions=__doc__ + """
Typical flow: proteus_new / proteus_open -> proteus_build (parts, wires, labels) ->
proteus_netlist to verify connections -> proteus_run -> proteus_screenshot of the
canvas and of instrument windows (e.g. 'Logic Analyser', 'Oscilloscope').
Placing and wiring briefly bring Proteus to the foreground and move the mouse;
everything else works in the background.
""")

S = Session()
LOCK = threading.Lock()


def _run(fn, *a, **k):
    with LOCK:
        try:
            return fn(*a, **k)
        except win.ProteusError as e:
            return {"error": str(e)}
        except Exception as e:  # keep the server alive, report details
            return {"error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-1500:]}


def _img(im, max_side=1600):
    s = max(im.size)
    if s > max_side:
        im = im.resize((int(im.width * max_side / s), int(im.height * max_side / s)))
    b = io.BytesIO()
    im.save(b, format="PNG")
    return Image(data=b.getvalue(), format="png")


@mcp.tool()
def proteus_status() -> dict:
    """Is Proteus running, which project is open, simulation state, parts bin, open dialogs."""
    return _run(S.status)


@mcp.tool()
def proteus_open(path: str) -> dict:
    """Open a .pdsprj project (starts Proteus if needed). Unsaved changes of the current design are discarded."""
    return _run(S.open, path)


@mcp.tool()
def proteus_new(path: str) -> dict:
    """Create an empty project at path (.pdsprj) from the bundled blank template and open it."""
    return _run(S.new, path)


@mcp.tool()
def proteus_save(path: str = "") -> dict:
    """Save the project; with path = Save As."""
    return _run(lambda: {"saved": S.save(path or None)})


@mcp.tool()
def proteus_parts() -> dict:
    """List placed parts with origin, rotation and the absolute (x, y) of every pin, plus the netlist.
    Use these pin names ('U1:A.Y', 'U4.Y0', 'LOGIC ANALYSER.A0') in wires and labels."""
    def f():
        D, nl = S.design()
        return {"parts": S.parts_report(D), "nets": sdf.connectivity(nl)}
    return _run(f)


@mcp.tool()
def proteus_netlist() -> dict:
    """Compile the netlist (no save needed) and return every net as a list of 'REF.PIN'.
    Named nets come from wire labels / terminals; '#000xx' are unnamed wires."""
    def f():
        nl, text = S.netlist()
        return {"nets": sdf.connectivity(nl), "unconnected_pins": sdf.unconnected(nl),
                "parts": [{"ref": sdf._short(p["ref"]), "device": p["device"]} for p in nl["parts"]]}
    return _run(f)


@mcp.tool()
def proteus_pick(device: str) -> dict:
    """Add a library device (exact name, e.g. '74LS00', 'RES', 'LOGICPROBE') to the parts bin."""
    return _run(lambda: {"picked": S.pick(device), "bin": S.proteus().list_items("DEVICES")})


@mcp.tool()
def proteus_place(item: str, x: int, y: int, kind: str = "component", rotation: int = 0,
                  mirror: str = "", fields: dict | None = None) -> dict:
    """Place one object with its origin at (x, y) thou.
    kind: component (library device, auto-picked) | terminal (DEFAULT INPUT OUTPUT BIDIR POWER GROUND BUS)
          | generator (DC SINE PULSE DCLOCK DSTATE DPATTERN ...) | instrument (OSCILLOSCOPE, LOGIC ANALYSER,
          COUNTER TIMER, DC VOLTMETER ...) | probe (VOLTAGE CURRENT).
    rotation: 0/90/180/270 degrees counter-clockwise; mirror: '', 'x' or 'y'.
    fields: properties to set right away, by dialog caption, e.g. terminals {"String": "A"},
            DCLOCK {"Generator Name": "A", "Frequency (Hz)": "1k"}, parts {"Part Value": "10k"}.
    Returns the new part's ref and pin coordinates, or the connection node of terminals/generators."""
    return _run(S.place, item, x, y, kind, rotation, mirror, fields)


@mcp.tool()
def proteus_wire(points: list) -> dict:
    """Draw one wire through points: 'REF.PIN' strings and/or [x, y] corners in thou.
    Pin-to-pin wires are auto-routed by ISIS; ending on a free [x, y] leaves a dangling end
    (useful for labels). Example: ["U1:A.Y", "U2:B.A"] or ["U3.Q0", [1500, 200], "U4.A"]."""
    return _run(lambda: {"wire": S.wire(points)})


@mcp.tool()
def proteus_label(target, name: str) -> dict:
    """Name a net with a wire label. target 'REF.PIN' draws a 200-thou stub out of that pin and labels it;
    target [x, y] labels the existing wire under that point. Same label text = connected."""
    return _run(S.label, target, name)


@mcp.tool()
def proteus_edit(target, fields: dict | None = None, checks: dict | None = None) -> dict:
    """Open the properties dialog of a part ('U1', 'U1:A', 'LOGIC ANALYSER') or the object at [x, y].
    fields set text boxes by caption ('Part Reference', 'Part Value', 'Frequency (Hz)', 'String' ...);
    checks set check boxes / radio buttons by caption. With neither, returns the dialog's current values."""
    return _run(S.edit, target, fields, checks)


@mcp.tool()
def proteus_delete(target) -> dict:
    """Delete the part ('U1:A') or the object under [x, y]."""
    return _run(S.delete, target)


@mcp.tool()
def proteus_build(parts: list | None = None, wires: list | None = None, labels: list | None = None,
                  save: bool = True, offline: bool = True) -> dict:
    """Batch-build a circuit (much faster than single calls).
    parts:  [{"item": "74LS86", "x": -2000, "y": 2800, "kind": "component", "rotation": 0,
              "mirror": "", "fields": {...}}, ...]
    wires:  [["U1:A.Y", "U2:A.A"], ["DCLOCK node as [x,y]", "U1:A.B"], ...]
    labels: [{"target": "U1:A.A", "name": "A"}, {"target": [x, y], "name": "S"}, ...]
    Parts are placed first (refs are assigned by ISIS in placement order: U1, U2 ... gates fill U1:A, U1:B ...),
    then wires and labels. Returns the final parts/pins and netlist so you can check the result.
    offline=True (default) writes components (kind "component", no mirror, only "Part Value" /
    "Part Reference" fields), wires and labels straight into the project file and reloads it:
    seconds instead of minutes and no mouse use. Generators, terminals, instruments and probes are
    still placed in the GUI first. Refs of offline parts follow ISIS's scheme (U1:A, U1:B ...; R1 ...)
    and the final refs are in the result. Wires then need explicit corners unless both ends
    are pins (a simple orthogonal route is generated); a pin can take only one wire, so join
    several pins with labels of the same name. offline=False draws everything in the GUI."""
    def f():
        log = []
        offline_parts = []
        for spec in parts or []:
            spec = dict(spec)
            spec.setdefault("kind", "component")
            if offline and S.offline_ok(spec):
                offline_parts.append(spec)
                continue
            item = spec.pop("item")
            r = S.place(item, spec.pop("x"), spec.pop("y"), report=False, **spec)
            log.append(r)
        if offline and (offline_parts or wires or labels):
            log.append({"offline": S.build_offline(offline_parts, wires, labels)})
        elif wires or labels:
            D, _ = S.design()
            for w in wires or []:
                log.append({"wire": S.wire(w, D)})
            for l in labels or []:
                log.append(S.label(l["target"], l["name"], D=D))
        if save:
            S.save()
        D, nl = S.design(save=False)
        return {"steps": log, "parts": S.parts_report(D), "nets": sdf.connectivity(nl)}
    return _run(f)


@mcp.tool()
def proteus_sim(action: str) -> dict:
    """Interactive simulation control: play | pause | step | stop (Debug menu). Returns state and open popup windows."""
    return _run(S.sim, action)


@mcp.tool()
def proteus_run(seconds: float = 2.0, pause: bool = True) -> dict:
    """Run the interactive simulation for `seconds` of wall time, then pause (keeps instrument displays)."""
    return _run(S.run_for, seconds, pause)


@mcp.tool()
def proteus_analyser(timeout: float = 60.0, path: str = ""):
    """One-shot logic-analyser capture: start the simulation if needed, press the Logic Analyser's
    Capture button, wait until the capture buffer is full, pause, and return a screenshot of the
    analyser window. Tip: the default 0.5 ms resolution fills the buffer after ~5 s of simulated time."""
    with LOCK:
        try:
            state = S.analyser_capture(timeout)
            p, im = S.screenshot("Logic Analyser", path or None)
        except Exception as e:
            return {"error": str(e)}
    return [json.dumps({"capture": state, "saved": p}), _img(im)]


@mcp.tool()
def proteus_screenshot(what: str = "canvas", scale: float = 1.0, crop: list | None = None, path: str = ""):
    """Capture without touching the screen. what: 'canvas' (schematic), 'window', or part of a popup title
    such as 'Logic Analyser' / 'Oscilloscope'. crop: [x1, y1, x2, y2] in thou (canvas only).
    Saves a PNG (path optional) and returns it."""
    with LOCK:
        try:
            p, im = S.screenshot(what, path or None, scale, crop)
        except Exception as e:
            return {"error": str(e)}
    return [json.dumps({"saved": p, "size": im.size}), _img(im)]


@mcp.tool()
def proteus_command(menu_path: str) -> dict:
    """Run any ISIS menu item by path, e.g. 'Graph/Simulate Graph', 'Tool/Electrical Rules Check',
    'View/Zoom To View Entire Sheet'. Use menu_path='?' to list all items."""
    def f():
        p = S.proteus()
        items = win.menu_tree(p.main)
        if menu_path == "?":
            return {"menu": [m for m, _ in items]}
        key = menu_path.lower().replace(" ", "")
        hits = [(m, i) for m, i in items if m.lower().replace(" ", "") == key] or \
               [(m, i) for m, i in items if m.lower().replace(" ", "").endswith(key)]
        if not hits:
            return {"error": f"no menu item {menu_path!r}"}
        m, i = hits[0]
        p.command(i, post=True, wait=1.0)
        return {"ran": m, "dialogs": [t for _, t in win.dialogs_of(p.pid)]}
    return _run(f)


@mcp.tool()
def proteus_dialogs(close: str = "") -> dict:
    """List Proteus dialogs/popups. close='ok' or 'cancel' dismisses message boxes."""
    def f():
        if close:
            return {"closed": S.close_popups(accept=close.lower() in ("ok", "yes", "accept"))}
        return {"windows": S.popup_windows()}
    return _run(f)


def main():
    mcp.run()


if __name__ == "__main__":
    main()
