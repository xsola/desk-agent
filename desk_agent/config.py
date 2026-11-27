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
    context_tokens: int = 150000
    max_steps: int = 300
    model_attempts: int = 3
    model_timeout: int = 600
    stream_idle_timeout: int = 30
    run_timeout: int = 7200
    desktop_script: Path | None = None
    desktop_python: Path | None = None
    summary_model: str | None = None
    summary_tokens: int = 900
    browser_endpoint: str | None = None
    output_tokens: int = 32000

    @classmethod
    def load(
        cls, root: Path, *, workspace: Path | None, desktop: bool, browser: bool = False
    ) -> "Settings":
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
        endpoint = values.get("BROWSER_CDP_URL") if browser else None
        if browser and not endpoint:
            raise ValueError("Set BROWSER_CDP_URL to use --browser.")
        return cls(
            root=root,
            data=root / ".agent-data",
            workspace=(workspace or root / "workspace").resolve(),
            key=values.get("DEEPSEEK_API_KEY") or "",
            model=values.get("DEEPSEEK_MODEL") or "deepseek-flash",
            context_tokens=integer("AGENT_CONTEXT_TOKENS", 150000, 4000, 150000),
            output_tokens=integer("AGENT_OUTPUT_TOKENS", 32000, 256, 65536),
            max_steps=integer("AGENT_MAX_STEPS", 300, 2, 300),
            model_attempts=integer("AGENT_MODEL_ATTEMPTS", 3, 1, 10),
            model_timeout=integer("AGENT_MODEL_TIMEOUT", 600, 1, 3600),
            stream_idle_timeout=integer("AGENT_STREAM_IDLE_TIMEOUT", 30, 1, 600),
            run_timeout=integer("AGENT_RUN_TIMEOUT", 7200, 1, 86400),
            desktop_script=script,
            desktop_python=python,
            summary_model=values.get("AGENT_SUMMARY_MODEL") or None,
            summary_tokens=integer("AGENT_SUMMARY_TOKENS", 900, 128, 2000),
            browser_endpoint=endpoint,
        )
