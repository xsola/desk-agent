import asyncio
import json
import time
from pathlib import Path

import httpx

from desk_agent.context import MAX_REQUEST_CHARS, Context, ContextLimit
from desk_agent.contracts import Emit, Message
from desk_agent.desktop.controller import Desktop
from desk_agent.events import RunTrace
from desk_agent.memory import Memory
from desk_agent.models.deepseek import ModelError
from desk_agent.planning import PLAN_PARAMETERS, Plan
from desk_agent.sessions.store import SessionStore
from desk_agent.sessions.titles import create_title
from desk_agent.skills import Skills
from desk_agent.tools.registry import Registry, object_schema, string


class Runtime:
    def __init__(
        self,
        model,
        store: SessionStore,
        session_id: str,
        context: Context,
        skills: Skills,
        registry: Registry,
        traces: Path,
        emit: Emit,
        max_steps: int,
        desktop: Desktop | None = None,
    ):
        self.model = model
        self.store = store
        self.session_id = session_id
        self.context = context
        self.skills = skills
        self.registry = registry
        self.traces = traces
        self.display = emit
        self.max_steps = max_steps
        self.desktop = desktop

    async def run(self, request: str) -> str:
        if not request.strip() or len(request) > MAX_REQUEST_CHARS:
            raise ValueError(f"Enter an instruction of 1 to {MAX_REQUEST_CHARS} characters.")
        run_id = self.store.start_run(self.session_id, request)
        trace = RunTrace(self.traces, run_id)

        def emit(kind: str, detail: dict) -> None:
            if kind != "model.text":
                trace.write(kind, detail)
            self.display(kind, detail)

        emit("run.started", {"session_id": self.session_id, "run_id": run_id})
        title_task = None
        if not self.store.get(self.session_id)["titled"]:
            title_task = asyncio.create_task(
                create_title(self.model, self.store, self.session_id, request, emit)
            )

        memory = Memory(self.store, self.session_id)
        plan = Plan()
        self.registry.add(
            "update_plan",
            "Track subgoals and evidence. Give a reason when revising.",
            PLAN_PARAMETERS,
            plan.update,
        )
        self.registry.add(
            "finish_task",
            "End the task with a user-facing summary and the verified outcome.",
            object_schema(
                {"outcome": {"enum": ["completed", "incomplete"]}, "summary": string(2500)},
                "outcome",
                "summary",
            ),
            plan.finish,
        )
        self.registry.add(
            "load_skill",
            "Read a skill by its catalog name.",
            object_schema({"name": string(100)}, "name"),
            self.skills.load,
        )
        self.registry.add(
            "remember",
            "Save a reusable user preference only upon explicit request.",
            object_schema({"fact": string(800)}, "fact"),
            memory.save,
        )
        self.registry.add(
            "search_memory",
            "Find related facts from other sessions.",
            object_schema({"query": string(400)}, "query"),
            memory.search,
        )

        status = "failed"
        detail = ""
        answer = None
        try:
            async with asyncio.timeout(480):
                status, detail, answer = await self._drive(run_id, request, memory, plan, emit)
        except asyncio.CancelledError:
            status, detail = "cancelled", "Run cancelled. Verify uncertain actions before retrying."
            raise
        except TimeoutError:
            status, detail = "timeout", "The run reached its time limit."
        except ModelError as exc:
            detail = str(exc)
        except httpx.TransportError:
            detail = "Could not reach the DeepSeek API. Check the network and try again."
        except ContextLimit as exc:
            detail = str(exc)
        except Exception as exc:
            # Error bodies from transports can include request payloads. Record the type only.
            detail = f"Run error: {type(exc).__name__}"
        finally:
            self.store.close_pending_calls(self.session_id, run_id, detail)
            self.store.finish(self.session_id, run_id, status, detail, answer)
            emit("run.finished", {"status": status, "detail": detail})
            if title_task is not None:
                if status in {"cancelled", "failed", "timeout"}:
                    title_task.cancel()
                await asyncio.gather(title_task, return_exceptions=True)
        return status

    async def _drive(
        self,
        run_id: str,
        request: str,
        memory: Memory,
        plan: Plan,
        emit: Emit,
    ) -> tuple[str, str, Message | None]:
        all_tools = self.registry.schemas()
        recalled = memory.recall(request)
        if recalled:
            emit("memory.recall", {"count": len(recalled)})
        used_tools = False
        for step in range(1, self.max_steps + 1):
            finish_only = used_tools and step == self.max_steps
            schema = [self.registry.tools["finish_task"].schema] if finish_only else all_tools
            messages = await self.context.assemble(
                self.session_id,
                schema,
                plan.steps,
                recalled,
                self.desktop.caption if self.desktop else "",
                self.desktop.image if self.desktop else None,
                emit,
            )
            if finish_only:
                messages[0]["content"] += (
                    "\nStep budget ends now. Call finish_task with the actual progress."
                )
            emit("model.started", {"step": step})
            started = time.monotonic()
            reply = await self.model.turn(
                messages,
                schema,
                lambda piece: emit("model.text", {"text": piece}),
            )
            emit(
                "model.finished",
                {
                    "step": step,
                    "usage": reply.usage,
                    "seconds": round(time.monotonic() - started, 2),
                    "tool_count": len(reply.calls),
                    "reason": reply.finish_reason,
                },
            )
            if reply.finish_reason not in {"stop", "tool_calls"}:
                return "incomplete", f"The model stopped with {reply.finish_reason}.", None
            message: Message = {"role": "assistant", "content": reply.text or None}
            if not reply.calls:
                if not reply.text.strip():
                    return "incomplete", "The model returned an empty answer.", None
                if used_tools:
                    return "incomplete", "The model omitted a structured task outcome.", message
                return "completed", "", message
            used_tools = True
            message["tool_calls"] = [call.as_message_item() for call in reply.calls]
            self.store.append(self.session_id, run_id, message)
            desktop_seen = False
            for call in reply.calls:
                emit("tool.started", {"tool": call.name, "call_id": call.id})
                begun = time.monotonic()
                desktop_action = call.name.startswith("desktop_") or call.name == "open_in_notepad"
                if plan.outcome or (finish_only and call.name != "finish_task"):
                    result = {"error": "task_is_finishing", "message": "No further action allowed."}
                elif desktop_action and desktop_seen:
                    result = {
                        "error": "one_desktop_call_per_step",
                        "message": "Inspect the latest observation before another desktop call.",
                    }
                else:
                    if self.desktop and call.name == "process_run":
                        self.desktop.invalidate()
                    result = (await self.registry.call(call.name, call.arguments)).data
                desktop_seen = desktop_seen or desktop_action
                model_result = json.dumps(result, ensure_ascii=False)
                self.store.append(
                    self.session_id,
                    run_id,
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": model_result,
                    },
                )
                emit(
                    "tool.finished",
                    {
                        "tool": call.name,
                        "call_id": call.id,
                        "seconds": round(time.monotonic() - begun, 2),
                        "result": self._event_result(call.name, result),
                    },
                )
            if plan.outcome:
                emit("model.text", {"text": plan.summary})
                return plan.outcome, "", {"role": "assistant", "content": plan.summary}
            if step == self.max_steps - 1:
                emit("run.budget", {"remaining": 1})
        completed = [step["task"] for step in plan.steps if step["status"] == "done"]
        detail = "Step budget reached."
        if completed:
            detail += " Recorded progress: " + "; ".join(completed)
        return "incomplete", detail, None

    @staticmethod
    def _event_result(name: str, data: dict) -> dict:
        preview = {
            key: value
            for key, value in data.items()
            if key not in {"content", "instructions", "output", "matches"}
        }
        if name == "read_file":
            preview["characters"] = len(data.get("content", ""))
        if name == "process_run" and data.get("output"):
            preview["output_tail"] = data["output"][-500:]
        return preview
