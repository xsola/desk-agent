import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from jsonschema import Draft202012Validator, ValidationError

from desk_agent.contracts import ToolResult

Handler = Callable[..., Awaitable[dict | ToolResult]]


def object_schema(properties: dict, *required: str) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def string(maximum: int) -> dict:
    return {"type": "string", "minLength": 1, "maxLength": maximum}


@dataclass
class RegisteredTool:
    schema: dict
    validator: Draft202012Validator
    handler: Handler


class Registry:
    def __init__(self):
        self.tools: dict[str, RegisteredTool] = {}

    def add(self, name: str, description: str, schema: dict, handler: Handler) -> None:
        if name in self.tools:
            raise ValueError(f"Duplicate tool: {name}")
        schema = {**schema, "properties": {**schema.get("properties", {}), "purpose": string(160)}}
        Draft202012Validator.check_schema(schema)
        self.tools[name] = RegisteredTool(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": schema,
                },
            },
            Draft202012Validator(schema),
            handler,
        )

    def schemas(self) -> list[dict]:
        return [tool.schema for tool in self.tools.values()]

    async def call(self, name: str, arguments: str) -> ToolResult:
        tool = self.tools.get(name)
        if tool is None:
            return ToolResult({"error": "unknown_tool", "message": "Choose a registered tool."})
        try:
            if len(arguments) > 65536:
                raise ValueError("Tool arguments exceed 64 Ki characters.")
            args = json.loads(arguments)
            tool.validator.validate(args)
            args.pop("purpose", None)
        except (ValueError, ValidationError) as exc:
            return ToolResult(
                {
                    "error": "invalid_arguments",
                    "message": (
                        exc.message[:450] if isinstance(exc, ValidationError) else str(exc)[:450]
                    ),
                }
            )
        try:
            result = await tool.handler(**args)
            return result if isinstance(result, ToolResult) else ToolResult(result)
        except (OSError, ValueError) as exc:
            return ToolResult({"error": type(exc).__name__, "message": str(exc)[:450]})
