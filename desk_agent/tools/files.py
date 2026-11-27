import base64
import fnmatch
import io
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image

from desk_agent.contracts import ToolResult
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
        return self._replace(path, content.encode("utf-8"))

    def _replace(self, path: str, payload: bytes) -> dict:
        target = self.path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(dir=target.parent, delete=False) as out:
                temporary = Path(out.name)
                count = out.write(payload)
            os.replace(temporary, target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return {"path": path, "bytes": count, "status": "written"}

    async def edit(self, path: str, old: str, new: str) -> dict:
        with self.path(path).open("rb") as source:
            data = source.read(2_000_001)
        if len(data) > 2_000_000 or b"\x00" in data:
            return {"error": "unsupported_text_file"}
        text = data.decode("utf8")
        start = text.find(old)
        if start < 0 or text.find(old, start + 1) >= 0:
            return {"error": "expected_unique_match"}
        return self._replace(path, (text[:start] + new + text[start + len(old) :]).encode("utf8"))

    def _walk_files(self, path: str):
        directory = self.path(path)
        if directory.is_file():
            yield directory.relative_to(self.root).as_posix(), directory
            return
        if not directory.is_dir():
            raise ValueError("Provide a workspace directory.")
        count = 0
        for parent, directories, files in os.walk(directory):
            directories[:] = sorted(
                name
                for name in directories
                if not name.startswith(".")
                and not Path(parent, name).is_symlink()
                and not getattr(Path(parent, name), "is_junction", lambda: False)()
            )
            for name in [*directories, *sorted(files)]:
                count += 1
                if count > 2000:
                    return
                candidate = Path(parent, name)
                relative = candidate.relative_to(self.root).as_posix()
                try:
                    target = self.path(relative)
                except ValueError:
                    if name in directories:
                        directories.remove(name)
                    continue
                if name in files and target.is_file():
                    yield relative, target

    async def glob(self, pattern: str, path: str = ".") -> dict:
        matches = []
        for relative, _ in self._walk_files(path):
            if fnmatch.fnmatchcase(relative, pattern):
                matches.append(relative)
                if len(matches) >= 100:
                    break
        return {"paths": matches, "match_limit": 100, "scan_limit": 2000}

    async def search(self, query: str, path: str = ".", pattern: str = "*") -> dict:
        hits = []
        for relative, target in self._walk_files(path):
            if not fnmatch.fnmatchcase(relative, pattern):
                continue
            try:
                with target.open("rb") as source:
                    data = source.read(MAX_READ_BYTES)
                if b"\x00" in data:
                    continue
                lines = data.decode("utf8", errors="replace").splitlines()
            except OSError:
                continue
            for line_number, line in enumerate(lines, 1):
                position = line.casefold().find(query.casefold())
                if position >= 0:
                    hits.append(
                        {
                            "path": relative,
                            "line": line_number,
                            "text": line[max(0, position - 60) : position + 240],
                        }
                    )
                    if len(hits) >= 30:
                        return {"matches": hits, "match_limit": 30, "scan_limit": 2000}
        return {"matches": hits, "match_limit": 30, "scan_limit": 2000}

    async def read_image(self, path: str) -> ToolResult:
        target = self.path(path)
        if not target.is_file() or target.stat().st_size > 16_000_000:
            return ToolResult({"error": "unsupported_image"})
        with Image.open(target, formats=["PNG", "JPEG", "WEBP", "BMP"]) as image:
            width, height = image.size
            if width * height > 24_000_000:
                return ToolResult({"error": "image_too_large"})
            image.thumbnail((1600, 1200))
            encoded = io.BytesIO()
            image.convert("RGB").save(encoded, format="JPEG", quality=85)
        url = "data:image/jpeg;base64," + base64.b64encode(encoded.getvalue()).decode("ascii")
        return ToolResult({"path": path, "width": width, "height": height}, url)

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
        registry.add(
            "edit_file",
            "Replace a unique literal match in a UTF-8 file.",
            object_schema(
                {**path, "old": string(8000), "new": {"type": "string", "maxLength": 8000}},
                "path",
                "old",
                "new",
            ),
            self.edit,
        )
        registry.add(
            "glob_files",
            "Match workspace-relative file paths with wildcards.",
            object_schema({**path, "pattern": string(300)}, "pattern"),
            self.glob,
        )
        registry.add(
            "search_files",
            "Find literal text in workspace files.",
            object_schema({**path, "query": string(500), "pattern": string(300)}, "query"),
            self.search,
        )
        registry.add(
            "read_image",
            "Read a workspace image as a visual attachment.",
            object_schema(path, "path"),
            self.read_image,
        )
