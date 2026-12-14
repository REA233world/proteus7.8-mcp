# Proteus MCP（中文说明）

**不要"截图碰运气"——要"编译即验收"。**

让 AI Agent 通过 MCP（Model Context Protocol）在老版本 Labcenter Proteus 里搭建、修改、仿真并**验证**电路。Proteus 没有脚本 API，本项目的核心思路是：把安装好的 Proteus 当作黑盒，用它**自带的网表编译器（原生 SDF）作为验收依据**——放置 → 写入 → 重开 → 编译 → 比对，而不是靠像素猜测。写入前会保留带时间戳的备份。

状态：**v1.0.0 — research preview** · 仅支持 Windows · [English](README.md)

## 一个仓库，两个服务端

| 入口 | 目标版本 | 方式 |
|---|---|---|
| `run_local_server.py` | Proteus **7.8 SP2**（独立 `.DSN`） | 直接二进制写 `.DSN` + Win32 消息自动化；写入后重开工程并编译原生 SDF 网表校验 |
| `run_server.py` | Proteus **8.10**（`.pdsprj`，`FILEVER` 826） | GUI 自动化 + 工程 zip 内 `ROOT.DSN` 离线写入；网表校验、仿真控制、仪器采集与截图 |

已实际验证的目标版本为 Proteus 7.8 SP2 与 Proteus 8.10（`FILEVER` 826）；其他 Proteus 8.x 版本**未验证**。

## 环境要求

- Windows + **合法授权**的 Proteus 安装。7.8 服务端使用 7.8 SP2；`.pdsprj` 服务端使用 8.10（`FILEVER` 826），其他 8.x 版本未验证。本仓库**不含**任何 Proteus 本体、库文件或破解/许可证补丁文件；仅包含一个用于互操作验证的小型隐私清理示例（见 `examples/proteus7_8/`），第三方权利见 [NOTICE](NOTICE)。
- 本次发布候选验证使用 Python 3.12.14；其他 Python 版本未验证。
- 本地服务端已使用 `mcp` 2.3.0 验证。服务端从 `mcp.server.mcpserver` 导入 `MCPServer`；其他 MCP 版本未声明兼容。

## 在独立虚拟环境中安装

请在仓库外创建虚拟环境，安装当前检出目录的依赖，并始终使用该解释器：

```powershell
$Repo = "C:\path\to\proteus-mcp"
$Venv = "C:\path\to\proteus-mcp-venv"
$Python = "C:\Path\To\Python312\python.exe"

& $Python -m venv $Venv
& "$Venv\Scripts\python.exe" -m pip install --upgrade pip
& "$Venv\Scripts\python.exe" -m pip install -r "$Repo\requirements.txt"
& "$Venv\Scripts\python.exe" -c "import mcp, win32api, PIL, numpy, rapidocr_onnxruntime, uiautomation; print('dependencies OK')"
```

MCP 客户端必须启动**同一个**安装了依赖的虚拟环境 Python。除非全局 `python` 正是该解释器，否则不要使用全局命令。

## 配置（环境变量）

所有路径均由环境变量控制。实际使用时，请把输出目录和工作副本目录指向仓库外。

| 变量 | 作用 | 默认值 |
|---|---|---|
| `PROTEUS_HOME` | 7.8 安装根目录（含 `BIN\ISIS.EXE`、`SAMPLES`、`LIBRARY`） | `C:\Program Files (x86)\Labcenter Electronics\Proteus 7 Professional` |
| `PROTEUS_EXE` | 显式指定 `ISIS.EXE` 路径 | 由安装根目录推导 |
| `PROTEUS_SAMPLES` | 示例根目录 | `%PROTEUS_HOME%\SAMPLES` |
| `PROTEUS_MCP_WORKSPACE` | 7.8 证据/诊断输出目录 | `./output` |
| `PROTEUS_MCP_LOCAL` | 未传 `project_path` 时使用的工作副本目录 | `./workspace` |
| `PROTEUS_MCP_OUT` | 8.x 截图输出目录 | `./output` |
| `PROTEUS_LIBRARY` | 额外器件库目录（`*PINOUT` 查询） | 标准 Labcenter 库目录 |
| `PROTEUS_MCP_DCLOCK_TEMPLATE` | 可选：含 `$DCLOCK0` 激励源的 `.DSN` | 运行时从你自己安装目录的 `SAMPLES\Graph Based Simulation\7493.DSN` 读取 |
| `PROTEUS_MCP_LOGIC_ANALYSER_TEMPLATE` | 覆盖内置逻辑分析仪仪器块 | `templates/logic_analyser_7_8.block` |

## 接入 MCP 客户端

使用虚拟环境 `python.exe` 的绝对路径：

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

Proteus 8.10 把入口换成 `run_server.py` 即可。放置器件和连线时会短暂把 Proteus 切到前台并移动鼠标，其余操作均在后台完成。

## 工程写入安全

写入行为取决于是否传入 `project_path`：

- **不传 `project_path`：** 如果当前打开工程位于配置的 workspace/output 目录之外，服务端会先把工程复制到 `PROTEUS_MCP_LOCAL`，再修改副本；原工程保持不变。
- **显式传入 `project_path`：** 服务端会直接修改调用者指定的工程，并在修改前创建带时间戳的 `.bak`。**不要把唯一一份重要原工程作为显式写入目标。**
- **失败处理：** 并非所有失败都会自动回滚。编辑或构建失败可能保留半成品；带时间戳的备份是恢复点。

## 工具一览

**7.8 服务端（20 个工具）**，所有写入类工具都返回 `verified` 和原生 SDF 证据：

- 工程：`proteus_status`、`proteus_launch` / `proteus_open`、`proteus_inspect_project`、`proteus_parts`、`proteus_list_samples`、`proteus_screenshot`
- 编辑：`proteus_pick`、`proteus_place`、`proteus_remove`、`proteus_wire`、`proteus_label`、`proteus_build`、`set_property_live`、`proteus_read_property`
- 仿真：`proteus_start_sim`、`proteus_pause_sim`、`proteus_stop_sim`、`proteus_sim`、`proteus_logic_capture`

**8.10 服务端（19 个工具）**：

- 工程：`proteus_status`、`proteus_open`、`proteus_new`、`proteus_save`、`proteus_parts`、`proteus_netlist`、`proteus_screenshot`
- 编辑：`proteus_pick`、`proteus_place`、`proteus_wire`、`proteus_label`、`proteus_edit`、`proteus_delete`、`proteus_build`
- 仿真与仪器：`proteus_sim`、`proteus_run`、`proteus_analyser`
- 兜底：`proteus_command`（任意菜单项）、`proteus_dialogs`

坐标单位为 thou（1/1000 英寸），y 轴向上，(0,0) 为图纸中心——与 ISIS 状态栏显示一致。建议用 100 的倍数，让引脚落在 0.1 英寸网格上。

## 验证与测试

[`tests/`](tests/README.md) 下四套回归通过真实 stdio 服务端端到端执行（启动 → 检查 → 属性写入 → 仿真 → 搭建 → 重新编译 → 截图）。测试需要你自备 `.DSN` 夹具工程（不随仓库分发），未配置时会**自动跳过；跳过不等同于通过。**

`examples/full_subtractor.py` 演示在 Proteus 8 上通过 `proteus_build` 搭建带逻辑分析仪的全减器。

仓库还提供一个经过隐私清理的 Proteus 7.8 计数器/显示示例：[counter_display_example.DSN](examples/proteus7_8/counter_display_example.DSN)，使用与验证说明见[示例 README](examples/proteus7_8/README.md)。

## 已知边界（v1）

- 离线 `.DSN` 写入覆盖 **54 种器件白名单**（74LS 系列、阻容、激励源、仪器等），其余走 GUI 路径。
- 7.8 的 `proteus_build` 逐器件处理和验证，且可能为每个器件重启一次 Proteus（O(N) 次重启）；尚未实现事务化批量构建。
- 校验失败**不会自动回滚**，半成品可能原地保留（工程旁有带时间戳的备份）。
- `proteus_logic_capture` 用迹线像素判断"有波形"，暂不支持波形数据导出。
- 同一时间只支持一个 GUI 实例，无会话锁。
- GUI 层基于中文版 Proteus 开发，部分对话框按中文标题匹配（有英文回退）。
- 7.8 服务端只处理独立 `.DSN` 工程，不支持 `.pdsprj`。

## 法律声明

本项目与 Labcenter Electronics **无任何关联，也未获其背书**。Proteus 是 Labcenter Electronics Ltd 的商标。使用本软件必须持有合法的 Proteus 授权；本软件是互操作适配器，通过正常用户界面和文件格式驱动你自己安装的副本，不绕过任何版权保护。

仓库不含任何 Proteus 可执行文件、库文件或破解/许可证补丁文件。`templates/blank.pdsprj` 与 `templates/logic_analyser_7_8.block` 是用于互操作的最小数据，不含 Proteus 安装程序、EXE 或 DLL。隐私清理后的示例 [counter_display_example.DSN](examples/proteus7_8/counter_display_example.DSN) 可能包含 Proteus 生成的器件定义或互操作数据，这些第三方内容的权利归属不因仓库采用 MIT 许可证而改变。DCLOCK 激励源模板在运行时从你自己合法安装目录自带的示例中读取。完整第三方权利信息见 [NOTICE](NOTICE)。仓库内容与 NOTICE 均不构成对 Proteus 或第三方材料的再分发授权。

## 许可证

[MIT](LICENSE)。MIT 许可证仅覆盖本项目原创代码；第三方权利见 [NOTICE](NOTICE)。
