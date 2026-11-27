import asyncio
import os
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from desk_agent.tools.files import Workspace
from desk_agent.tools.registry import Registry, object_schema, string

TAIL_BYTES = 12000
MAX_OUTPUT_BYTES = 4_000_000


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


@dataclass
class BackgroundProcess:
    process: asyncio.subprocess.Process
    script: str
    deadline: int
    status: str = "running"
    output: bytearray = field(default_factory=bytearray)
    received: int = 0
    reported: int = 0
    task: asyncio.Task | None = None
    stop_requested: bool = False

    def state(self) -> dict:
        return {"script": self.script, "status": self.status, "exit_code": self.process.returncode}


class Processes:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        self.jobs: dict[str, BackgroundProcess] = {}
        self._notices: list[dict] = []

    async def _launch(self, path: Path, args: list[str] | None, *, stdin, stdout):
        return await asyncio.create_subprocess_exec(
            sys.executable,
            # Ignore Python environment overrides and user packages, but keep the
            # script's directory on sys.path so projects can import sibling modules.
            "-E",
            "-s",
            "-X",
            "utf8",
            str(path),
            *(args or []),
            cwd=self.workspace.root,
            env=child_environment(),
            stdin=stdin,
            stdout=stdout,
            stderr=asyncio.subprocess.STDOUT,
            **({} if os.name == "nt" else {"start_new_session": True}),
        )

    async def run(
        self,
        script: str,
        args: list[str] | None = None,
        timeout_seconds: int = 20,
        background: bool = False,
    ) -> dict:
        path = self.workspace.path(script)
        if path.suffix.lower() != ".py" or not path.is_file():
            return {"error": "invalid_script", "message": "Provide an existing workspace .py file."}
        if background:
            return await self._start_background(path, script, args, timeout_seconds)
        started = time.monotonic()
        end_reason = "exited"
        with tempfile.TemporaryFile(dir=self.workspace.root) as output:
            process = await self._launch(
                path,
                args,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=output,
            )
            finished = asyncio.create_task(process.wait())
            try:
                while not finished.done():
                    await asyncio.wait({finished}, timeout=0.2)
                    if finished.done():
                        break
                    if os.fstat(output.fileno()).st_size > MAX_OUTPUT_BYTES:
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

    async def _start_background(self, path, script, args, timeout_seconds) -> dict:
        if sum(job.status == "running" for job in self.jobs.values()) >= 8:
            return {"error": "background_limit"}
        if len(self.jobs) >= 24:
            oldest = next(key for key, job in self.jobs.items() if job.status != "running")
            del self.jobs[oldest]
        process = await self._launch(
            path, args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
        )
        handle = uuid4().hex[:12]
        job = BackgroundProcess(process, script, timeout_seconds)
        self.jobs[handle] = job
        job.task = asyncio.create_task(self._watch(handle, job))
        return {"handle": handle, **job.state()}

    async def _watch(self, handle: str, job: BackgroundProcess) -> None:
        try:
            async with asyncio.timeout(job.deadline):
                while chunk := await job.process.stdout.read(8192):
                    job.received += len(chunk)
                    job.output.extend(chunk)
                    del job.output[:-TAIL_BYTES]
                    if job.received > MAX_OUTPUT_BYTES:
                        job.status = "output_limit"
                        break
                else:
                    await job.process.wait()
                    job.status = "stopped" if job.stop_requested else "exited"
        except TimeoutError:
            job.status = "timeout"
        except asyncio.CancelledError:
            job.status = "stopped"
            raise
        except OSError:
            job.status = "failed"
        finally:
            try:
                if job.process.returncode is None:
                    # Drain the pipe while waiting for termination.
                    drain = asyncio.create_task(self._discard_output(job.process.stdout))
                    try:
                        await _stop(job.process)
                    finally:
                        drain.cancel()
                        await asyncio.gather(drain, return_exceptions=True)
            finally:
                self._notices.append({"handle": handle, **job.state()})

    @staticmethod
    async def _discard_output(stream) -> None:
        while await stream.read(8192):
            pass

    def notices(self) -> list[dict]:
        notices, self._notices = self._notices, []
        for handle, job in self.jobs.items():
            if job.status == "running" and job.reported < job.received:
                job.reported = job.received
                notices.append({"handle": handle, **job.state(), "output_available": True})
        return notices

    async def poll(self, handle: str) -> dict:
        job = self.jobs.get(handle)
        return {"handle": handle, **job.state()} if job else {"error": "unknown_process"}

    async def log(self, handle: str) -> dict:
        job = self.jobs.get(handle)
        return (
            {
                "handle": handle,
                **job.state(),
                "output": job.output.decode("utf8", errors="replace"),
                "truncated": job.received > len(job.output),
            }
            if job
            else {"error": "unknown_process"}
        )

    async def list_jobs(self) -> dict:
        return {"processes": [{"handle": key, **job.state()} for key, job in self.jobs.items()]}

    async def write_input(self, handle: str, text: str) -> dict:
        job = self.jobs.get(handle)
        if not job or job.status != "running" or job.process.returncode is not None:
            return {"error": "process_not_running"}
        data = text.encode("utf8")
        job.process.stdin.write(data)
        await asyncio.wait_for(job.process.stdin.drain(), timeout=2)
        return {"handle": handle, "bytes": len(data)}

    async def kill(self, handle: str) -> dict:
        job = self.jobs.get(handle)
        if not job:
            return {"error": "unknown_process"}
        if job.status == "running":
            job.stop_requested = True
            await _stop(job.process)
        if job.task:
            await asyncio.shield(job.task)
        return {"handle": handle, **job.state()}

    async def close(self) -> None:
        await asyncio.gather(*(self.kill(key) for key in self.jobs))

    def register(self, registry: Registry) -> None:
        registry.add(
            "process_once",
            "Run a short Python snippet once. The runtime removes its temporary script.",
            object_schema({"code": string(8000)}, "code"),
            self.run_once,
        )
        registry.add(
            "process_run",
            "Run a workspace Python script. Set background to get a process handle.",
            object_schema(
                {
                    "script": string(300),
                    "args": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 500},
                        "maxItems": 20,
                    },
                    "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 120},
                    "background": {"type": "boolean"},
                },
                "script",
            ),
            self.run,
        )
        handle = {"handle": string(32)}
        for name, description, handler in [
            ("process_poll", "Check a background process status.", self.poll),
            ("process_log", "Read the tail of a background process log.", self.log),
            ("process_kill", "Stop a background process.", self.kill),
        ]:
            registry.add(name, description, object_schema(handle, "handle"), handler)
        registry.add(
            "process_list", "List background processes.", object_schema({}), self.list_jobs
        )
        registry.add(
            "process_write",
            "Send text to background process stdin. Include newline if needed.",
            object_schema({**handle, "text": string(4000)}, "handle", "text"),
            self.write_input,
        )

    async def run_once(self, code: str) -> dict:
        with tempfile.NamedTemporaryFile(
            dir=self.workspace.root, suffix=".py", delete=False
        ) as script:
            path = Path(script.name)
        try:
            path.write_text(code, encoding="utf-8")
            return await self.run(path.name)
        finally:
            path.unlink(missing_ok=True)
