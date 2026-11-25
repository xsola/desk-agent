import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values


@dataclass(frozen=True)
class Settings:
    root: Path
    data: Path
    workspace: Path
    key: str = field(repr=False)
    model: str = "deepseek-flash"
    context_tokens: int = 12000
    max_steps: int = 24
    desktop_script: Path | None = None
    desktop_python: Path | None = None

    @classmethod
    def load(cls, root: Path, *, workspace: Path | None, desktop: bool) -> "Settings":
        values = {**dotenv_values(root / ".env"), **os.environ}

        def integer(name: str, default: int, minimum: int, maximum: int) -> int:
            try:
                value = int(values.get(name) or default)
                if minimum <= value <= maximum:
                    return value
            except ValueError:
                pass
            raise ValueError(f"{name} must be an integer from {minimum} to {maximum}.")

        def desktop_path(name: str, default: str) -> Path:
            return (root / (values.get(name) or default)).resolve()

        script = (
            desktop_path("DESKTOP_MCP_SCRIPT", "../desktop-mcp/run_mcp.py") if desktop else None
        )
        default_python = (
            "../desktop-mcp/.venv/Scripts/python.exe"
            if os.name == "nt"
            else "../desktop-mcp/.venv/bin/python"
        )
        python = desktop_path("DESKTOP_MCP_PYTHON", default_python) if desktop else None
        return cls(
            root=root,
            data=root / ".agent-data",
            workspace=(workspace or root / "workspace").resolve(),
            key=values.get("DEEPSEEK_API_KEY") or "",
            model=values.get("DEEPSEEK_MODEL") or "deepseek-flash",
            context_tokens=integer("AGENT_CONTEXT_TOKENS", 12000, 4000, 100000),
            max_steps=integer("AGENT_MAX_STEPS", 24, 2, 100),
            desktop_script=script,
            desktop_python=python,
        )
