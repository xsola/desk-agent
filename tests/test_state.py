import asyncio
import json

from desk_agent.compaction import Compaction
from desk_agent.memory import Memory
from desk_agent.sessions.store import SessionStore
from desk_agent.tools.files import Workspace
from desk_agent.tools.process import Processes


class Summarizer:
    async def complete(self, messages, *, max_tokens):
        return "Summary: established input.csv and created output.txt."


def test_compaction_preserves_anchor_and_tool_pairing(tmp_path):
    store = SessionStore(tmp_path / "state.sqlite")
    session_id = store.create(tmp_path / "workspace")
    task = store.start_run(session_id, "Keep this original user request")
    for i in range(12):
        store.append(
            session_id,
            task,
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"call-{i}",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": "{}"},
                    }
                ],
            },
        )
        store.append(
            session_id, task, {"role": "tool", "tool_call_id": f"call-{i}", "content": "汉" * 1600}
        )
    compact = Compaction(store, Summarizer(), 4600)
    events = []
    first = asyncio.run(compact.prepare(session_id, 1000, lambda *event: events.append(event)))
    second = asyncio.run(compact.prepare(session_id, 1000, lambda *event: events.append(event)))
    for summary, history in [first, second]:
        assert "output.txt" in summary
        assert history[0]["content"] == "Keep this original user request"
        pairs = {call["id"] for item in history for call in item.get("tool_calls", [])}
        assert pairs == {item["tool_call_id"] for item in history if item["role"] == "tool"}
    assert store.get(session_id)["summary_through"] > 1
    assert events[0][1]["after"] < events[0][1]["before"]
    assert len(store.history(session_id)) == 25
    another = store.create(tmp_path / "workspace")
    hits = asyncio.run(Memory(store, another).search_history("output.txt"))
    assert hits["matches"][0]["source_session"] == session_id
    assert "Keep this original user request" in hits["matches"][0]["user_inputs"]
    compact.observe_usage(1000, {"prompt_tokens": 1500})
    assert compact.estimated_budget < 4600
    store.close()


def test_summary_failure_preserves_durable_cursor_and_archive(tmp_path):
    class Offline:
        async def complete(self, messages, *, max_tokens):
            raise RuntimeError("offline")

    store = SessionStore(tmp_path / "state.sqlite")
    session = store.create(tmp_path)
    run = store.start_run(session, "Keep this request")
    for _ in range(10):
        store.append(session, run, {"role": "assistant", "content": "recent evidence " * 400})
    events = []
    summary, messages = asyncio.run(
        Compaction(store, Offline(), 8000).prepare(
            session, 1000, lambda *event: events.append(event)
        )
    )
    assert summary
    assert messages[0]["content"] == "Keep this request"
    assert store.get(session)["summary_through"] == 0
    assert not store.archive_chunks("another-session")
    assert events[-1][1]["mode"] == "fallback"
    store.close()


def test_resume_marks_pending_actions_unknown(tmp_path):
    store = SessionStore(tmp_path / "state.sqlite")
    session_id = store.create(tmp_path / "workspace")
    task = store.start_run(session_id, "click save")
    store.append(
        session_id,
        task,
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "a",
                    "type": "function",
                    "function": {"name": "desktop_click", "arguments": "{}"},
                }
            ],
        },
    )
    assert store.recover(session_id)
    assert store.last_run(session_id)["status"] == "interrupted"
    tool_message = store.history(session_id)[-1][1]
    assert tool_message["tool_call_id"] == "a"
    assert json.loads(tool_message["content"])["status"] == "outcome_unknown"
    assert store.recover(session_id) is None
    store.close()


def test_process_times_out_and_secrets_are_excluded(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    workspace = Workspace(tmp_path / "workspace")
    script = (
        "import os, time\n"
        "assert 'DEEPSEEK_API_KEY' not in os.environ\n"
        "print('ready', flush=True)\n"
        "time.sleep(30)\n"
    )
    asyncio.run(workspace.write("slow.py", script))
    result = asyncio.run(Processes(workspace).run("slow.py", timeout_seconds=1))
    assert result["status"] == "timeout"
    assert "ready" in result["output"]
    assert result["seconds"] < 12


def test_project_script_can_import_sibling_module(tmp_path):
    workspace = Workspace(tmp_path / "workspace")
    asyncio.run(workspace.write("game/logic.py", "score = 42"))
    asyncio.run(workspace.write("game/check.py", "from logic import score\nprint(score)"))
    result = asyncio.run(Processes(workspace).run("game/check.py"))
    assert result["exit_code"] == 0 and result["output"].strip() == "42"


def test_visual_history_evicts_in_batches():
    from desk_agent.context import ObservationWindow
    from desk_agent.contracts import Observation

    window = ObservationWindow(keep=3, interval=8)
    for i in range(10):
        window.append(Observation(str(i), str(i)))
    assert len(window.items) == 10
    window.append(Observation("10", "10"))
    assert [item.label for item in window.items] == ["8", "9", "10"]
    window.append(Observation("9", "new screenshot"), replace_label=True)
    assert [(i.label, i.image) for i in window.items] == [
        ("8", "8"), ("10", "10"), ("9", "new screenshot"),
    ]


def test_short_task_history_survives_upgrade_and_reopen(tmp_path):
    path = tmp_path / "memory.sqlite"
    store = SessionStore(path)
    first = store.create(tmp_path)
    run = store.start_run(first, "Export the ledger")
    store.finish(first, run, "completed", answer={"role": "assistant", "content": "Saved q4.csv"})
    second = store.create(tmp_path)
    for upgrade in (False, True):
        if upgrade:
            with store.db:
                store.db.execute("DELETE FROM history_chunks")
                store.db.execute("DELETE FROM history_archives")
                store.db.execute("PRAGMA user_version = 0")
        store.close()
        store = SessionStore(path)
        hits = asyncio.run(Memory(store, second).search_history("ledger"))
        assert [entry["summary"] for entry in hits["matches"]] == ["completed: Saved q4.csv"]
        assert hits["matches"][0]["matched_excerpt"] == "Export the ledger"
        assert store.get(first)["summary_through"] == 0
    store.close()


def test_force_trim_keeps_current_call_pair_and_original_data(tmp_path):
    store = SessionStore(tmp_path / "state.sqlite")
    session = store.create(tmp_path)
    run = store.start_run(session, "inspect")
    store.append(session, run, {"role": "assistant", "tool_calls": [
        {"id": "a", "function": {"name": "read_file", "arguments": "{}"}}
    ]})
    store.append(session, run, {"role": "tool", "tool_call_id": "a", "content": "x" * 9000})
    compact = Compaction(store, Summarizer(), 550)
    events = []
    _, history = asyncio.run(compact.prepare(session, 180, lambda *e: events.append(e)))
    assert events[-1][1]["mode"] == "force_trim"
    assert events[-1][1]["after"] <= 550
    assert [m["role"] for m in history] == ["user", "assistant", "tool"]
    assert len(store.history(session)[-1][1]["content"]) == 9000
    store.close()
