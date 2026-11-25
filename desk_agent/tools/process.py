import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

from desk_agent.tools.files import Workspace
from desk_agent.tools.registry import Registry, object_schema, string

TAIL_BYTES = 12000


def child_environment() -> dict[str, str]:
    names = {
        "SYSTEMROOT",
        "WINDIR",
        "PATH",
        "PATHEXT",
        "TEMP",
        "TMP",
        "TMPDIR",
        "COMSPEC",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "LANG",
        "LC_ALL",
    }
    return {key: value for key, value in os.environ.items() if key.upper() in names}


async def _stop(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    if os.name == "nt":
        command = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/taskkill.exe"
        try:
            killer = await asyncio.create_subprocess_exec(
                str(command),
                "/PID",
                str(process.pid),
                "/T",
                "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(killer.wait(), 4)
        except (OSError, TimeoutError):
            pass
    else:
        import signal

        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    await process.wait()


class Processes:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace

    async def run(
        self,
        script: str,
        args: list[str] | None = None,
        timeout_seconds: int = 20,
    ) -> dict:
        path = self.workspace.path(script)
        if path.suffix.lower() != ".py" or not path.is_file():
            return {"error": "invalid_script", "message": "Provide an existing workspace .py file."}
        started = time.monotonic()
        end_reason = "exited"
        with tempfile.TemporaryFile(dir=self.workspace.root) as output:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                "-X",
                "utf8",
                str(path),
                *(args or []),
                cwd=self.workspace.root,
                env=child_environment(),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=output,
                stderr=output,
                **({} if os.name == "nt" else {"start_new_session": True}),
            )
            finished = asyncio.create_task(process.wait())
            try:
                while not finished.done():
                    await asyncio.wait({finished}, timeout=0.2)
                    if finished.done():
                        break
                    if os.fstat(output.fileno()).st_size > 4_000_000:
                        end_reason = "output_limit"
                        await _stop(process)
                        break
                    if time.monotonic() - started >= timeout_seconds:
                        end_reason = "timeout"
                        await _stop(process)
                        break
            except asyncio.CancelledError:
                await _stop(process)
                raise
            finally:
                await finished
            size = output.seek(0, os.SEEK_END)
            output.seek(max(0, size - TAIL_BYTES))
            tail = output.read(TAIL_BYTES).decode("utf-8", errors="replace")
        return {
            "status": end_reason,
            "exit_code": process.returncode,
            "output": tail,
            "truncated": size > TAIL_BYTES,
            "seconds": round(time.monotonic() - started, 2),
        }

    def register(self, registry: Registry) -> None:
        registry.add(
            "process_run",
            "Run a workspace Python script and wait for its exit or deadline.",
            object_schema(
                {
                    "script": string(300),
                    "args": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 500},
                        "maxItems": 20,
                    },
                    "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 120},
                },
                "script",
            ),
            self.run,
        )
