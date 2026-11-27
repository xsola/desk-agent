# Desk Agent

Desk Agent 是一个使用 DeepSeek 的命令行 Agent，可以读写工作区、运行 Python 脚本，并在退出后恢复会话。默认运行 `python run_agent.py` 即可使用本仓库内置的文件和进程工具。

**想让 Agent 截屏或操作鼠标键盘？** 桌面工具由独立的 GitHub 仓库 [xsola/desktop-mcp](https://github.com/xsola/desktop-mcp) 提供。首次使用请先按[桌面安装步骤](#接入-windows-桌面工具)将它克隆到本机并安装依赖，再从本仓库运行 `python run_agent.py --desktop`。每次执行桌面任务时，Desk Agent 会自动启动本机的 MCP 服务子进程。

| 想做什么 | 启动方式 | 工具来源与依赖 |
|---|---|---|
| 查本机信息、处理文件、编写并运行程序 | `python run_agent.py` | Desk Agent 内置工作区和 Python 工具 |
| 截屏、点击、滚动、按键或输入文字 | `python run_agent.py --desktop` | 在工作区工具基础上，通过 stdio 调用本机 Desktop MCP 服务 |
| 读取网页、操作标签页和页面元素 | `python run_agent.py --browser` | Playwright 通过 CDP 连接浏览器；可与 `--desktop` 同时启用 |

## 快速开始

需要 Python 3.11+ 和 DeepSeek API Key。在已激活的 Python 虚拟环境中，从项目根目录安装依赖。

```sh
python -m pip install -e ".[dev]"
```

首次配置时，将 `.env.example` 复制为 `.env`，然后填入 `DEEPSEEK_API_KEY`。默认模型为 `deepseek-flash`，环境变量优先于文件配置。

```sh
python run_agent.py
python run_agent.py sessions
python run_agent.py resume
python run_agent.py resume "SESSION_ID"
python run_agent.py --prompt "列一下工作区里有哪些文件"
```

直接启动会创建新会话。首条指令先成为临时标题，模型在后台尝试生成短标题。交互时可以用 `/title` 查看标题、用 `/exit` 退出。运行中按 Ctrl+C 可以取消当前任务，回到输入提示符。在输入提示符按 Ctrl+C 或发送 EOF 会退出。

默认显示每步操作的目的、工具名和截短的参数预览，再显示最终答复。在输入提示符键入 `/verbose` 可以切换简略或详细模式，也可以用 `python run_agent.py --verbose` 启动。详细模式会显示工具结果摘要。状态栏显示会话轮次、本轮模型步数、最近请求的上下文 token 数和配置预算，以及本轮主循环累计的输入、输出和缓存命中 token 数。请求前的估算值带 ≈，接口没有提供的用量显示为 —。后台标题、摘要等辅助模型请求不计入这些统计。

`resume` 显示已有会话并接受会话 ID，回车选最近一条。也可以把示例中的 `SESSION_ID` 换成实际的会话 ID。恢复会读取原来的工作区、对话和滚动摘要。上一次运行如果中断，已派发的待响应调用会标记为结果未知，尚未派发的调用会标记为未执行。接下来的桌面操作会重新取图。新会话默认共用项目下的 `workspace/`，可以用 `--workspace <path>` 指定独立目录。

## 运行中补充指令与接管

在另一个终端用 `sessions` 查到正在运行的会话 ID，再发送控制指令。

```sh
python run_agent.py control SESSION_ID message "把输出改为 report.md"
python run_agent.py control SESSION_ID pause
python run_agent.py control SESSION_ID resume
```

控制指令在模型和工具之间的检查点生效。看到终端显示 `paused` 后可手动操作桌面，运行中已经派发的调用会先返回。恢复后需要重新取得桌面截图。后台 Python 进程在暂停期间继续运行，可在后续轮次用 `process_list` 查看。后台句柄在当前 CLI 进程内可跨轮次使用，退出 CLI 时会清理。

## 接入浏览器

安装 `python -m pip install -e ".[browser]"`，为测试启动带独立用户目录的 Chromium 或 Chrome，并启用本机 CDP，例如传入 `--remote-debugging-port=9222 --user-data-dir=<临时目录>`。在 `.env` 中设置 `BROWSER_CDP_URL=http://127.0.0.1:9222`，再运行 `python run_agent.py --browser`。浏览器工具可与 `--desktop` 一起启用。

浏览器交互会返回新的页面文本和元素引用。复杂页面可用 `browser_snapshot` 的元素偏移和 `browser_read` 的文本偏移分页查看。浏览器截图和工作区图片作为视觉附件进入模型上下文。

工作区图片交给模型查看一次。文件更新后可用 `read_image` 读取新版本。详细模式会显示常规工具结果裁剪（`trim`），生成历史摘要等事件在简略模式下也会显示。

## 接入 Windows 桌面工具

Desk Agent 安装时会带上 Python 的 `mcp` 客户端 SDK。提供屏幕和键鼠工具的 `desktop-mcp` 服务端需要单独安装。使用 Windows 10 1703 或更新版本、Python 3.11+，并在当前用户的交互式桌面中运行。[Desktop MCP 安装说明](https://github.com/xsola/desktop-mcp#readme)

默认布局是 `desk-agent` 和 `desktop-mcp` 两个目录同级。首次安装时，从 `desk-agent` 根目录运行以下 PowerShell 命令。如果同级目录已有 `desktop-mcp` 源码，可从创建虚拟环境那行开始。

```powershell
git clone https://github.com/xsola/desktop-mcp.git ../desktop-mcp
python -m venv ../desktop-mcp/.venv
../desktop-mcp/.venv/Scripts/python.exe -m pip install -r ../desktop-mcp/requirements.txt
../desktop-mcp/.venv/Scripts/python.exe ../desktop-mcp/run_mcp.py --version
python run_agent.py --desktop
```

最后一行使用 Desk Agent 的 Python 启动交互会话。收到任务后，Desk Agent 会用服务端解释器运行 `run_mcp.py`，通过标准输入输出握手并发现工具，任务结束后关闭连接。服务端优先使用自己的虚拟环境；指定的解释器不存在时会回退到运行 Desk Agent 的 Python，此时该环境也需要安装服务端依赖。

如果服务端位于其他目录，在 **desk-agent 的 `.env`** 中设置脚本和解释器路径。相对路径以 `desk-agent` 项目根目录为基准。

```dotenv
DESKTOP_MCP_SCRIPT=D:/tools/desktop-mcp/run_mcp.py
DESKTOP_MCP_PYTHON=D:/tools/desktop-mcp/.venv/Scripts/python.exe
```

连接成功后，Desk Agent 会检查六个工具：`list_displays`、`screenshot`、`click`、`scroll`、`press_key` 和 `type_text`。启动时报 `Desktop MCP script was not found`，检查 `DESKTOP_MCP_SCRIPT`；报 `Desktop MCP is missing tools`，核对服务端入口和它提供的工具。

### 用 Notepad 跑一次混合任务

在 `desk-agent` 根目录操作。

1. 把示例 CSV 放入工作区，再启用桌面工具。

   ```sh
   python -c "from pathlib import Path; from shutil import copyfile; workspace = Path('workspace'); workspace.mkdir(exist_ok=True); copyfile('evals/sales.csv', workspace / 'sales.csv')"
   python run_agent.py --desktop
   ```
2. 输入下面的指令。

   > 用 text-report Skill，编写并运行 Python 脚本，把 sales.csv 的行数和金额合计写到 report.txt。金额保留两位小数。用 Notepad 打开报表并根据截图核对结果。

预期文件有 **3 条记录，合计 18.00**。终端可以看到规划、文件、进程、截图和完成事件。用 `python run_agent.py --desktop resume` 恢复后，可以继续要求修改报表。要演示跨会话记忆，先说「请记住，所有报表的金额固定保留两位小数」，再新建会话并询问报表格式。

`--desktop` 启动本机 MCP 服务并把需要的截图发送给 DeepSeek。用单独的演示桌面或只打开任务相关窗口。进程工具使用当前用户权限运行工作区内的 Python 脚本，工作目录限制和清理子进程环境变量属于工具层约束，执行环境本身没有操作系统级隔离。

## 架构

```mermaid
flowchart TD
    CLI["Python CLI · 新建 / 恢复"]
    SESS["会话与标题"]
    DB[("SQLite · 消息 / 摘要 / 记忆")]
    AGENT["Agent Loop · 规划 / 预算 / 终止"]
    CTX["上下文 · 压缩 / 召回 / 最新截图"]
    MODEL["DeepSeek · 流式回复和工具调用"]
    TOOLS["工具注册表 · Schema 校验"]
    LOCAL["文件 / Python / Skill"]
    GUI["桌面控制 · 取图 / 验证 / 停滞"]
    MCP["stdio MCP 客户端 → desktop-mcp"]
    TRACE["JSONL 轨迹 → 终端 / 评测"]

    CLI --> SESS
    SESS <--> DB
    CLI --> AGENT
    AGENT --> CTX
    DB <--> CTX
    CTX --> MODEL
    MODEL --> AGENT
    AGENT --> TOOLS
    TOOLS --> LOCAL
    TOOLS --> GUI
    GUI --> MCP
    GUI --> CTX
    AGENT --> TRACE
```

| 从哪读 | 实现 |
|---|---|
| [运行循环](desk_agent/runtime.py) 与 [规划](desk_agent/planning.py) | 工具串行执行，运行中可插话或接管。已有计划连续 12 个模型步骤未更新时，下一步核对进度或提交结果。最后一步专用于收尾。 |
| [上下文](desk_agent/context.py) 与 [压缩](desk_agent/compaction.py) | 优先缩减旧工具结果，之后按组增量摘要，保护当前指令和最近工具交互。原始消息留在 SQLite，预算用模型使用量校准。 |
| [会话](desk_agent/sessions/store.py) 与 [标题](desk_agent/sessions/titles.py) | 保存持久会话、运行及工具消息。恢复未完成运行时保留未知结果，一次只允许一个进程操作同一会话。 |
| [记忆](desk_agent/memory.py) 与 [Skill](desk_agent/skills.py) | 显式记忆可自动召回，历史压缩摘要和已结束任务的答复可用 `search_history` 查询。两者按英文词和中文二元组匹配。Skill 从本地 Markdown 加载，设备端提供 `list_skills` 和 `read_skill` 时也可按需读取。 |
| [文件](desk_agent/tools/files.py)、[进程](desk_agent/tools/process.py) 和 [浏览器](desk_agent/tools/browser.py) | 文件支持精确编辑、搜索、路径匹配和图片读取。后台 Python 脚本支持查询、日志、输入和停止。CDP 浏览器工具按连接启用。 |
| [桌面控制](desk_agent/desktop/controller.py) | 桌面动作依赖最新截图，执行后补拍。桌面截图积累到 11 张时保留最近 3 张，普通视觉附件积累到 10 张时保留最近 8 张；上下文不足时优先移除历史图片。近期截图供比较，可对最新截图的局部区域做坐标精修。连续相同动作且画面不变时拦截重复动作。 |
| [DeepSeek 适配](desk_agent/models/deepseek.py) 与 [事件](desk_agent/events.py) | 组装流式函数参数，解析用量。保存工具耗时、运行终态、压缩前后估算量等运行信息，截图只在当前运行的内存中维护。 |

单次主模型回复的输出上限由 `AGENT_OUTPUT_TOKENS` 控制（默认 32000）。可在 `.env` 中设置 `AGENT_CONTEXT_TOKENS`（默认 150000）、`AGENT_MAX_STEPS`（默认 300）、`AGENT_SUMMARY_MODEL`（默认沿用主模型）和 `AGENT_SUMMARY_TOKENS`（默认 900）。整次运行默认最多 7200 秒（`AGENT_RUN_TIMEOUT`）。主循环的模型请求遇到临时故障最多尝试 3 次（`AGENT_MODEL_ATTEMPTS`，含首次），每次上限 600 秒（`AGENT_MODEL_TIMEOUT`），流连续 30 秒没有数据事件则中断本次尝试（`AGENT_STREAM_IDLE_TIMEOUT`）。每轮记录的实际 token 用量来自模型响应，汇总不计辅助标题、摘要和坐标精修调用。

## 验证与评测

```sh
python -m pytest -q
python -m ruff check .
python evals/report.py
```

自动化测试使用脚本化模型或模拟传输，检查文件和真实 Python 子进程、多轮恢复、标题、压缩、跨会话记忆、插话与接管、工具流式解析和桌面故障处理。安装浏览器依赖后，可将 `DESK_AGENT_TEST_CHROMIUM` 设为 Chromium 可执行文件路径，运行本机 CDP 集成测试。使用实际 DeepSeek 和 Windows 桌面时，再按 [评测场景](evals/scenarios.md) 检查产物与轨迹。

运行轨迹位于 `.agent-data/traces/`。评测脚本接受目录或单个 JSONL 文件，汇总终态、耗时、步数、工具数、token 和压缩次数。模型报告 `completed` 后仍应按场景核验文件内容或截图，才能计入评测成功。

用 `python run_agent.py replay <run_id>` 查看记录事件，运行 ID 是轨迹文件的文件名（不含扩展名）。

本地 `.env`、运行数据、工作区和虚拟环境均被 Git 忽略。分享项目时使用 `.env.example` 配置模板和 `evals/sales.csv` 演示数据。

## 许可证

本项目采用 [MIT 许可证](LICENSE)。
