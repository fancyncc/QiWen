"""Run-scoped MCP SDK dispatcher; transport is in-process, contracts are MCP tools."""
from __future__ import annotations

import inspect
import json
import anyio
from pydantic import JsonValue
from mcp import ClientSession
from mcp.shared.memory import create_client_server_memory_streams

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from ..blocking import run_blocking
from ..conversation_store import canonical


class Gateway:
    def __init__(self):
        self.server = MCPServer("岐问运行工具")
        self.bindings = {}
        self.registered = set()
        self.errors = {}

    async def call(self, spec, state, arguments):
        name = spec.name + "__v" + spec.version
        self.bindings[name] = (spec, state)
        error_key = (name, canonical(arguments))
        self.errors.pop(error_key, None)
        if name not in self.registered:
            async def bound(**values):
                current, scope = self.bindings[name]
                parsed = current.args_schema.model_validate(values)
                try:
                    result = (current.handler(scope, parsed) if inspect.iscoroutinefunction(current.handler)
                              else await run_blocking(current.handler, scope, parsed))
                    if inspect.isawaitable(result):
                        result = await result
                    if current.result_schema:
                        result = current.result_schema.model_validate(json.loads(json.dumps(result, ensure_ascii=False, allow_nan=False))).model_dump()
                    return result
                except BaseException as exc:
                    self.errors[(name, canonical(values))] = exc
                    raise
            parameters = [inspect.Parameter(key, inspect.Parameter.KEYWORD_ONLY,
                default=inspect.Parameter.empty if value.is_required() else value.default,
                annotation=value.rebuild_annotation()) for key, value in spec.args_schema.model_fields.items()]
            bound.__signature__ = inspect.Signature(parameters, return_annotation=spec.result_schema or dict[str, JsonValue])
            bound.__annotations__ = {key: value.rebuild_annotation() for key, value in spec.args_schema.model_fields.items()}
            bound.__annotations__["return"] = spec.result_schema or dict[str, JsonValue]
            self.server.add_tool(bound, name=name, description=spec.description,
                                 annotations=ToolAnnotations(read_only_hint=spec.read_only, destructive_hint=not spec.read_only),
                                 structured_output=True)
            self.registered.add(name)
        try:
            async with create_client_server_memory_streams() as (client_streams, server_streams):
                async with anyio.create_task_group() as group:
                    # The SDK's low-level stream runner is isolated here and
                    # pinned by requirements. No extra process or port needed.
                    async def serve():
                        lowlevel = self.server._lowlevel_server
                        await lowlevel.run(*server_streams, lowlevel.create_initialization_options())
                    group.start_soon(serve)
                    async with ClientSession(*client_streams) as session:
                        await session.initialize()
                        result = await session.call_tool(name, arguments)
                    group.cancel_scope.cancel()
        except ToolError as exc:
            if exc.__cause__:
                raise exc.__cause__ from None
            raise
        if result.is_error:
            original = self.errors.pop(error_key, None)
            if original:
                raise original
            raise ValueError("MCP tool returned a protocol error")
        data = result.structured_content
        if not isinstance(data, dict):
            raise ValueError("MCP returned no structured object")
        return data
