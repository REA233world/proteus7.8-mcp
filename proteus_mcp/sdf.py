"""Parse ISIS SDF netlists (Tools > Netlist Compiler, format SDF)."""
from __future__ import annotations

import re


def _split_props(s):
    out, cur, q = [], "", False
    for ch in s:
        if ch == '"':
            q = not q
        if ch == "," and not q:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return out


def parse(text: str):
    parts, nets = [], []
    section = None
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if not line:
            continue
        if line.startswith("*"):
            section = line.split(",")[0][1:].upper()
            continue
        if section == "PARTLIST":
            f = _split_props(line)
            props = {}
            for kv in f[3:]:
                if "=" in kv:
                    k, v = kv.split("=", 1)
                    props[k] = v.strip('"')
            parts.append({"ref": f[0].strip('"'), "device": f[1].strip('"'), "value": f[2].strip('"'), "props": props})
        elif section == "NETLIST":
            m = re.match(r"(.+),(\d+)(?:,.*)?$", line)
            if not m:
                continue
            name, n = m.group(1), int(m.group(2))
            nodes, labels = [], []
            for _ in range(n):
                f = lines[i].strip().split(",")
                i += 1
                if len(f) >= 3:
                    nodes.append({"ref": f[0], "type": f[1], "pin": f[2]})
                elif len(f) == 2:
                    # Proteus 7/8 power nets use entries such as "GND,PR" and
                    # "VCC,PT". Treat the second field as the pin/terminal name.
                    nodes.append({"ref": f[0], "type": f[1], "pin": f[1]})
            named = not name.startswith("#")
            nets.append({"name": name, "named": named, "nodes": nodes})
    return {"parts": parts, "nets": nets}


def eid_map(netlist):
    out = {}
    for p in netlist["parts"]:
        e = p["props"].get("EID")
        if e:
            out[int(e, 16)] = p["ref"]
    return out


def _short(ref):
    # '$ILOGIC ANALYSER#000E' -> 'LOGIC ANALYSER'
    return ref[2:].split("#")[0] if ref.startswith("$I") else ref


def connectivity(netlist, include_unconnected=False):
    """Compact view: nets as lists of 'REF.PIN'. Unnamed single-pin nets (unconnected pins) are
    left out unless include_unconnected."""
    out = []
    for n in netlist["nets"]:
        pins = [f'{_short(x["ref"])}.{x["pin"]}' for x in n["nodes"]]
        if not pins or (len(pins) == 1 and not n["named"] and not include_unconnected):
            continue
        out.append({"net": n["name"], "pins": pins})
    return out


def unconnected(netlist):
    return [f'{_short(x["ref"])}.{x["pin"]}' for n in netlist["nets"]
            if len(n["nodes"]) == 1 and not n["named"] for x in n["nodes"] if not x["ref"].startswith("$I")]
