import argparse
import asyncio
import json
import sys
from contextlib import AsyncExitStack, ExitStack
from dataclasses import replace
from pathlib import Path
from threading import Thread

import httpx

from desk_agent.compaction import Compaction
from desk_agent.config import Settings
from desk_agent.context import MAX_REQUEST_CHARS, Context
from desk_agent.desktop.controller import Desktop
from desk_agent.events import RunTrace
from desk_agent.models.deepseek import DeepSeek
from desk_agent.runtime import Runtime
from desk_agent.sessions.store import SessionBusy, SessionStore
from desk_agent.skills import Skills
from desk_agent.tools.browser import connect_browser
from desk_agent.tools.files import Workspace
from desk_agent.tools.mcp import MCP
from desk_agent.tools.process import Processes
from desk_agent.tools.registry import Registry


class Terminal:
    def __init__(self):
        self.streaming = False

    def flush_line(self) -> None:
        if self.streaming:
            print()
            self.streaming = False

    def emit(self, kind: str, detail: dict) -> None:
        if kind == "model.text":
            if not self.streaming:
                print("Agent > ", end="")
            print(detail["text"], end="", flush=True)
            self.streaming = True
            return
        if kind == "run.started":
            print(f"  运行 {detail['run_id']}")
        elif kind == "tool.started":
            self.flush_line()
            print(f"  调用 {detail['tool']}")
        elif kind == "tool.finished":
            summary = json.dumps(detail["result"], ensure_ascii=False)
            print(f"  结果 {summary[:580]}")
        elif kind == "context.compaction":
            self.flush_line()
            print(f"  上下文 {detail['mode']} · {detail['before']} → {detail['after']} 估算 token")
        elif kind == "memory.recall":
            print(f"  记忆 · 召回 {detail['count']} 条")
        elif kind == "run.budget":
            print("  已接近步数上限")
        elif kind == "run.control":
            self.flush_line()
            print(f"  桌面接管 · {detail['state']}")
        elif kind == "run.steered":
            self.flush_line()
            print(f"  收到 {detail['count']} 条补充指令")
        elif kind == "process.updated":
            self.flush_line()
            print(f"  后台进程 {detail['handle']} · {detail['status']}")
        elif kind == "run.finished":
            self.flush_line()
            description = ": " + detail["detail"] if detail["detail"] else ""
            print(f"  运行 {detail['status']}{description}")

    def prompt(self) -> str:
        self.flush_line()
        return input("\n你 > ").strip()

    async def wait_for_prompt(self) -> str:
        loop = asyncio.get_running_loop()
        result = loop.create_future()

        def settle(value: str | Exception) -> None:
            if result.done():
                return
            if isinstance(value, Exception):
                result.set_exception(value)
            else:
                result.set_result(value)

        def read() -> None:
            try:
                value = self.prompt()
            except Exception as exc:
                value = exc
            if not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(settle, value)
                except RuntimeError:
                    pass  # Ctrl+C can close the loop while stdin is still blocked.

        Thread(target=read, daemon=True).start()
        return await result


async def execute(
    settings: Settings,
    store: SessionStore,
    session_id: str,
    request: str,
    terminal: Terminal,
    processes: Processes | None = None,
) -> str:
    workspace = Workspace(settings.workspace, settings.data)
    registry = Registry()
    workspace.register(registry)
    owns_processes = processes is None
    processes = processes or Processes(workspace)
    processes.register(registry)
    skills = Skills(settings.root / "skills")
    async with AsyncExitStack() as stack:
        if owns_processes:
            stack.push_async_callback(processes.close)
        client = await stack.enter_async_context(httpx.AsyncClient(timeout=45.0, trust_env=False))
        model = DeepSeek(
            client,
            settings.key,
            settings.model,
            settings.model_attempts,
            settings.model_timeout,
            settings.stream_idle_timeout,
            settings.output_tokens,
        )
        summary = (
            DeepSeek(client, settings.key, settings.summary_model)
            if settings.summary_model
            else model
        )
        desktop = None
        if settings.desktop_script is not None:
            mcp = MCP(stack)
            await mcp.connect(settings.desktop_script, settings.desktop_python)
            desktop = Desktop(mcp, workspace, refiner=model)
            desktop.register(registry)
            await skills.discover(mcp)
        if settings.browser_endpoint:
            browser = await stack.enter_async_context(connect_browser(settings.browser_endpoint))
            browser.register(registry)
        context = Context(
            Compaction(store, summary, settings.context_tokens, settings.summary_tokens),
            skills.catalog(),
        )
        runner = Runtime(
            model,
            store,
            session_id,
            context,
            skills,
            registry,
            settings.data / "traces",
            terminal.emit,
            settings.max_steps,
            desktop,
            processes,
            run_timeout=settings.run_timeout,
        )
        return await runner.run(request)


def _columns(store: SessionStore) -> list:
    sessions = store.list_sessions()
    for row in sessions:
        title = row["title"] or "新会话"
        print(f"{row['id']}  {row['updated']}Z  {title}")
    return sessions


def _choose_session(
    store: SessionStore, args: argparse.Namespace, settings: Settings
) -> str | None:
    if args.command != "resume":
        return store.create(settings.workspace)
    if args.session_id:
        if store.get(args.session_id) is None:
            raise ValueError("找不到指定的会话。")
        return args.session_id
    sessions = _columns(store)
    if not sessions:
        raise ValueError("还没有会话。直接运行脚本可新建会话。")
    chosen = input("输入会话 ID（回车选最近，q 退出）> ").strip()
    if chosen == "q":
        return None
    if not chosen:
        return sessions[0]["id"]
    if store.get(chosen) is None:
        raise ValueError("找不到指定的会话。")
    return chosen


def _args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Local workspace and desktop agent")
    parser.add_argument("--desktop", action="store_true", help="Connect to local Windows desktop")
    parser.add_argument("--browser", action="store_true", help="Connect to BROWSER_CDP_URL")
    parser.add_argument("--workspace", type=Path, help="Workspace for new sessions")
    parser.add_argument("--prompt", help="Run one instruction and exit")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("sessions", help="List saved sessions")
    replay = commands.add_parser("replay", help="Show recorded events for one run")
    replay.add_argument("run_id")
    resume = commands.add_parser("resume", help="Choose or resume a conversation")
    resume.add_argument("session_id", nargs="?")
    control = commands.add_parser("control", help="Send a control to an active session")
    control.add_argument("session_id")
    control.add_argument("action", choices=["message", "pause", "resume"])
    control.add_argument("text", nargs="?")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _args(argv)
    root = Path(__file__).resolve().parent.parent
    store = None
    try:
        settings = Settings.load(
            root, workspace=args.workspace, desktop=args.desktop, browser=args.browser
        )
        store = SessionStore(settings.data / "sessions.sqlite3")
        if args.command == "sessions":
            _columns(store)
            return 0
        if args.command == "replay":
            for event in RunTrace.replay(settings.data / "traces", args.run_id):
                print(json.dumps(event, ensure_ascii=False))
            return 0
        if args.command == "control":
            if args.action == "message":
                if not args.text or not args.text.strip() or len(args.text) > MAX_REQUEST_CHARS:
                    raise ValueError(f"Enter a message of 1 to {MAX_REQUEST_CHARS} characters.")
            elif args.text is not None:
                raise ValueError("Only the message control accepts text.")
            if not store.submit_control(args.session_id, args.action, args.text or ""):
                raise ValueError("No active run in that session.")
            return 0
        if not settings.key:
            raise ValueError("请先在 .env 中设置 DEEPSEEK_API_KEY。")
        session_id = _choose_session(store, args, settings)
        if session_id is None:
            return 0
        with store.hold(session_id), asyncio.Runner() as loop:
            return _interact(loop, store, session_id, settings, args)
    except (ValueError, SessionBusy, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (EOFError, KeyboardInterrupt):
        return 130
    finally:
        if store is not None:
            store.close()


def _interact(loop, store: SessionStore, session_id: str, settings: Settings, args) -> int:
    session = store.get(session_id)
    if args.command == "resume":
        settings = replace(settings, workspace=Path(session["workspace"]))
        recovery = store.recover(session_id)
        if recovery:
            print(recovery)
        last = store.last_run(session_id)
        if last:
            print(f"上次运行 {last['status']} {last['detail']}".strip())
            for message in store.recent_conversation(session_id):
                label = "你" if message["role"] == "user" else "Agent"
                preview = " ".join((message["content"] or "").split())
                if preview:
                    print(f"  {label} > {preview[:300]}{'…' if len(preview) > 300 else ''}")
    print(f"会话 {session_id} · {session['title'] or '新会话'}")
    print(f"工作区 {settings.workspace} · /exit 退出，Ctrl+C 取消运行")
    terminal = Terminal()
    processes = Processes(Workspace(settings.workspace, settings.data))
    try:
        return _prompt_loop(loop, store, session_id, settings, args, terminal, processes)
    finally:
        loop.run(processes.close())


def _prompt_loop(loop, store, session_id, settings, args, terminal, processes) -> int:
    while True:
        request = args.prompt if args.prompt is not None else loop.run(terminal.wait_for_prompt())
        if request == "/exit":
            return 0
        if request == "/title":
            print(store.get(session_id)["title"] or "新会话")
        elif request and len(request) <= MAX_REQUEST_CHARS:
            try:
                with ExitStack() as locks:
                    if settings.desktop_script is not None:
                        locks.enter_context(store.hold("desktop"))
                    status = loop.run(
                        execute(settings, store, session_id, request, terminal, processes)
                    )
            except KeyboardInterrupt:
                terminal.flush_line()
                if args.prompt is not None:
                    return 130
                continue
            except (OSError, ValueError, SessionBusy) as exc:
                print(str(exc), file=sys.stderr)
                status = "failed"
            except Exception as exc:
                print(f"运行初始化失败 · {type(exc).__name__}", file=sys.stderr)
                status = "failed"
            if args.prompt is not None:
                return 0 if status == "completed" else 1
        elif len(request) > MAX_REQUEST_CHARS:
            print(f"指令长度请控制在 {MAX_REQUEST_CHARS} 字符以内。", file=sys.stderr)
        if args.prompt is not None:
            return 2
