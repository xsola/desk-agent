import asyncio

import pytest
from PIL import Image

from desk_agent.skills import Skills
from desk_agent.tools.files import Workspace
from desk_agent.tools.process import Processes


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


def test_background_handle_supports_stdin_logs_timeout_and_cleanup(tmp_path):
    async def exercise():
        workspace = Workspace(tmp_path)
        await workspace.write("echo.py", "print('received: ' + input('Ready: '), flush=True)")
        await workspace.write("slow.py", "import time\ntime.sleep(60)\n")

        async def wait_for(handle, status):
            async with asyncio.timeout(12):
                while (await processes.poll(handle))["status"] != status:
                    await asyncio.sleep(0.03)

        processes = Processes(workspace)
        try:
            echoed = await processes.run("echo.py", background=True)
            handle = echoed["handle"]
            assert echoed["status"] == "running"
            assert (await processes.list_jobs())["processes"][0]["handle"] == handle
            async with asyncio.timeout(8):
                while not any(item.get("output_available") for item in processes.notices()):
                    await asyncio.sleep(0.03)
            assert "Ready:" in (await processes.log(handle))["output"]
            assert (await processes.write_input(handle, "hello\n"))["bytes"] == 6
            await wait_for(handle, "exited")
            assert "received: hello" in (await processes.log(handle))["output"]
            assert {"handle": handle, "script": "echo.py", "status": "exited", "exit_code": 0} in (
                processes.notices()
            )
            slow = await processes.run("slow.py", background=True, timeout_seconds=1)
            await wait_for(slow["handle"], "timeout")
            active = await processes.run("slow.py", background=True)
            assert (await processes.kill(active["handle"]))["status"] == "stopped"
        finally:
            await processes.close()
        assert all(job.process.returncode is not None for job in processes.jobs.values())

    asyncio.run(exercise())


def test_device_skill_discovery_uses_local_precedence(tmp_path):
    from desk_agent.contracts import ToolResult

    class Device:
        tools = {"list_skills": None, "read_skill": None}

        async def call(self, name, args):
            if name == "list_skills":
                return ToolResult({"skills": [{"name": "local"}, {"name": "device"}]})
            return ToolResult({"instructions": "provided by device"})

    (tmp_path / "local.md").write_text("# local content")

    async def exercise():
        skills = Skills(tmp_path)
        await skills.discover(Device())
        assert skills.catalog().count("- local:") == 1
        assert "local content" in (await skills.load("local"))["instructions"]
        assert (await skills.load("device"))["instructions"] == "provided by device"

    asyncio.run(exercise())
