import asyncio
import json

from desk_agent.compaction import Compaction
from desk_agent.context import Context
from desk_agent.contracts import ModelReply, ToolCall
from desk_agent.runtime import Runtime
from desk_agent.sessions.store import SessionStore
from desk_agent.skills import Skills
from desk_agent.tools.files import Workspace
from desk_agent.tools.process import Processes
from desk_agent.tools.registry import Registry


def call(name, arguments, number):
    return ToolCall(f"call-{number}", name, json.dumps(arguments))


class ScriptedModel:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.requests = []

    async def complete(self, messages, *, max_tokens):
        return "文本报表"

    async def turn(self, messages, tools, on_text):
        self.requests.append(messages)
        result = next(self.replies)
        if result.text:
            on_text(result.text)
        return result


def make_runtime(tmp_path, model, store, session_id, *, steps=24):
    registry = Registry()
    workspace = Workspace(tmp_path / "workspace")
    workspace.register(registry)
    Processes(workspace).register(registry)
    skills = Skills(tmp_path / "skills")
    return Runtime(
        model,
        store,
        session_id,
        Context(Compaction(store, model, 12000), skills.catalog()),
        skills,
        registry,
        tmp_path / "traces",
        lambda *_: None,
        steps,
    )


def test_tool_loop_title_memory_and_resume(tmp_path):
    store = SessionStore(tmp_path / "state" / "database.sqlite")
    session_id = store.create(tmp_path / "workspace")
    script = "from pathlib import Path\nPath('report.txt').write_text('total=42', encoding='utf8')"
    model = ScriptedModel(
        [
            ModelReply(calls=[call("write_file", {"path": "generate.py", "content": script}, 1)]),
            ModelReply(calls=[call("process_run", {"script": "generate.py"}, 2)]),
            ModelReply(calls=[call("read_file", {"path": "report.txt"}, 3)]),
            ModelReply(calls=[call("remember", {"fact": "报表合计一律保留两位小数"}, 4)]),
            ModelReply(
                calls=[call("finish_task", {"outcome": "completed", "summary": "已生成报表"}, 5)]
            ),
        ]
    )
    runtime = make_runtime(tmp_path, model, store, session_id)
    assert asyncio.run(runtime.run("生成报表，记住报表合计一律保留两位小数")) == "completed"
    assert store.get(session_id)["title"] == "文本报表"
    assert (tmp_path / "workspace" / "report.txt").read_text() == "total=42"
    assert any("total=42" in (row.get("content") or "") for row in model.requests[-1])
    store.close()

    resumed = SessionStore(tmp_path / "state" / "database.sqlite")
    model = ScriptedModel([ModelReply("合计是 42")])
    runtime = make_runtime(tmp_path, model, resumed, session_id)
    assert asyncio.run(runtime.run("刚才合计是多少？")) == "completed"
    assert "已生成报表" in [msg.get("content") for msg in model.requests[0]]

    new_id = resumed.create(tmp_path / "workspace")
    model = ScriptedModel([ModelReply("保留两位小数")])
    runtime = make_runtime(tmp_path, model, resumed, new_id)
    assert asyncio.run(runtime.run("生成新的报表，合计仍沿用之前格式")) == "completed"
    assert "报表合计一律保留两位小数" in model.requests[0][0]["content"]
    resumed.close()


def test_budget_prevents_model_from_running_unadvertised_tools(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite")
    session_id = store.create(tmp_path / "workspace")
    model = ScriptedModel(
        [
            ModelReply(calls=[call("list_files", {}, 1)]),
            ModelReply(
                calls=[
                    call("write_file", {"path": "unexpected.txt", "content": "unexpected"}, 2),
                ]
            ),
        ]
    )
    status = asyncio.run(make_runtime(tmp_path, model, store, session_id, steps=2).run("test"))
    assert status == "incomplete"
    assert not (tmp_path / "workspace" / "unexpected.txt").exists()
    assert "task_is_finishing" in store.history(session_id)[-1][1]["content"]
    store.close()
