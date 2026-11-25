# Desk Agent

Desk Agent 是一个小型 Python Agent Runtime。它用 DeepSeek 在同一个执行循环里读写工作区、运行 Python 脚本，并通过 MCP 操作 Windows 桌面。终端显示工具调用、结果摘要和任务状态。退出后可以恢复以前的多轮会话。

这个项目参考了混合工具 Agent 的设计思路，独立实现了会话、上下文、执行循环和设备适配。浏览器与 Web 搜索留作后续扩展。

## 快速开始

需要 Python 3.11+ 和 DeepSeek API Key。下面以 Windows PowerShell 为例：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

在本地 `.env` 中填入 `DEEPSEEK_API_KEY`，默认模型为 `deepseek-flash`。环境变量优先于文件配置。已激活虚拟环境时可以直接用 `python`：

```powershell
python run_agent.py
python run_agent.py sessions
python run_agent.py resume
python run_agent.py resume <session_id>
python run_agent.py --prompt "列一下工作区里有哪些文件"
```

直接启动会创建新会话。首条指令先成为临时标题，模型在后台尝试生成短标题。交互时可以用 `/title` 查看标题、用 `/exit` 退出。运行中按 Ctrl+C 可以取消当前任务，回到输入提示符。在输入提示符按 Ctrl+C 或发送 EOF 会退出。

`resume` 显示已有会话并接受会话 ID，回车选最近一条。恢复会读取原来的工作区、对话和滚动摘要。上一次运行如果中断，尚无响应的工具调用会被标记为结果未知。接下来的桌面操作会重新取图。新会话默认共用项目下的 `workspace/`，可以用 `--workspace <path>` 指定独立目录。

## 用 Notepad 跑一次混合任务

1. 在 Windows 的交互式桌面安装并配置单独的 `desktop-mcp` 项目。默认从同级目录 `../desktop-mcp/run_mcp.py` 启动，优先使用其虚拟环境。目录不同时在 `.env` 中设置 `DESKTOP_MCP_SCRIPT` 和 `DESKTOP_MCP_PYTHON`。设备服务需提供 `list_displays`、`screenshot`、`click`、`scroll`、`press_key`、`type_text` 工具。
2. 把示例 CSV 放入工作区，再启用桌面工具：

   ```powershell
   New-Item -ItemType Directory -Force workspace | Out-Null
   Copy-Item evals/sales.csv workspace/sales.csv
   python run_agent.py --desktop
   ```
3. 输入下面的指令：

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
| [运行循环](desk_agent/runtime.py) 与 [规划](desk_agent/planning.py) | 模型流式决策，工具串行执行，更新计划和完成证据。任务有步数和时间预算，最后一轮只允许汇报结果。 |
| [上下文](desk_agent/context.py) 与 [压缩](desk_agent/compaction.py) | 先裁剪过长工具结果，仍超预算时将旧消息整理为滚动摘要。工具调用和应答按组保留，原始消息留在 SQLite。当前用户指令保留原文。 |
| [会话](desk_agent/sessions/store.py) 与 [标题](desk_agent/sessions/titles.py) | 保存持久会话、运行及工具消息。恢复未完成运行时保留未知结果，一次只允许一个进程操作同一会话。 |
| [记忆](desk_agent/memory.py) 与 [Skill](desk_agent/skills.py) | 用户显式要求记住的事实可跨会话检索。检索使用英文词和汉字二元组。Skill 先公开目录，再按需加载本地 Markdown。 |
| [工具注册表](desk_agent/tools/registry.py)、[进程](desk_agent/tools/process.py) 和 [MCP](desk_agent/tools/mcp.py) | 原生工具和设备工具共享参数校验。进程有超时和有界输出预览。MCP 客户端发现并调用桌面服务。 |
| [桌面控制](desk_agent/desktop/controller.py) | 纯聊天和文件任务通常不取图。桌面动作需要新鲜截图，执行后补拍。连续同动作且画面不变时暂停该动作，要求切换路径。 |
| [DeepSeek 适配](desk_agent/models/deepseek.py) 与 [事件](desk_agent/events.py) | 组装流式函数参数，解析用量。保存工具耗时、运行终态、压缩前后估算量等运行信息，截图只在当前运行的内存中维护。 |

可在 `.env` 中设置 `AGENT_CONTEXT_TOKENS`（默认 12000）和 `AGENT_MAX_STEPS`（默认 24）。上下文预算使用本地估算。每轮记录的实际 token 用量来自模型响应，汇总不计辅助标题和摘要调用。

## 验证与评测

```powershell
python -m pytest -q
python -m ruff check .
python evals/report.py
```

自动化测试使用脚本化模型或模拟传输，检查文件和真实 Python 子进程、多轮恢复、标题、压缩、跨会话记忆、工具流式解析和桌面故障处理。使用实际 DeepSeek 和 Windows 桌面时，再按 [评测场景](evals/scenarios.md) 检查产物与轨迹。

运行轨迹位于 `.agent-data/traces/`。评测脚本接受目录或单个 JSONL 文件，汇总终态、耗时、步数、工具数、token 和压缩次数。模型报告 `completed` 后仍应按场景核验文件内容或截图，才能计入评测成功。

用 `python run_agent.py replay <run_id>` 查看记录事件，运行 ID 是轨迹文件的文件名（不含扩展名）。

本地 `.env`、运行数据、工作区和虚拟环境均被 Git 忽略。分享项目时使用 `.env.example` 配置模板和 `evals/sales.csv` 演示数据。
