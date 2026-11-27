import asyncio
import hashlib
import json
import re
import time
from collections import deque
from dataclasses import replace
from math import ceil
from pathlib import Path

import httpx

from desk_agent.context import MAX_REQUEST_CHARS, Context, ContextLimit, ObservationWindow
from desk_agent.contracts import Emit, Message, Observation
from desk_agent.desktop.controller import Desktop
from desk_agent.events import RunTrace
from desk_agent.memory import Memory
from desk_agent.models.deepseek import ModelError
from desk_agent.planning import PLAN_PARAMETERS, Plan
from desk_agent.sessions.store import SessionStore
from desk_agent.sessions.titles import create_title
from desk_agent.skills import Skills
from desk_agent.tools.process import Processes
from desk_agent.tools.registry import Registry, object_schema, string

PLAN_REVIEW_INTERVAL = 12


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
        processes: Processes | None = None,
        run_timeout: int = 7200,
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
        self.run_timeout = run_timeout
        self.desktop = desktop
        self.processes = processes
        self.control_cursor = 0
        self.paused = False

    async def run(self, request: str) -> str:
        if not request.strip() or len(request) > MAX_REQUEST_CHARS:
            raise ValueError(f"Enter an instruction of 1 to {MAX_REQUEST_CHARS} characters.")
        run_id = self.store.start_run(self.session_id, request, track_dispatch=True)
        self.control_cursor = 0
        self.paused = False
        trace = RunTrace(self.traces, run_id)

        def emit(kind: str, detail: dict) -> None:
            if kind not in {"model.text", "model.delta"}:
                trace.write(kind, {k: v for k, v in detail.items() if k != "arguments"})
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
            "Keep task names verbatim on status updates. Supply reason when renaming, adding "
            "or dropping tasks. Mark verified steps done with evidence.",
            PLAN_PARAMETERS,
            plan.update,
        )
        self.registry.add(
            "finish_task",
            "End the task. The summary is shown verbatim: follow the user's requested answer "
            "format exactly. Include supporting details only when that format permits them.",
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
        self.registry.add(
            "search_history",
            "Find prior task summaries and related requests from other sessions.",
            object_schema({"query": string(400)}, "query"),
            memory.search_history,
        )

        status = "failed"
        detail = ""
        answer = None
        try:
            async with asyncio.timeout(self.run_timeout):
                status, detail, answer = await self._drive(run_id, request, memory, plan, emit)
        except asyncio.CancelledError:
            status, detail = "cancelled", "Run cancelled. Verify uncertain actions before retrying."
            raise
        except TimeoutError:
            status = "timeout"
            _, detail, answer = self._progress(
                run_id, plan, "The run reached its time limit.", emit
            )
        except ModelError as exc:
            detail = str(exc)
            if any(msg["role"] == "tool" for msg in self.store.run_messages(run_id)):
                _, _, answer = self._progress(run_id, plan, detail, emit)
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
            if answer and answer.get("content"):
                emit("model.text", {"text": answer["content"]})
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
        recalled = memory.recall(request)
        if recalled:
            emit("memory.recall", {"count": len(recalled)})
        used_tools = False
        correction = ""
        retries: set[str] = set()
        warnings: set[int] = set()
        last_review = 0
        attachments = ObservationWindow(keep=8, interval=2)
        file_images = ObservationWindow(keep=8, interval=2)
        fingerprints: dict[str, tuple[str, int]] = {}
        loop_notices: list[str] = []
        seen_ids = {
            call["id"]
            for _, message in self.store.history(self.session_id)
            for call in message.get("tool_calls", [])
        }
        for step in range(1, self.max_steps + 1):
            steered = await self._checkpoint(run_id, emit)
            if steered:
                self._append_steering(run_id, steered, emit)
                recalled = memory.recall(steered[-1])
                correction = ""
                retries.clear()
            finish_only = used_tools and step == self.max_steps
            review_due = bool(plan.steps) and step - last_review > PLAN_REVIEW_INTERVAL
            allowed = self.registry.tools.keys()
            if finish_only:
                allowed = ("finish_task",)
            elif review_due:
                allowed = ("update_plan", "finish_task")
            schema = [self.registry.tools[name].schema for name in allowed]
            notices = list(loop_notices)
            loop_notices.clear()
            if review_due and not finish_only:
                last_review = step
                notices.append(
                    "Reconcile the plan now using results already in history. Mark verified "
                    "deliverables done; identify a concrete missing requirement for each open "
                    "step. Keep existing task names or give a revision reason. If the request "
                    "is satisfied, call update_plan and finish_task together."
                )
            if correction:
                notices.append(correction)
                correction = ""
            if self.processes:
                for process in self.processes.notices():
                    emit("process.updated", process)
                    label = f"Background process {process['handle']}"
                    if process.get("output_available"):
                        notices.append(f"{label} has new output. Use process_log to inspect it.")
                    else:
                        notices.append(
                            f"{label} is {process['status']} (exit code {process['exit_code']}). "
                            "Use process_log for its output."
                        )
            due = {
                level
                for level in (80, 90)
                if level not in warnings
                and step == max(1, min(self.max_steps - 1, ceil(self.max_steps * level / 100)))
            }
            if used_tools and due:
                warnings.update(due)
                emit("run.budget", {"remaining": self.max_steps - step, "stage": max(due)})
                notices.append(
                    f"{self.max_steps - step + 1} model rounds remain. Verify and summarize."
                )
            if finish_only:
                emit("run.budget", {"remaining": 0, "stage": "finish_only"})
                notices.append("Step budget ends now. Call finish_task with the actual progress.")
            visuals = [*attachments.items, *file_images.items]
            if self.desktop:
                visuals = self.desktop.recent_observations() + visuals
            messages = await self.context.assemble(
                self.session_id,
                schema,
                plan.steps,
                recalled,
                self.desktop.caption if self.desktop else "",
                self.desktop.image if self.desktop else None,
                emit,
                observations=visuals,
                notices=notices,
            )
            emit("model.started", {"step": step, "estimated_tokens": self.context.last_estimate})
            started = time.monotonic()
            reply = await self.model.turn(
                messages,
                schema,
                lambda piece: emit("model.delta", {"text": piece}),
            )
            self.context.compaction.observe_usage(self.context.last_estimate, reply.usage)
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
            steered = await self._checkpoint(run_id, emit)
            if steered:
                self._append_steering(run_id, steered, emit)
                recalled = memory.recall(steered[-1])
                retries.clear()
                continue
            if reply.finish_reason not in {"stop", "tool_calls"} or not (
                reply.calls or reply.text.strip()
            ):
                reason = reply.finish_reason if reply.finish_reason != "stop" else "empty response"
                if reason in {"length", "empty response"} and reason not in retries:
                    retries.add(reason)
                    correction = (
                        "Previous response ended with length. The partial response was discarded. "
                        "Split the work. Send one small complete tool call now, then continue "
                        "with separate modules or edit_file in later steps."
                        if reason == "length"
                        else "Previous response was an empty response. Retry with a short reply."
                    )
                    if reason == "length":
                        emit("model.truncated", {})
                    continue
                if reason == "length":
                    return self._progress(run_id, plan, "模型连续达到单次输出上限。", emit)
                return self._progress(run_id, plan, f"The model stopped with {reason}.", emit)
            retries.discard("length")
            file_images.clear()
            message: Message = {"role": "assistant", "content": reply.text or None}
            if not reply.calls:
                if used_tools:
                    if "finish" not in retries:
                        retries.add("finish")
                        self.store.append(self.session_id, run_id, message)
                        correction = "The last reply omitted the required finish_task call."
                        continue
                    return self._progress(
                        run_id, plan, "The model omitted a structured task outcome.", emit
                    )
                late_messages = await self._accept_finish(run_id, emit)
                if late_messages:
                    recalled = memory.recall(late_messages[-1])
                    retries.clear()
                    continue
                return "completed", "", message
            used_tools = True
            calls = []
            for call in reply.calls:
                if call.id in seen_ids:
                    call = replace(call, id=f"call_{run_id[:10]}_{step}_{len(calls)}")
                seen_ids.add(call.id)
                calls.append(call)
            message["tool_calls"] = [call.as_message_item() for call in calls]
            self.store.append(self.session_id, run_id, message)
            desktop_seen = False
            steered = []
            for call in calls:
                steered.extend(await self._checkpoint(run_id, emit))
                begun = time.monotonic()
                desktop_action = call.name.startswith("desktop_") or call.name == "open_in_notepad"
                if steered:
                    result = {"status": "not_executed", "reason": "new_user_instruction"}
                elif plan.outcome or (finish_only and call.name != "finish_task"):
                    result = {"error": "task_is_finishing", "message": "No further action allowed."}
                elif review_due and call.name not in allowed:
                    result = {"error": "plan_review_due", "message": "Update the plan or finish."}
                elif desktop_action and desktop_seen:
                    result = {
                        "error": "one_desktop_call_per_step",
                        "message": "Inspect the latest observation before another desktop call.",
                    }
                else:
                    if self.desktop and call.name in {"process_run", "process_once"}:
                        self.desktop.invalidate()
                    self.store.mark_dispatched(run_id, call.id)
                    emit(
                        "tool.started",
                        {"tool": call.name, "call_id": call.id, "arguments": call.arguments},
                    )
                    tool_result = await self.registry.call(call.name, call.arguments)
                    result = tool_result.data
                    if call.name == "update_plan":
                        if "error" not in result:
                            last_review = step
                        else:
                            loop_notices.append(
                                "Plan update rejected. Correct the arguments now using the "
                                "existing evidence; do not rerun checks to fix a plan update."
                            )
                    if tool_result.image_url and not desktop_action:
                        label = str(result.get("path") or result.get("url") or call.name)[:350]
                        window = file_images if call.name == "read_image" else attachments
                        window.append(
                            Observation(
                                f"Visual attachment (tool data): {label}", tool_result.image_url
                            ),
                            replace_label=call.name == "read_image",
                        )
                    if self._repeated(fingerprints, call.name, call.arguments, result):
                        emit("tool.repetition", {"tool": call.name})
                        loop_notices.append(
                            f"{call.name} repeated with the same result. Reassess before retrying."
                        )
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
            if steered:
                self._append_steering(run_id, steered, emit)
                recalled = memory.recall(steered[-1])
                plan.outcome = plan.summary = ""
                retries.clear()
                continue
            if plan.outcome:
                late_messages = await self._accept_finish(run_id, emit)
                if late_messages:
                    recalled = memory.recall(late_messages[-1])
                    plan.outcome = plan.summary = ""
                    retries.clear()
                    continue
                return plan.outcome, "", {"role": "assistant", "content": plan.summary}
        await self._seal_incomplete(run_id, emit)
        return self._progress(run_id, plan, "Step budget reached.", emit)

    async def _checkpoint(self, run_id: str, emit: Emit) -> list[str]:
        messages = []
        while True:
            for control in self.store.controls(run_id, self.control_cursor):
                self.control_cursor = control["id"]
                kind = control["kind"]
                if kind == "message":
                    messages.append(control["content"])
                elif self.paused != (kind == "pause"):
                    self.paused = kind == "pause"
                    if self.desktop:
                        self.desktop.reset_observation()
                    emit("run.control", {"state": "paused" if self.paused else "resumed"})
            if not self.paused:
                return messages
            await asyncio.sleep(0.15)

    def _append_steering(self, run_id: str, messages: list[str], emit: Emit) -> None:
        for message in messages:
            self.store.append(self.session_id, run_id, {"role": "user", "content": message})
        emit("run.steered", {"count": len(messages)})

    async def _accept_finish(self, run_id: str, emit: Emit) -> list[str]:
        while True:
            steered = await self._checkpoint(run_id, emit)
            if steered:
                self._append_steering(run_id, steered, emit)
                return steered
            if self.store.seal_run(run_id, self.control_cursor):
                return []

    async def _seal_incomplete(self, run_id: str, emit: Emit) -> None:
        while True:
            steered = await self._checkpoint(run_id, emit)
            if steered:
                self._append_steering(run_id, steered, emit)
            if self.store.seal_run(run_id, self.control_cursor):
                return

    @staticmethod
    def _repeated(
        fingerprints: dict[str, tuple[str, int]], name: str, arguments: str, result: dict
    ) -> bool:
        if not (
            name.startswith(("browser_", "process_"))
            or name in {"read_file", "write_file", "edit_file", "search_files", "glob_files"}
        ) or name in {"process_poll", "process_log", "process_list"}:
            return False
        try:
            params = json.loads(arguments)
            if isinstance(params, dict):
                params.pop("purpose", None)
                arguments = json.dumps(params, sort_keys=True)
        except ValueError:
            pass
        arguments = re.sub(r"p\d+(e\d+)", r"\1", arguments)
        normalized = {
            key: value
            for key, value in result.items()
            if key not in {"seconds", "handle", "elements"}
        }
        digest = hashlib.sha256(
            json.dumps([arguments, normalized], sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        last, count = fingerprints.get(name, ("", 0))
        count = count + 1 if last == digest else 1
        fingerprints[name] = digest, count
        return count == 3

    def _progress(self, run_id: str, plan: Plan, reason: str, emit: Emit):
        lines = [reason]
        for step in plan.steps:
            evidence = step.get("evidence", "")
            entry = f"- {step['status']}: {step['task']}"
            lines.append(f"{entry} ({evidence})" if evidence else entry)
        calls = {}
        observed: deque[str] = deque(maxlen=5)
        for message in self.store.run_messages(run_id):
            for call in message.get("tool_calls", []):
                calls[call["id"]] = call["function"]["name"]
            if message["role"] != "tool":
                continue
            result = json.loads(message["content"])
            name = calls.get(message["tool_call_id"], "tool")
            if name in {"update_plan", "finish_task"} or result.get("status") == "not_executed":
                continue
            error = result.get("error")
            if error or "path" in result or "status" in result:
                outcome = error or result.get("status", "returned")
                path = str(result.get("path", ""))[:220]
                observed.append(f"- {name}: {outcome}" + (f" ({path})" if path else ""))
        if observed:
            lines.extend(["Recent tool outcomes:", *observed])
        summary = "\n".join(lines)
        return "incomplete", reason, {"role": "assistant", "content": summary}

    @staticmethod
    def _event_result(name: str, data: dict) -> dict:
        preview = {
            key: value
            for key, value in data.items()
            if key not in {"content", "instructions", "output", "matches", "text", "elements"}
        }
        if name == "read_file":
            preview["characters"] = len(data.get("content", ""))
        if name in {"process_run", "process_once"} and data.get("output"):
            preview["output_tail"] = data["output"][-500:]
        return preview
