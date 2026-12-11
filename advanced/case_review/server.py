"""MCP Apps server `case-review`: màn hình duyệt case cho người vận hành.

Server chỉ ĐỌC `outputs/` và `traces/` của lần chạy `day24 run`; không gọi Evidence
Gateway và không bao giờ tạo/sửa `evidence_ref`. Duy nhất tool `flag_case` ghi dữ
liệu, vào `review/flags.jsonl` (ngoài vùng outputs/traces).

Chạy:  python -m advanced.case_review.server [--root REPO_ROOT] [--port 8012]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer

# cùng pattern với student_agent/cases.py để chặn path traversal
CASE_ID_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9_-]{2,63}$")
REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")

REVIEW_HTML_URI = "ui://case-review/review.html"


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_case(root: Path, case_id: str) -> dict[str, Any]:
    """Đọc output + trace của một case; raise ValueError nếu case_id/hồ sơ không hợp lệ."""
    if not CASE_ID_PATTERN.fullmatch(case_id or ""):
        raise ValueError(f"invalid case_id: {case_id!r}")
    output_path = root / "outputs" / f"{case_id}.json"
    if not output_path.is_file():
        raise ValueError(f"no output for case {case_id} (run `day24 run` first)")
    output = _read_json(output_path)
    if output.get("case_id") != case_id:
        raise ValueError(f"output file for {case_id} has mismatched case_id")

    timeline: list[dict[str, Any]] = []
    consumed_by: dict[str, list[dict[str, str]]] = {}
    trace_path = root / "traces" / "trace.jsonl"
    if trace_path.is_file():
        for line in trace_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            if event.get("case_id") != case_id:
                continue
            timeline.append({
                "occurred_at": event.get("occurred_at"),
                "actor": event.get("actor"),
                "event_type": event.get("event_type"),
                "decision_code": event.get("decision_code"),
                "tool_name": event.get("tool_name"),
            })
            for ref in event.get("evidence_refs") or []:
                if event.get("event_type") == "tool_result_consumed":
                    consumed_by.setdefault(ref, []).append(
                        {"actor": event.get("actor"), "tool_name": event.get("tool_name")}
                    )
    evidence_refs = [
        {
            "evidence_ref": ref,
            "consumed_by": consumed_by.get(ref),
            "linkage": "consumed" if ref in consumed_by else "unlinked",
        }
        for ref in output.get("evidence_refs", [])
    ]
    return {
        "assessment": output.get("assessment"),
        "financial_resolution": output.get("financial_resolution"),
        "responsible_parties": output.get("root_cause_analysis", {}).get("responsible_parties"),
        "data_conflicts": output.get("data_conflicts"),
        "timeline": timeline,
        "evidence_refs": evidence_refs,
        "unlinked_ref_count": sum(1 for item in evidence_refs if item["linkage"] == "unlinked"),
    }


def _append_flag(root: Path, case_id: str, reason_code: str) -> dict[str, Any]:
    """Idempotent: cùng (case_id, reason_code) chỉ tạo một dòng flags.jsonl."""
    flags_path = root / "review" / "flags.jsonl"
    flags_path.parent.mkdir(parents=True, exist_ok=True)
    existing: set[tuple[str, str]] = set()
    if flags_path.is_file():
        for line in flags_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                existing.add((row.get("case_id"), row.get("reason_code")))
    if (case_id, reason_code) in existing:
        return {"flagged": False, "reason": "already flagged", "flags_path": str(flags_path)}
    with flags_path.open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps({"case_id": case_id, "reason_code": reason_code}, ensure_ascii=False) + "\n"
        )
    return {"flagged": True, "flags_path": str(flags_path)}


def build_server(root: Path) -> MCPServer:
    root = root.resolve()
    apps = Apps()

    @apps.tool(resource_uri=REVIEW_HTML_URI, description="Duyệt một case: kết luận, refund, trace")
    def review_case(case_id: str) -> dict[str, Any]:
        try:
            return _load_case(root, case_id)
        except ValueError as exc:
            return {"error": str(exc)}

    html = (Path(__file__).parent / "review.html").read_text(encoding="utf-8")
    apps.add_html_resource(
        REVIEW_HTML_URI,
        html,
        name="case-review-ui",
        title="Case Review",
        description="Xem kết luận, refund, timeline trace và đánh dấu case cần xem lại",
    )

    # Extension contributions được snapshot lúc MCPServer khởi tạo:
    # mọi tool/resource của Apps phải đăng ký xong trước dòng này.
    server: MCPServer = MCPServer(
        name="case-review",
        title="Day24 Case Review",
        description="Duyệt kết quả multi-agent trước khi nộp: chỉ đọc outputs/ và traces/.",
        extensions=[apps],
    )

    def _flag_case_impl(case_id: str, reason_code: str) -> dict[str, Any]:
        if not CASE_ID_PATTERN.fullmatch(case_id or ""):
            return {"error": f"invalid case_id: {case_id!r}"}
        if not REASON_CODE_PATTERN.fullmatch(reason_code or ""):
            return {"error": f"invalid reason_code: {reason_code!r}"}
        try:
            _load_case(root, case_id)  # chỉ flag case có hồ sơ
        except ValueError as exc:
            return {"error": str(exc)}
        return _append_flag(root, case_id, reason_code)

    # flag_case không có UI riêng nhưng chỉ được gọi từ UI: _meta.ui.visibility=["app"]
    server.add_tool(_flag_case_impl, name="flag_case",
                    description="Đánh dấu case cần xem lại (chỉ UI gọi được)",
                    meta={"ui": {"visibility": ["app"]}})

    def list_cases() -> list[dict[str, Any]]:
        rows = []
        for path in sorted((root / "outputs").glob("*.json")):
            try:
                output = _read_json(path)
            except (OSError, json.JSONDecodeError):
                continue
            assessment = output.get("assessment", {})
            rows.append({
                "case_id": output.get("case_id", path.stem),
                "primary_issue": assessment.get("primary_issue"),
                "case_status": assessment.get("case_status"),
                "confidence": assessment.get("confidence"),
                "recommended_refund_brl": output.get("financial_resolution", {}).get(
                    "recommended_refund_brl"
                ),
            })
        return rows

    def list_flagged() -> list[dict[str, Any]]:
        flags_path = root / "review" / "flags.jsonl"
        if not flags_path.is_file():
            return []
        rows = []
        for line in flags_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
        return rows

    server.add_tool(list_cases, name="list_cases",
                    description="Liệt kê mọi case đã chạy với assessment tóm tắt")
    server.add_tool(list_flagged, name="list_flagged",
                    description="Liệt kê các case đã bị đánh dấu xem lại")
    return server


def build_http_app(root: Path) -> Any:
    """ASGI app gộp: MCP server tại /mcp + trang host demo tại /host."""
    from starlette.applications import Starlette
    from starlette.responses import HTMLResponse
    from starlette.routing import Mount, Route

    server = build_server(root)
    here = Path(__file__).parent

    async def host_page(_request: Any) -> HTMLResponse:
        return HTMLResponse((here / "host.html").read_text(encoding="utf-8"))

    async def app_page(_request: Any) -> HTMLResponse:
        return HTMLResponse((here / "review.html").read_text(encoding="utf-8"))

    mcp_app = server.streamable_http_app()
    # Mount làm mất lifespan của app con: phải nối lại để session manager chạy.
    return Starlette(routes=[
        Route("/host", host_page),
        Route("/app.html", app_page),
        Mount("/", app=mcp_app),
    ], lifespan=mcp_app.router.lifespan_context)


def main() -> None:
    parser = argparse.ArgumentParser(description="case-review MCP server (MCP Apps)")
    parser.add_argument("--root", default=str(Path.cwd()),
                        help="thư mục gốc fork (chứa outputs/, traces/)")
    parser.add_argument("--port", type=int, default=8012)
    args = parser.parse_args()

    import uvicorn

    print(f"case-review on http://127.0.0.1:{args.port}/mcp · host demo: "
          f"http://127.0.0.1:{args.port}/host (root={args.root})", file=sys.stderr)
    uvicorn.run(build_http_app(Path(args.root)), host="127.0.0.1", port=args.port,
                log_level="warning")


if __name__ == "__main__":
    main()
