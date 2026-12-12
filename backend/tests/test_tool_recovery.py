import asyncio

from pydantic import BaseModel, ConfigDict

from app import model
from app.agents.runtime import ToolSpec, _execute_tool
from app.agents.tool_execution import execute


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query: str


def run_scenario(handler, *, readonly=True, duplicate=False):
    context = model.InvocationContext()
    async def scenario():
        token = model.invocation.set(context)
        try:
            spec = ToolSpec("synthetic_read", "synthetic", Args, handler, read_only=readonly)
            first = await execute(spec, {}, {"query": "synthetic"}, "one", "bianzheng", _execute_tool)
            second = await execute(spec, {}, {"query": "synthetic"}, "two", "bianzheng", _execute_tool) if duplicate else None
            return first, second
        finally:
            model.invocation.reset(token)
    return asyncio.run(scenario()), context


def test_retry_success_continues_with_all_attempts():
    calls = []
    def handler(_state, _args):
        calls.append(1)
        if len(calls) < 3:
            raise TimeoutError()
        return {"documents": [{"id": "synthetic-source"}]}
    (first, _), context = run_scenario(handler)
    assert first["status"] == "success" and first["retry_count"] == 2
    assert [a["attempt_no"] for a in first["attempts"]] == [1, 2, 3]
    assert context.budget.used["tool_calls"] == 3


def test_exhaustion_cannot_be_reset_by_new_call_id():
    calls = []
    def handler(_state, _args):
        calls.append(1)
        raise TimeoutError()
    (first, second), context = run_scenario(handler, duplicate=True)
    assert first["outcome"] == second["outcome"] == "retry_exhausted"
    assert second["reused_operation"]
    assert len(calls) == context.budget.used["tool_calls"] == 4


def test_unclassified_write_timeout_is_not_blindly_repeated():
    calls = []
    def handler(_state, _args):
        calls.append(1)
        raise TimeoutError()
    (first, _), _ = run_scenario(handler, readonly=False)
    assert len(calls) == 1 and first["retry_count"] == 0


def test_empty_results_are_distinct_from_successful_evidence():
    (first, _), context = run_scenario(lambda _state, _args: {"documents": []})
    assert first["status"] == "success" and first["outcome"] == "no_match"
    assert context.budget.used["tool_calls"] == 1
