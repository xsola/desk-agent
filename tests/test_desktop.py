import asyncio
import base64
import io

from PIL import Image

from desk_agent.contracts import ToolResult
from desk_agent.desktop.controller import Desktop
from desk_agent.tools.files import Workspace


def image_url():
    data = io.BytesIO()
    Image.new("RGB", (100, 100), color="white").save(data, format="PNG")
    return "data:image/png;base64," + base64.b64encode(data.getvalue()).decode()


class DesktopStub:
    def __init__(self):
        self.image = image_url()
        self.frames = 0
        self.actions = 0
        self.succeed = True

    async def call(self, name, args):
        if name == "screenshot":
            self.frames += 1
            return ToolResult({"frame_id": str(self.frames), "display_id": "main"}, self.image)
        self.actions += 1
        if not self.succeed:
            return ToolResult({"error": "mcp_transport"})
        return ToolResult({"status": "executed"})


def test_desktop_requires_fresh_frame_and_blocks_unchanged_repetition(tmp_path):
    async def exercise():
        mcp = DesktopStub()
        desktop = Desktop(mcp, Workspace(tmp_path))
        assert (await desktop.act("click", x=2, y=3)).data["error"] == "observation_required"
        await desktop.observe()
        assert (await desktop.act("click", frame_id="old")).data["error"] == "stale_frame"
        for _ in range(3):
            result = await desktop.act("click", frame_id=desktop.meta["frame_id"], x=2, y=3)
            assert result.data["status"] == "executed"
        result = await desktop.act("click", frame_id=desktop.meta["frame_id"], x=2, y=3)
        assert result.data["error"] == "desktop_stalled"
        assert mcp.actions == 3
        assert mcp.frames == 4

    asyncio.run(exercise())


def test_unknown_action_requires_new_observation(tmp_path):
    async def exercise():
        mcp = DesktopStub()
        mcp.succeed = False
        desktop = Desktop(mcp, Workspace(tmp_path))
        await desktop.observe()
        result = await desktop.act("press_key", key="enter")
        assert result.data["status"] == "outcome_unknown"
        assert (await desktop.act("press_key", key="enter")).data["error"] == "observation_required"
        assert mcp.actions == 1

    asyncio.run(exercise())


def test_refinement_uses_latest_frame_and_maps_crop_coordinates(tmp_path):
    class Refiner:
        async def complete(self, messages, *, max_tokens):
            image = messages[-1]["content"][1]["image_url"]["url"]
            with Image.open(io.BytesIO(base64.b64decode(image.split(",")[1]))) as crop:
                assert crop.size == (30, 40)
            return '{"x":172,"y":179}'

    async def exercise():
        desktop = Desktop(DesktopStub(), Workspace(tmp_path), refiner=Refiner())
        await desktop.observe()
        await desktop.observe()
        assert "historical" in desktop.recent_observations()[0].label
        assert (await desktop.refine("1", 20, 10, 30, 40, "button"))["error"] == "stale_frame"
        assert await desktop.refine("2", 20, 10, 30, 40, "button") == {
            "x": 25,
            "y": 17,
            "frame_id": "2",
        }
        desktop.reset_observation()
        assert desktop.recent_observations() == []
        assert (await desktop.refine("2", 20, 10, 30, 40, "button"))[
            "error"
        ] == "observation_required"

    asyncio.run(exercise())
