import asyncio
import json
import os

import pytest
from PIL import Image

from desk_agent.skills import Skills
from desk_agent.tools.browser import connect_browser
from desk_agent.tools.files import Workspace
from desk_agent.tools.process import Processes
from desk_agent.tools.registry import Registry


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


def test_chromium_browser_tools_over_cdp(tmp_path):
    binary = os.environ.get("DESK_AGENT_TEST_CHROMIUM")
    if not binary:
        pytest.skip("Set DESK_AGENT_TEST_CHROMIUM to an installed Chromium executable.")
    playwright_api = pytest.importorskip("playwright.async_api")
    html = (
        b"<title>Desk test</title><input aria-label='Name'>"
        b"<button onclick=\"this.after(document.querySelector('input').value)\">Save</button>"
        b"<select aria-label='Color'><option>Blue</option><option>Red</option></select>"
    )

    async def serve(reader, writer):
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n")
            writer.write(html)
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    async def exercise():
        async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            async with playwright_api.async_playwright() as playwright:
                profile = tmp_path / "profile"
                context = await playwright.chromium.launch_persistent_context(
                    profile,
                    executable_path=binary,
                    headless=True,
                    args=["--remote-debugging-port=0", "--remote-debugging-address=127.0.0.1"],
                )
                try:
                    active_port = profile / "DevToolsActivePort"
                    async with asyncio.timeout(8):
                        while not active_port.is_file():
                            await asyncio.sleep(0.05)
                    cdp_port = active_port.read_text().splitlines()[0]
                    async with connect_browser(f"http://127.0.0.1:{cdp_port}") as browser:
                        registry = Registry()
                        browser.register(registry)

                        async def tool(name, **args):
                            return await registry.call("browser_" + name, json.dumps(args))

                        initial = (await tool("navigate", url=f"http://127.0.0.1:{port}/")).data
                        assert initial["title"] == "Desk test"
                        refs = {entry["text"]: entry["ref"] for entry in initial["elements"]}
                        typed = (await tool("type", ref=refs["Name"], text="test value")).data
                        assert typed["status"] == "executed"
                        assert (await tool("click", ref=refs["Save"])).data["error"] == (
                            "stale_browser_ref"
                        )
                        refs = {entry["text"]: entry["ref"] for entry in typed["elements"]}
                        clicked = (await tool("click", ref=refs["Save"])).data
                        assert "test value" in clicked["text"]
                        assert "test value" in (await tool("read")).data["text"]
                        refs = {entry["text"]: entry["ref"] for entry in clicked["elements"]}
                        assert (await tool("select", ref=refs["Color"], label="Red")).data["status"]
                        assert (await tool("screenshot")).image_url.startswith("data:image/jpeg")
                        assert len((await tool("tabs", action="new")).data["tabs"]) == 2
                finally:
                    await context.close()

    asyncio.run(exercise())
