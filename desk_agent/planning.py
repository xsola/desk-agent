from dataclasses import dataclass, field


@dataclass
class Plan:
    steps: list[dict] = field(default_factory=list)
    revision: int = 0
    outcome: str = ""
    summary: str = ""

    async def update(self, steps: list[dict], reason: str = "") -> dict:
        old = [step["task"] for step in self.steps]
        new = [step["task"] for step in steps]
        changed = bool(old and new != old)
        if changed and not reason.strip():
            return {"error": "Explain why the original plan needs to change."}
        for step in steps:
            if step["status"] == "done" and not step.get("evidence", "").strip():
                return {"error": "A completed step must include concrete evidence."}
        if changed:
            self.revision += 1
        self.steps = steps
        return {"steps": steps, "revision": self.revision, "reason": reason}

    async def finish(self, outcome: str, summary: str) -> dict:
        if not summary.strip():
            return {"error": "Provide a summary of the outcome."}
        if outcome == "completed" and any(step["status"] != "done" for step in self.steps):
            return {"error": "Complete the open plan steps or report an incomplete outcome."}
        self.outcome = outcome
        self.summary = summary
        return {"status": outcome}


PLAN_PARAMETERS = {
    "type": "object",
    "properties": {
        "steps": {
            "type": "array",
            "minItems": 1,
            "maxItems": 8,
            "items": {
                "type": "object",
                "properties": {
                    "task": {"type": "string", "minLength": 1, "maxLength": 180},
                    "status": {"enum": ["pending", "in_progress", "done", "blocked"]},
                    "evidence": {"type": "string", "maxLength": 300},
                },
                "required": ["task", "status"],
                "additionalProperties": False,
            },
        },
        "reason": {"type": "string", "maxLength": 300},
    },
    "required": ["steps"],
    "additionalProperties": False,
}
