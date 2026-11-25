from pathlib import Path


class Skills:
    def __init__(self, directory: Path):
        self.directory = directory
        self.files = {path.stem: path for path in sorted(directory.glob("*.md")) if path.is_file()}

    def catalog(self) -> str:
        entries = []
        for name, path in self.files.items():
            with path.open(encoding="utf-8") as source:
                first_line = source.readline(240).strip().lstrip("#").strip()
            entries.append(f"- {name}: {first_line}")
        return "\n".join(entries)

    async def load(self, name: str) -> dict:
        path = self.files.get(name)
        if path is None:
            return {"error": "Unknown skill", "available": list(self.files)}
        with path.open(encoding="utf-8") as source:
            body = source.read(12000)
        return {"name": name, "instructions": body}
