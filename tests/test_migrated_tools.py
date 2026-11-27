import asyncio

import pytest
from PIL import Image

from desk_agent.tools.files import Workspace


def test_file_tools_keep_search_edit_and_images_in_workspace(tmp_path):
    async def exercise():
        workspace = Workspace(tmp_path)
        await workspace.write("nested/report.txt", "total=4\n")
        (tmp_path / ".env").write_text("total=secret")
        assert (await workspace.glob("*.txt"))["paths"] == ["nested/report.txt"]
        result = await workspace.search("TOTAL")
        assert result["matches"] == [{"path": "nested/report.txt", "line": 1, "text": "total=4"}]
        assert (await workspace.edit("nested/report.txt", "total=4", "total=42"))["status"]
        assert (await workspace.read("nested/report.txt"))["content"] == "total=42\n"
        assert (await workspace.edit("nested/report.txt", "not present", "x"))["error"]
        Image.new("RGB", (40, 50), "red").save(tmp_path / "plot.png")
        image = await workspace.read_image("plot.png")
        assert image.data["width"] == 40
        assert image.image_url.startswith("data:image/jpeg;base64,")
        with pytest.raises(ValueError):
            await workspace.read_image("../plot.png")

    asyncio.run(exercise())
