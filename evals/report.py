"""Summarize local runtime traces without printing their tool data."""

import argparse
import json
from collections import Counter
from pathlib import Path


def read_run(path: Path) -> dict:
    status = "interrupted"
    start = end = None
    steps = calls = prompt_tokens = completion_tokens = compactions = 0
    desktop_calls = 0
    with path.open(encoding="utf-8") as trace:
        for line in trace:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            event = record["event"]
            end = record["time"]
            if event == "run.started":
                start = end
            elif event == "run.finished":
                status = record["status"]
            elif event == "model.finished":
                steps += 1
                usage = record["usage"]
                prompt_tokens += usage.get("prompt_tokens") or 0
                completion_tokens += usage.get("completion_tokens") or 0
            elif event == "tool.started":
                calls += 1
                tool = record["tool"]
                desktop_calls += int(tool.startswith("desktop_") or tool == "open_in_notepad")
            elif event == "context.compaction":
                compactions += 1
    return {
        "run": path.stem,
        "status": status,
        "seconds": round(end - start, 2) if start is not None and end is not None else None,
        "model_steps": steps,
        "tool_calls": calls,
        "desktop_calls": desktop_calls,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "compactions": compactions,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, nargs="?", default=Path(".agent-data/traces"))
    args = parser.parse_args()
    files = sorted(args.path.glob("*.jsonl")) if args.path.is_dir() else [args.path]
    runs = [read_run(path) for path in files if path.is_file()]
    statuses = Counter(run["status"] for run in runs)
    print(json.dumps({"statuses": dict(statuses), "runs": runs}, indent=2))


if __name__ == "__main__":
    main()
