# Proteus MCP

**Don't screenshot-and-pray — compile-and-verify.**

MCP (Model Context Protocol) servers that let an AI agent build, edit, simulate and *verify* circuits in legacy Labcenter Proteus — a Windows EDA suite that exposes no scripting API. Every mutation is checked by Proteus' own netlist compiler (native SDF), not by guessing from pixels.

Status: **v1.0.0 — research preview** · Windows only · [中文说明](README.zh-CN.md)

## Two servers in one repo

| Entry point | Target | Approach |
|---|---|---|
| `run_local_server.py` | Proteus **7.8 SP2**, standalone `.DSN` | Direct binary `.DSN` writes + Win32 message automation. Writes are verified by reopening the project and compiling a native SDF netlist. |
| `run_server.py` | Proteus **8.10**, `.pdsprj` (`FILEVER` 826) | GUI automation + offline `ROOT.DSN` writes inside the project zip. Netlist verification, simulation control, instrument capture and screenshots. |

Proteus 7.8 SP2 and Proteus 8.10 (`FILEVER` 826) are the verified targets. Other Proteus 8.x versions are **not verified**.

Why this exists: Proteus 7.x/8.x has no API, so agents normally drive it by looking at screenshots and hoping. This project treats the installed program as a black box and uses its **own compiler as the acceptance oracle**: place → write → reopen → compile → compare. Timestamped backups are kept before mutations.

## Requirements

- Windows and a **legally licensed** Proteus installation. Use 7.8 SP2 for the local server and 8.10 (`FILEVER` 826) for the `.pdsprj` server; other 8.x versions are unverified. This repository ships **no** Proteus binaries, libraries or crack/license-patch files. It includes one small, privacy-cleaned interoperability example under `examples/proteus7_8/`; third-party rights are described in [NOTICE](NOTICE).
- Python 3.12.14 was used for this release-candidate verification. Other Python versions are not verified.
- The local server was validated with `mcp` 2.3.0. It imports `MCPServer` from `mcp.server.mcpserver`; other MCP versions are not claimed compatible.

## Install in an isolated virtual environment

Create the virtual environment outside the repository, install from the checkout, and use the resulting interpreter for every command:

```powershell
$Repo = "C:\path\to\proteus-mcp"
$Venv = "C:\path\to\proteus-mcp-venv"
$Python = "C:\Path\To\Python312\python.exe"

& $Python -m venv $Venv
& "$Venv\Scripts\python.exe" -m pip install --upgrade pip
& "$Venv\Scripts\python.exe" -m pip install -r "$Repo\requirements.txt"
& "$Venv\Scripts\python.exe" -c "import mcp, win32api, PIL, numpy, rapidocr_onnxruntime, uiautomation; print('dependencies OK')"
```

The MCP client must launch the **same** virtual-environment Python that installed these dependencies. Do not use a global `python` command unless it is that interpreter.

## Configuration

All paths are environment-variable driven; defaults are generic. For real use, point output and working-copy directories outside the repository.

| Variable | Used by | Meaning | Default |
|---|---|---|---|
| `PROTEUS_HOME` | 7.8 server | Install root containing `BIN\ISIS.EXE`, `SAMPLES`, `LIBRARY` | `C:\Program Files (x86)\Labcenter Electronics\Proteus 7 Professional` |
| `PROTEUS_EXE` | both | Explicit `ISIS.EXE` path (overrides the derived one) | derived from `PROTEUS_HOME` / standard 8.x path |
| `PROTEUS_SAMPLES` | 7.8 server | Samples root | `%PROTEUS_HOME%\SAMPLES` |
| `PROTEUS_MCP_WORKSPACE` | 7.8 server | Evidence / diagnostics output dir | `./output` |
| `PROTEUS_MCP_LOCAL` | 7.8 server | Working-copy dir used when no `project_path` is supplied | `./workspace` |
| `PROTEUS_MCP_OUT` | 8.x server | Screenshot output dir | `./output` |
| `PROTEUS_LIBRARY` | 8.x server | Extra device-library dir for `*PINOUT` lookup | standard Labcenter library dirs |
| `PROTEUS_MCP_DCLOCK_TEMPLATE` | 7.8 server | Optional `.DSN` containing a `$DCLOCK0` generator | read at runtime from `SAMPLES\Graph Based Simulation\7493.DSN` of your own install |
| `PROTEUS_MCP_LOGIC_ANALYSER_TEMPLATE` | 7.8 server | Override for the bundled logic-analyser instrument block | `templates/logic_analyser_7_8.block` |

## Connect from an MCP client

Use the absolute path to the virtual environment's `python.exe`:

```json
{
  "mcpServers": {
    "proteus": {
      "command": "C:\\path\\to\\proteus-mcp-venv\\Scripts\\python.exe",
      "args": ["-X", "utf8", "C:\\path\\to\\proteus-mcp\\run_local_server.py"],
      "env": {
        "PROTEUS_HOME": "C:\\Program Files (x86)\\Labcenter Electronics\\Proteus 7 Professional",
        "PROTEUS_MCP_WORKSPACE": "C:\\path\\outside-repo\\proteus-evidence",
        "PROTEUS_MCP_LOCAL": "C:\\path\\outside-repo\\proteus-workspace"
      }
    }
  }
}
```

For Proteus 8.10, point `args` at `run_server.py` instead. Placing and wiring briefly bring Proteus to the foreground and move the mouse; everything else works in the background.

## Project write safety

The mutation behavior depends on whether `project_path` is supplied:

- **Without `project_path`:** if the currently open project is outside the configured workspace/output directories, the server first copies it into `PROTEUS_MCP_LOCAL` and modifies that copy. The original remains untouched.
- **With an explicit `project_path`:** the server modifies the caller-specified project directly and creates a timestamped `.bak` before the mutation. **Do not use your only copy of an important project as an explicit write target.**
- **Failure handling:** not every failure is rolled back. An edit or build failure can leave a partial project in place; the timestamped backup is the recovery point.

## Tools

**7.8 local server (20 tools)** — every write tool returns `verified` plus the native SDF evidence:

- Project: `proteus_status`, `proteus_launch` / `proteus_open`, `proteus_inspect_project`, `proteus_parts`, `proteus_list_samples`, `proteus_screenshot`
- Edit: `proteus_pick`, `proteus_place`, `proteus_remove`, `proteus_wire`, `proteus_label`, `proteus_build`, `set_property_live`, `proteus_read_property`
- Simulate: `proteus_start_sim`, `proteus_pause_sim`, `proteus_stop_sim`, `proteus_sim`, `proteus_logic_capture`

**8.10 server (19 tools)**:

- Project: `proteus_status`, `proteus_open`, `proteus_new`, `proteus_save`, `proteus_parts`, `proteus_netlist`, `proteus_screenshot`
- Edit: `proteus_pick`, `proteus_place`, `proteus_wire`, `proteus_label`, `proteus_edit`, `proteus_delete`, `proteus_build`
- Simulate & instruments: `proteus_sim`, `proteus_run`, `proteus_analyser`
- Escape hatches: `proteus_command` (any menu item), `proteus_dialogs`

Coordinates are schematic thou (1/1000 inch), y up, (0,0) at sheet centre — the same numbers ISIS shows in its status bar. Use multiples of 100 so pins land on the 0.1 inch grid.

## Verification & tests

Four regression suites under [`tests/`](tests/README.md) drive the real stdio server end to end (launch → inspect → property write → simulate → build → re-compile → screenshot). They require your own `.DSN` fixture projects (not bundled) and **skip when fixtures are not configured. A skipped suite is not a pass.**

`examples/full_subtractor.py` demonstrates building a full subtractor with a logic analyser on Proteus 8 through `proteus_build`.

A privacy-cleaned Proteus 7.8 counter/display example is available at [examples/proteus7_8/counter_display_example.DSN](examples/proteus7_8/counter_display_example.DSN); see [its README](examples/proteus7_8/README.md) for usage and verification notes.

## Known limitations (v1)

- Offline `.DSN` writes cover a **54-device whitelist** (74LS family, passives, stimuli, instruments); anything else goes through the GUI path.
- `proteus_build` on 7.8 processes and verifies components one at a time and may restart Proteus per part — O(N) restarts. A transactional batch build is not implemented.
- A failed verification does **not** auto-rollback; a partial project can remain in place (a timestamped backup is kept next to the project).
- `proteus_logic_capture` judges "waveform present" from trace pixels; there is no waveform data export yet.
- One GUI instance at a time; no session lock.
- The GUI layer was developed against a Chinese Proteus UI; some dialogs are matched by Chinese titles (English fallbacks where available).
- The 7.8 server handles standalone `.DSN` projects only, not `.pdsprj`.

## Legal notice

This project is **not affiliated with or endorsed by Labcenter Electronics**. Proteus is a trademark of Labcenter Electronics Ltd. You must own a valid Proteus license to use this software; it is an interoperability adapter that drives your own installed copy through its normal user interface and file formats, and it does not bypass any copy protection.

The repository contains no Proteus executables, libraries or crack/license-patch files. `templates/blank.pdsprj` and `templates/logic_analyser_7_8.block` are minimal interoperability data used by this project and contain no Proteus installer, executable, or DLL. The privacy-cleaned example at [examples/proteus7_8/counter_display_example.DSN](examples/proteus7_8/counter_display_example.DSN) may contain Proteus-generated device definitions or interoperability data; those third-party contents remain subject to their respective rights. The DCLOCK generator template is read at runtime from the samples installed by your own licensed copy. See [NOTICE](NOTICE) for full third-party rights information. Nothing in the repository or NOTICE grants permission to redistribute Proteus or third-party material.

## License

[MIT](LICENSE). The MIT license covers this project's original code only; see [NOTICE](NOTICE) for third-party rights.
