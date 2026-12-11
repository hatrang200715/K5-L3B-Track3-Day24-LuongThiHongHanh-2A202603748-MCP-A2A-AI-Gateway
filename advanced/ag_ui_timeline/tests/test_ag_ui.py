"""Test AG-UI event stream của advanced/ag_ui_timeline/server.py.

Chạy: .venv/bin/python -m pytest advanced/ag_ui_timeline/tests -q
Mock Evidence Gateway chạy in-process (uvicorn, cổng ngẫu nhiên), fault-rate 0.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
from pathlib import Path

import pytest
import uvicorn

ROOT = Path(__file__).resolve().parents[3]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def mock_server():
    """Evidence Gateway in-process trên một cổng ngẫu nhiên."""
    import os

    from dotenv import load_dotenv
    from evidence_mock.server import EvidenceService, build_app
    from evidence_mock.world import World

    load_dotenv(ROOT / ".env")
    port = _free_port()
    world = World.load(ROOT / "mock-data" / "world.json")
    service = EvidenceService(world, audit_path=None, seed=11)
    app = build_app(service, [os.environ["MCP_API_KEY"]])
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    os.environ["MCP_ENDPOINT"] = f"http://127.0.0.1:{port}/mcp"
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(timeout=10)


def _collect(chunks: list[str]) -> list[dict]:
    events = []
    for chunk in chunks:
        for line in chunk.splitlines():
            if line.startswith("data: "):
                events.append(json.loads(line[len("data: "):]))
    return events


def _run_investigation(case_id: str, mock_server, tmp_path: Path,
                       solver=None) -> list[dict]:
    from student_agent.config import Settings
    from student_agent.contracts import Contracts
    from student_agent.mcp_gateway import connect_gateway
    from student_agent.resilience import ResilientGateway

    from advanced.ag_ui_timeline.server import investigation_stream

    settings = Settings.load(ROOT)
    contracts = Contracts(ROOT / "contracts" / "schemas")
    case = json.loads((ROOT / "inputs" / f"{case_id}.json").read_text())

    async def go() -> list[str]:
        from advanced.ag_ui_timeline.server import solve_case  # noqa: F401
        solver_fn = solver
        if solver_fn is None:
            from student_agent.workflow import solve_case as solver_fn
        async with connect_gateway(settings.mcp_endpoint, settings.team_api_key,
                                   contracts) as raw:
            gateway = ResilientGateway(raw)
            return [chunk async for chunk in investigation_stream(
                case, gateway, tmp_path / "agui-trace.jsonl", contracts, solver_fn)]

    return _collect(asyncio.run(go()))


def test_event_ordering(mock_server, tmp_path):
    events = _run_investigation("L3A_MOCK_001", mock_server, tmp_path)
    types = [e["type"] for e in events]
    assert types[0] == "RUN_STARTED"
    assert types[-1] == "RUN_FINISHED"
    assert "RUN_ERROR" not in types

    # mỗi toolCallId có đủ START → ARGS → END → RESULT theo thứ tự
    seen: dict[str, list[str]] = {}
    for e in events:
        if e["type"].startswith("TOOL_CALL_"):
            key = {"TOOL_CALL_START": "start", "TOOL_CALL_ARGS": "args",
                   "TOOL_CALL_END": "end", "TOOL_CALL_RESULT": "result"}[e["type"]]
            seen.setdefault(e["toolCallId"], []).append(key)
    assert seen, "phải có ít nhất một tool call"
    for tool_call_id, steps in seen.items():
        assert steps == ["start", "args", "end", "result"], (tool_call_id, steps)

    # STEP_STARTED / STEP_FINISHED khớp stepName, không step nào mở
    open_steps: list[str] = []
    for e in events:
        if e["type"] == "STEP_STARTED":
            open_steps.append(e["stepName"])
        elif e["type"] == "STEP_FINISHED":
            assert open_steps and open_steps[-1] == e["stepName"], (open_steps, e["stepName"])
            open_steps.pop()
    assert not open_steps

    # TEXT_MESSAGE_START → CONTENT+ → END với cùng messageId
    msg_ids = [e["messageId"] for e in events if e["type"].startswith("TEXT_MESSAGE_")]
    assert len(set(msg_ids)) == 1


def test_state_replay_gives_done_output_and_full_timeline(mock_server, tmp_path):
    events = _run_investigation("L3A_MOCK_001", mock_server, tmp_path)
    state: dict = {}
    for e in events:
        if e["type"] == "STATE_SNAPSHOT":
            state = e["snapshot"]
        elif e["type"] == "STATE_DELTA":
            for op in e["delta"]:
                if op["op"] == "add" and op["path"] == "/timeline/-":
                    state.setdefault("timeline", []).append(op["value"])
                elif op["op"] == "replace" and op["path"].startswith("/"):
                    state[op["path"][1:]] = op["value"]
    assert state["status"] == "done"
    assert state["output"]["case_id"] == "L3A_MOCK_001"
    timeline_types = {row["event_type"] for row in state["timeline"] if row}
    required = {"case_received", "task_assigned", "handoff",
                "verification_completed", "case_finalized"}
    assert required <= timeline_types, required - timeline_types
    assert "tool_result_consumed" in timeline_types


def test_chat_answers_from_output(mock_server, tmp_path):
    events = _run_investigation("L3A_MOCK_001", mock_server, tmp_path)
    output = next(e for e in events if e["type"] == "STATE_DELTA"
                  and any(op["path"] == "/output" for op in e["delta"]))
    final_output = [op["value"] for op in output["delta"] if op["path"] == "/output"][0]

    from advanced.ag_ui_timeline.server import _answer_from_output, chat_stream

    answer = _answer_from_output(final_output, "hoàn bao nhiêu?")
    refund = final_output["financial_resolution"]["recommended_refund_brl"]
    assert str(refund) in answer

    chat_events = _collect([chunk for chunk in asyncio.run(_gather(chat_stream(final_output,
                                                                               "hoàn bao nhiêu?")))])
    types = [e["type"] for e in chat_events]
    assert types[0] == "RUN_STARTED" and types[-1] == "RUN_FINISHED"
    text = "".join(e["delta"] for e in chat_events if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert str(refund) in text


async def _gather(agen):
    return [chunk async for chunk in agen]


def test_solver_error_ends_with_run_error(mock_server, tmp_path):
    def broken_solver(case, gateway, trace):
        raise NotImplementedError("boom")

    events = _run_investigation("L3A_MOCK_001", mock_server, tmp_path, solver=broken_solver)
    types = [e["type"] for e in events]
    assert types[0] == "RUN_STARTED"
    assert types[-1] == "RUN_ERROR"
    assert "boom" in events[-1]["message"]
    assert "RUN_FINISHED" not in types
