import json
import time
from pathlib import Path
from uuid import UUID


class RunTrace:
    def __init__(self, directory: Path, run_id: str):
        self.path = directory / f"{run_id}.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, kind: str, detail: dict) -> None:
        with self.path.open("a", encoding="utf-8") as out:
            record = {"time": time.time(), "event": kind, **detail}
            out.write(json.dumps(record, ensure_ascii=False) + "\n")

    @staticmethod
    def replay(directory: Path, run_id: str):
        run_id = UUID(run_id).hex
        with (directory / f"{run_id}.jsonl").open(encoding="utf-8") as source:
            for line in source:
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue
