from pathlib import Path

from desk_agent.tools.mcp import MCP


class Skills:
    def __init__(self, directory: Path):
        self.directory = directory
        self.files = {path.stem: path for path in sorted(directory.glob("*.md")) if path.is_file()}
        self.device: MCP | None = None
        self.device_skills: dict[str, str] = {}

    async def discover(self, mcp: MCP) -> None:
        if not {"list_skills", "read_skill"} <= mcp.tools.keys():
            return
        reply = (await mcp.call("list_skills", {})).data
        entries = reply.get("skills")
        if not isinstance(entries, list) or reply.get("error"):
            return
        self.device = mcp
        for entry in entries[:50]:
            if not isinstance(entry, dict):
                continue
            name, description = entry.get("name"), entry.get("description")
            if isinstance(name, str) and 0 < len(name) <= 100 and "\n" not in name:
                self.device_skills[name] = description[:240] if isinstance(description, str) else ""

    def catalog(self) -> str:
        entries = []
        for name, path in self.files.items():
            with path.open(encoding="utf-8") as source:
                first_line = source.readline(240).strip().lstrip("#").strip()
            entries.append(f"- {name}: {first_line}")
        for name, description in self.device_skills.items():
            if name not in self.files:
                entries.append(f"- {name}: {description}")
        return "\n".join(entries)

    async def load(self, name: str) -> dict:
        path = self.files.get(name)
        if path is None:
            if self.device and name in self.device_skills:
                result = (await self.device.call("read_skill", {"name": name})).data
                instructions = result.get("instructions")
                if isinstance(instructions, str) and not result.get("error"):
                    return {"name": name, "instructions": instructions[:12000]}
                return {"error": "device_skill_unavailable"}
            return {
                "error": "Unknown skill",
                "available": sorted(self.files.keys() | self.device_skills.keys()),
            }
        with path.open(encoding="utf-8") as source:
            body = source.read(12000)
        return {"name": name, "instructions": body}
