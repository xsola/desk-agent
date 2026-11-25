import asyncio
import sys
from contextlib import AsyncExitStack
from pathlib import Path

from desk_agent.compaction import Compaction
from desk_agent.context import Context
from desk_agent.desktop.controller import Desktop
from desk_agent.sessions.store import SessionStore
from desk_agent.tools.files import Workspace
from desk_agent.tools.mcp import MCP


def test_stdio_image_reaches_model_context_without_being_persisted(tmp_path):
    async def exercise():
        async with AsyncExitStack() as stack:
            mcp = MCP(stack)
            launcher = Path(__file__).with_name("desktop_server_fixture.py")
            await mcp.connect(launcher, Path(sys.executable))
            assert "screenshot" in mcp.tools
            gui = Desktop(mcp, Workspace(tmp_path / "workspace"))
            shot = await gui.observe()
            assert shot.data["display_id"] == "main"
            assert shot.image_url.startswith("data:image/png;base64,")
            store = SessionStore(tmp_path / "sessions.sqlite")
            session = store.create(gui.workspace.root)
            store.start_run(session, "Observe the desktop")
            context = Context(Compaction(store, None, 12000), "")
            messages = await context.assemble(
                session,
                [],
                [],
                [],
                gui.caption,
                gui.image,
                lambda *_: None,
            )
            assert messages[-1]["content"][1]["image_url"]["url"] == shot.image_url
            assert len(store.history(session)) == 1
            store.close()

    asyncio.run(exercise())
