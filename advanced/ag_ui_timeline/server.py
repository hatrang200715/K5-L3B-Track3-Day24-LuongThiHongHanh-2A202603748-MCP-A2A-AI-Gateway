"""AG-UI server: timeline điều tra thời gian thực + chat trên output đã có.

Không sửa `solve_case`: bọc gateway và trace writer bằng các lớp quan sát, đẩy
AG-UI event vào queue, stream SSE bằng `ag_ui.encoder.EventEncoder`.

Chạy:  python -m advanced.ag_ui_timeline.server [--root REPO_ROOT] [--port 8013]
Mở    http://127.0.0.1:8013/  trong trình duyệt (cần `day24 mock-server` đang chạy).

Trace của demo ghi ra `traces/agui-trace.jsonl`, không trộn vào trace nộp bài.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from ag_ui.core.events import (
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from ag_ui.core.types import RunAgentInput
from ag_ui.encoder import EventEncoder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, StreamingResponse
from starlette.routing import Route

from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import ResilientGateway, ToolOutcome
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

ROOT = Path(__file__).resolve().parents[2]
STEP_FOR_TASK = "task_assigned"
STEP_FOR_HANDOFF = "handoff"
_DONE = object()  # sentinel: kết thúc hàng đợi event của một lần điều tra


@dataclass
class ObservingGateway:
    """Cùng interface call/try_call với ResilientGateway; đẩy TOOL_CALL_* vào queue."""

    inner: ResilientGateway
    queue: asyncio.Queue[Any] = field(default_factory=asyncio.Queue)
    _seq: int = 0

    def _next_id(self, tool_name: str) -> str:
        self._seq += 1
        return f"tc_{self._seq}_{tool_name}"

    async def list_tools(self) -> list[str]:
        return await self.inner.list_tools()

    async def call(self, tool_name: str, *, case_id: str, **args: Any) -> dict[str, Any]:
        tool_call_id = self._next_id(tool_name)
        self.queue.put_nowait(ToolCallStartEvent(tool_call_id=tool_call_id, tool_call_name=tool_name))
        self.queue.put_nowait(ToolCallArgsEvent(
            tool_call_id=tool_call_id, delta=json.dumps({"case_id": case_id, **args}, default=str)))
        try:
            evidence = await self.inner.call(tool_name, case_id=case_id, **args)
        except Exception:
            self.queue.put_nowait(ToolCallEndEvent(tool_call_id=tool_call_id))
            raise
        self.queue.put_nowait(ToolCallEndEvent(tool_call_id=tool_call_id))
        # CHỈ tóm tắt: không stream toàn bộ dữ liệu khách hàng ra frontend
        data = evidence.get("data", {})
        self.queue.put_nowait(ToolCallResultEvent(
            tool_call_id=tool_call_id,
            message_id=f"res-{tool_call_id}",
            content=json.dumps({
                "evidence_ref": evidence.get("evidence_ref"),
                "found": data.get("found", True),
                "domain": tool_name.removeprefix("get_"),
            }),
        ))
        return evidence

    async def try_call(self, tool_name: str, *, case_id: str, **args: Any) -> ToolOutcome:
        try:
            evidence = await self.call(tool_name, case_id=case_id, **args)
        except Exception as exc:  # GatewayError và mọi lỗi khác → outcome lỗi
            return ToolOutcome(False, None, None, str(exc), f"{case_id}:{tool_name}")
        return ToolOutcome(True, evidence, None, None, f"{case_id}:{tool_name}")

    def forget_case(self, case_id: str) -> None:
        self.inner.forget_case(case_id)

    @property
    def stats(self) -> Any:
        return self.inner.stats


@dataclass
class ObservingTrace:
    """Vẫn ghi trace như TraceWriter (file riêng của demo) rồi đẩy STEP_* / STATE_DELTA."""

    inner: TraceWriter
    queue: asyncio.Queue[Any] = field(default_factory=asyncio.Queue)

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self.inner.emit(**kwargs)
        event_type = event.get("event_type")
        if event_type == STEP_FOR_TASK:
            # đặt tên step theo agent được giao việc; handoff của agent đó sẽ
            # kết thúc step cùng tên (actor của handoff == target của task_assigned)
            self.queue.put_nowait(StepStartedEvent(step_name=str(event.get("target"))))
        elif event_type == STEP_FOR_HANDOFF:
            self.queue.put_nowait(StepFinishedEvent(step_name=str(event.get("actor"))))
        self.queue.put_nowait(StateDeltaEvent(delta=[{
            "op": "add", "path": "/timeline/-",
            "value": {k: event.get(k) for k in
                      ("occurred_at", "actor", "event_type", "decision_code", "tool_name")},
        }]))
        return event


def _summary_text(output: dict[str, Any]) -> str:
    assessment = output.get("assessment", {})
    fr = output.get("financial_resolution", {})
    lines = ", ".join(
        f"{l['reason_code']} {l['amount_brl']} BRL ({l.get('entity_id') or 'n/a'})"
        for l in fr.get("refund_lines", [])
    ) or "không có"
    return (
        f"Case {output.get('case_id')}: {assessment.get('primary_issue')} "
        f"({assessment.get('case_status')}, confidence {assessment.get('confidence')}). "
        f"Hoàn đề xuất: {fr.get('recommended_refund_brl')} BRL — {lines}."
    )


def _answer_from_output(output: dict[str, Any], question: str) -> str:
    """Chat trả lời CHỈ từ output đã có (rule-based, không LLM nên không cần fallback)."""
    q = question.lower()
    fr = output.get("financial_resolution", {})
    parties = output.get("root_cause_analysis", {}).get("responsible_parties", [])
    refs = output.get("evidence_refs", [])
    assessment = output.get("assessment", {})
    if "hoàn" in q or "refund" in q or "tiền" in q or "money" in q:
        lines = "; ".join(
            f"{l['reason_code']}: {l['amount_brl']} BRL cho {l.get('entity_id') or 'n/a'}"
            for l in fr.get("refund_lines", [])
        )
        return (f"Hoàn đề xuất {fr.get('recommended_refund_brl')} BRL "
                f"({fr.get('currency')}). Chi tiết: {lines or 'không có dòng hoàn nào'}.")
    if "trách" in q or "respon" in q or "ai" in q:
        who = ", ".join(
            p["party_type"] + (f" ({p['party_id']})" if p.get("party_id") else "")
            for p in parties) or "không xác định"
        return f"Bên chịu trách nhiệm: {who}."
    if "bằng chứng" in q or "evidence" in q or "ref" in q:
        return f"Output trích {len(refs)} evidence_ref: {', '.join(refs[:10])}" + (
            "…" if len(refs) > 10 else "")
    return (f"Kết luận của case {output.get('case_id')}: {assessment.get('primary_issue')} "
            f"({assessment.get('case_status')}, confidence {assessment.get('confidence')}).")


async def investigation_stream(
    case: dict[str, Any],
    gateway_inner: ResilientGateway,
    trace_path: Path,
    contracts: Contracts,
    solver: Callable[..., Any] = solve_case,
    on_output: Callable[[dict[str, Any]], None] | None = None,
) -> AsyncIterator[str]:
    """Chạy `solve_case` một lần và stream AG-UI event theo đúng thứ tự protocol."""
    encoder = EventEncoder()
    case_id = case["case_id"]
    thread_id = f"day24-{case_id}"
    run_id = f"run-{case_id}"

    def enc(event: Any) -> str:
        return encoder.encode(event)

    yield enc(RunStartedEvent(thread_id=thread_id, run_id=run_id))
    yield enc(StateSnapshotEvent(snapshot={"status": "running", "timeline": [], "output": None}))
    queue: asyncio.Queue[Any] = asyncio.Queue()

    # CLI tự ghi case_received/case_finalized trong bài chính; ở đây ObservingTrace
    # ghi vào file riêng của demo và timeline cần đủ 5 event bắt buộc của workflow.
    observing_trace = ObservingTrace(
        inner=TraceWriter(trace_path, contracts), queue=queue)
    observing_trace.emit(case_id=case_id, event_type="case_received", actor="coordinator")
    observing_gateway = ObservingGateway(inner=gateway_inner, queue=queue)

    async def run_solve() -> dict[str, Any]:
        try:
            output = await solver(case, observing_gateway, observing_trace)
            observing_trace.inner.contracts.validate_output(output, f"outputs/{case_id}.json")
            return output
        finally:
            observing_gateway.forget_case(case_id)
            queue.put_nowait(_DONE)  # tín hiệu kết thúc: mọi event đã vào queue trước đó

    task = asyncio.create_task(run_solve())
    while True:
        event = await queue.get()
        if event is _DONE:
            break
        yield enc(event)

    try:
        output = task.result()
    except Exception as exc:
        observing_trace.emit(case_id=case_id, event_type="case_finalized",
                             actor="coordinator", decision_code="RUN_ERROR")
        while not queue.empty():  # đẩy nốt event của case_finalized
            yield enc(queue.get_nowait())
        yield enc(StateDeltaEvent(delta=[{"op": "replace", "path": "/status", "value": "error"}]))
        yield enc(RunErrorEvent(message=f"solver failed: {type(exc).__name__}: {exc}"))
        return  # sau RUN_ERROR không gửi gì nữa

    observing_trace.emit(case_id=case_id, event_type="case_finalized", actor="coordinator")
    while not queue.empty():  # đẩy nốt event của case_finalized trước khi chốt output
        yield enc(queue.get_nowait())
    if on_output is not None:
        on_output(output)
    yield enc(StateDeltaEvent(delta=[{"op": "replace", "path": "/output", "value": output}]))
    yield enc(StateDeltaEvent(delta=[{"op": "replace", "path": "/status", "value": "done"}]))

    message_id = f"msg-{case_id}"
    text = _summary_text(output)
    yield enc(TextMessageStartEvent(message_id=message_id, role="assistant"))
    yield enc(TextMessageContentEvent(message_id=message_id, delta=text))
    yield enc(TextMessageEndEvent(message_id=message_id))
    yield enc(RunFinishedEvent(thread_id=thread_id, run_id=run_id))


async def chat_stream(output: dict[str, Any], question: str) -> AsyncIterator[str]:
    encoder = EventEncoder()
    thread_id = f"day24-{output.get('case_id')}"
    yield encoder.encode(RunStartedEvent(thread_id=thread_id, run_id="chat"))
    message_id = f"chat-{abs(hash(question)) % 10**10}"
    answer = _answer_from_output(output, question)
    yield encoder.encode(TextMessageStartEvent(message_id=message_id, role="assistant"))
    yield encoder.encode(TextMessageContentEvent(message_id=message_id, delta=answer))
    yield encoder.encode(TextMessageEndEvent(message_id=message_id))
    yield encoder.encode(RunFinishedEvent(thread_id=thread_id, run_id="chat"))


def build_app(root: Path, solver: Callable[..., Any] = solve_case) -> Starlette:
    root = root.resolve()
    settings = Settings.load(root)
    contracts = Contracts(root / "contracts" / "schemas")
    outputs: dict[str, dict[str, Any]] = {}  # thread_id (day24-<case_id>) → output

    async def investigate(request: Request) -> StreamingResponse:
        body = RunAgentInput(**await request.json())
        case_id = (body.forwarded_props or {}).get("case_id") or (
            (body.state or {}).get("case_id"))
        case_path = root / "inputs" / f"{case_id}.json"
        if not case_path.is_file():
            async def bad() -> AsyncIterator[str]:
                encoder = EventEncoder()
                yield encoder.encode(RunStartedEvent(thread_id="?", run_id="?"))
                yield encoder.encode(RunErrorEvent(message=f"unknown case_id: {case_id!r}"))
            return StreamingResponse(bad(), media_type="text/event-stream")
        case = json.loads(case_path.read_text(encoding="utf-8"))

        async def stream() -> AsyncIterator[str]:
            async with connect_gateway(settings.mcp_endpoint, settings.team_api_key,
                                       contracts) as raw:
                gateway = ResilientGateway(raw)

                def store(output: dict[str, Any]) -> None:
                    outputs[f"day24-{case_id}"] = output

                async for chunk in investigation_stream(
                    case, gateway, root / "traces" / "agui-trace.jsonl", contracts, solver,
                    on_output=store,
                ):
                    yield chunk

        return StreamingResponse(stream(), media_type="text/event-stream")

    async def chat(request: Request) -> StreamingResponse:
        body = RunAgentInput(**await request.json())
        thread_id = body.thread_id
        output = outputs.get(thread_id)
        if output is None:
            async def no_output() -> AsyncIterator[str]:
                encoder = EventEncoder()
                yield encoder.encode(RunStartedEvent(thread_id=thread_id, run_id="chat"))
                yield encoder.encode(RunErrorEvent(
                    message="chưa điều tra case nào trong thread này"))
            return StreamingResponse(no_output(), media_type="text/event-stream")
        question = body.messages[-1].content if body.messages else ""
        return StreamingResponse(chat_stream(output, question), media_type="text/event-stream")

    async def index(_request: Request) -> HTMLResponse:
        html = (Path(__file__).parent / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(html)

    return Starlette(routes=[Route("/", index), Route("/investigate", investigate,
                                                      methods=["POST"]),
                             Route("/chat", chat, methods=["POST"])])


def main() -> None:
    parser = argparse.ArgumentParser(description="AG-UI timeline + chat cho Day24 workflow")
    parser.add_argument("--root", default=str(Path.cwd()))
    parser.add_argument("--port", type=int, default=8013)
    args = parser.parse_args()
    import uvicorn

    print(f"AG-UI app on http://127.0.0.1:{args.port}/ (root={args.root})", file=sys.stderr)
    uvicorn.run(build_app(Path(args.root)), host="127.0.0.1", port=args.port,
                log_level="warning")


if __name__ == "__main__":
    main()
