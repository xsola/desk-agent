from dataclasses import replace

from desk_agent import cli
from desk_agent.config import Settings
from desk_agent.contracts import ModelReply
from desk_agent.sessions.store import SessionStore


def test_script_entry_creates_lists_resumes_and_replays(tmp_path, monkeypatch, capsys):
    settings = Settings(tmp_path, tmp_path / "state", tmp_path / "workspace", "fake-key")
    monkeypatch.setattr(
        cli.Settings,
        "load",
        lambda root, **kwargs: replace(settings, root=tmp_path),
    )

    class FakeModel:
        async def complete(self, messages, *, max_tokens):
            return "Short title"

        async def turn(self, messages, tools, on_text):
            content = messages[-1]["content"]
            text = "First answer" if content == "First task" else "Continued"
            if content == "Follow-up":
                assert any(message.get("content") == "First answer" for message in messages)
            on_text(text)
            return ModelReply(text)

    monkeypatch.setattr(cli, "DeepSeek", lambda *_: FakeModel())
    assert cli.main(["--prompt", "First task"]) == 0
    first = capsys.readouterr().out
    assert first.count("First answer") == 1
    assert "对话 1 · 模型步 1" in first
    assert "缓存命中 —" in first

    store = SessionStore(settings.data / "sessions.sqlite3")
    session = store.list_sessions()[0]["id"]
    run = store.last_run(session)["id"]
    store.close()

    assert cli.main(["sessions"]) == 0
    assert "Short title" in capsys.readouterr().out
    assert cli.main(["--prompt", "Follow-up", "resume", session]) == 0
    resumed = capsys.readouterr().out
    assert "First answer" in resumed
    assert "Continued" in resumed
    assert "对话 2 · 模型步 1" in resumed
    assert cli.main(["replay", run]) == 0
    assert "run.finished" in capsys.readouterr().out


def test_terminal_distinguishes_tool_progress_final_answer_and_usage(capsys):
    terminal = cli.Terminal(budget=8000)
    terminal.emit("run.started", {"run_id": "run"})
    for step, hits in enumerate([0, 80], 1):
        terminal.emit("model.started", {"step": step, "estimated_tokens": 95})
        terminal.emit("model.delta", {"text": "draft"})
        terminal.emit("model.finished", {"usage": {
            "prompt_tokens": 100, "completion_tokens": 9, "prompt_cache_hit_tokens": hits,
        }})
    result = {"tool": "process_once", "result": {"output_tail": "private output"}}
    terminal.emit("tool.started", result)
    terminal.emit("tool.finished", result)
    terminal.emit("model.text", {"text": "final"})
    terminal.emit("run.finished", {"status": "completed", "detail": ""})
    compact = capsys.readouterr().out
    assert "process_once" in compact and "private output" not in compact
    assert "draft" not in compact and compact.count("Agent > final") == 1
    assert "上下文 100/8000 · 本轮输入 200 · 输出 18 · 缓存命中 80" in compact
    terminal.verbose = True
    terminal.emit("tool.finished", result)
    assert "private output" in capsys.readouterr().out


def test_routine_trim_is_verbose_only(capsys):
    terminal = cli.Terminal()
    detail = {"mode": "trim", "before": 4600, "after": 4000}
    terminal.emit("context.compaction", detail)
    assert capsys.readouterr().out == ""
    terminal.verbose = True
    terminal.emit("context.compaction", detail)
    assert "4600 → 4000" in capsys.readouterr().out


def test_tool_preview_shows_purpose_and_bounds_code():
    import json

    args = json.dumps({"purpose": "读取显卡名称", "code": "import subprocess\n" + "x" * 200})
    line = cli.tool_preview("process_once", args, 75)
    assert line.startswith("读取显卡名称 · process_once · import subprocess ")
    assert len(line) == 75 and line.endswith("…")
    assert cli.tool_preview("list_files", "{}", 75) == "list_files · ."
    assert cli.tool_preview("process_once", "{", 75) == "process_once"
