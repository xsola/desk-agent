import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from desk_agent.tools.registry import Registry, object_schema, string

MAX_READ_BYTES = 32000


def _private(part: str) -> bool:
    name = part.lower().rstrip(" .")
    return name in {".git", ".agent-data", ".venv"} or name.startswith(".env")


class Workspace:
    def __init__(self, root: Path, private_root: Path | None = None):
        self.root = root.resolve()
        self.private_root = private_root.resolve() if private_root else None
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, name: str) -> Path:
        path = Path(name)
        if path.anchor or any(part == ".." or _private(part) or ":" in part for part in path.parts):
            raise ValueError("Use a workspace-relative path outside private files.")
        resolved = (self.root / path).resolve()
        if not resolved.is_relative_to(self.root) or (
            self.private_root is not None and resolved.is_relative_to(self.private_root)
        ):
            raise ValueError("Path points outside the available workspace.")
        if any(_private(part) for part in resolved.relative_to(self.root).parts):
            raise ValueError("Path points to a private file.")
        return resolved

    async def ls(self, path: str = ".") -> dict:
        directory = self.path(path)
        names = []
        for child in sorted(directory.iterdir()):
            try:
                self.path(str(child.relative_to(self.root)))
            except ValueError:
                continue
            if not child.name.startswith("."):
                names.append({"name": child.name, "directory": child.is_dir()})
            if len(names) >= 100:
                break
        return {"entries": names, "limit": 100}

    async def read(self, path: str) -> dict:
        with self.path(path).open("rb") as file:
            data = file.read(MAX_READ_BYTES + 1)
        if b"\x00" in data:
            return {"error": "binary_file", "message": "Only UTF-8 text is supported."}
        return {
            "path": path,
            "content": data[:MAX_READ_BYTES].decode("utf-8-sig", errors="replace"),
            "truncated": len(data) > MAX_READ_BYTES,
        }

    async def write(self, path: str, content: str) -> dict:
        target = self.path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(dir=target.parent, delete=False) as out:
                temporary = Path(out.name)
                count = out.write(content.encode("utf-8"))
            os.replace(temporary, target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return {"path": path, "bytes": count, "status": "written"}

    def register(self, registry: Registry) -> None:
        path = {"path": string(300)}
        registry.add(
            "list_files", "List files under a workspace directory.", object_schema(path), self.ls
        )
        registry.add(
            "read_file", "Read a UTF-8 workspace file.", object_schema(path, "path"), self.read
        )
        registry.add(
            "write_file",
            "Replace a UTF-8 workspace file or create it.",
            object_schema(
                {**path, "content": {"type": "string", "maxLength": 40000}}, "path", "content"
            ),
            self.write,
        )
