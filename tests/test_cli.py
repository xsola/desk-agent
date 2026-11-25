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
    assert "First answer" in first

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
    assert cli.main(["replay", run]) == 0
    assert "run.finished" in capsys.readouterr().out
