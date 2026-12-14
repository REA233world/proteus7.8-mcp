# Regression suites

Four end-to-end suites drive the real MCP stdio server against a licensed Proteus 7.8 SP2 install. They never modify source projects: every input is copied into the working dir first, and all evidence goes to the output dir.

## Setup

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
$env:PROTEUS_HOME = "C:\Program Files (x86)\Labcenter Electronics\Proteus 7 Professional"
```

Run a suite with the venv Python (Proteus will come to the foreground — do not touch the mouse/keyboard while it runs):

```powershell
.venv\Scripts\python -X utf8 tests\test_v1_regression.py
```

Results are written to `output\v1_*_results.json`. **Every suite skips with a JSON notice when its fixtures are not configured.**

## Fixture environment variables

| Variable | Used by | Expected fixture |
|---|---|---|
| `PROTEUS_MCP_TEST_EXPERIMENT` | regression, extended, logic_analyser | A small 74LS00 gate-verification `.DSN` with exactly **4 components**, a `U1:A` unit, and a `LOGICSTATE#0005` stimulus (the extended suite reads/writes it). |
| `PROTEUS_MCP_TEST_COUNTDOWN` | regression, extended | A medium sequential-logic `.DSN` (the author used a basketball 24-second countdown circuit). The extended suite labels an existing wire at **(350, 2400)** thou, so keep a wire there. |
| `PROTEUS_MCP_TEST_AVR_DIR` | logic_capture | A directory holding a working copy of the **"AVR with ADC0808"** sample from your own licensed install (`AVR with ADC0808.DSN/.PWI/.vsmp`, `ADC0808.c`) plus compiled `Debug\Debug.elf/.hex/.eep`. The logic analyser's `A0` must be wired to `CLK`. |

Optional overrides: `PROTEUS_MCP_PYTHON` (server interpreter), `PROTEUS_MCP_LOCAL` (working dir, default `./workspace`), `PROTEUS_MCP_WORKSPACE` (output dir, default `./output`).

## What each suite asserts

- **test_v1_regression.py** — launch → native SDF inspect (component count) → property read/write with read-back → start/pause/stop with state verification → `proteus_build` adds R8 + wire + label `A0` → final SDF must contain the new part, pin net and named net → screenshots.
- **test_v1_extended.py** — LOGICSTATE read/write, LOGICPROBE and LOGIC ANALYSER placement, DCLOCK placement + wire-slot verification + period write, labelling an existing wire, final SDF must contain `EXT_NET`.
- **test_v1_logic_analyser.py** — places a LOGIC ANALYSER and requires **48 pins** in the recompiled native SDF.
- **test_v1_logic_capture.py** — runs the AVR sample, arms a rising-edge trigger on A0, captures, and verifies the capture-button transition, trace pixels, trigger read-back and final paused state.

The assertions are tuned to the reference fixtures above; adapt them if you use your own circuits.