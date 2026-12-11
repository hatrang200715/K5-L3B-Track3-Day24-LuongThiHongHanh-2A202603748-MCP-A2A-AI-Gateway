"""Test MCP Apps case-review server bằng client in-process (mcp.Client).

Chạy: .venv/bin/python -m pytest advanced/case_review/tests -q
Không cần mock-server: client kết nối trực tiếp vào instance MCPServer.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from mcp import Client

from mcp.server.apps import APP_MIME_TYPE

from advanced.case_review.server import REVIEW_HTML_URI, build_server

ROOT = Path(__file__).resolve().parents[3]


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(scope="module")
def server():
    return build_server(ROOT)


def client(server):
    return Client(server)


def test_tool_meta_and_visibility(server):
    tools = run(_tools(server))
    assert "review_case" in tools
    ui = tools["review_case"].meta["ui"]
    assert ui["resourceUri"] == REVIEW_HTML_URI
    assert "flag_case" in tools
    assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]


def test_read_resource_html_mime(server):
    async def go():
        async with client(server) as c:
            return await c.read_resource(REVIEW_HTML_URI)
    result = run(go())
    contents = result.contents[0]
    assert contents.mime_type == "text/html;profile=mcp-app"
    assert "<html" in contents.text and "postMessage" in contents.text


def test_review_case_and_unlinked_ref_detection(tmp_path):
    # sao chép outputs/traces thật rồi chèn một ref "mồ côi" vào một case
    import shutil
    (tmp_path / "outputs").mkdir()
    (tmp_path / "traces").mkdir()
    for name in ("outputs", "traces"):
        src = ROOT / name
        if src.is_dir():
            shutil.copytree(src, tmp_path / name, dirs_exist_ok=True)
    case_id = "L3A_MOCK_001"
    output = json.loads((tmp_path / "outputs" / f"{case_id}.json").read_text())
    output["evidence_refs"].append("ev_MOCK_orphanref0000000000000000000000")
    (tmp_path / "outputs" / f"{case_id}.json").write_text(json.dumps(output))

    async def go():
        async with Client(build_server(tmp_path)) as c:
            return await c.call_tool("review_case", {"case_id": case_id})
    result = run(go())
    sc = result.structured_content
    assert sc["assessment"]["primary_issue"]
    unlinked = [r for r in sc["evidence_refs"] if r["linkage"] == "unlinked"]
    assert len(unlinked) == 1 and unlinked[0]["evidence_ref"].startswith("ev_MOCK_orphanref")
    assert sc["unlinked_ref_count"] == 1
    assert sc["timeline"], "timeline trace phải có event"


def test_case_id_traversal_rejected(server):
    async def go():
        async with client(server) as c:
            return await c.call_tool("review_case", {"case_id": "../secrets"})
    result = run(go())
    assert "invalid case_id" in (result.structured_content or {}).get("error", "")


def test_flag_case_idempotent(tmp_path):
    import shutil
    (tmp_path / "outputs").mkdir()
    shutil.copytree(ROOT / "outputs", tmp_path / "outputs", dirs_exist_ok=True)

    async def go():
        async with Client(build_server(tmp_path)) as c:
            args = {"case_id": "L3A_MOCK_001", "reason_code": "NEEDS_HUMAN_REVIEW"}
            first = await c.call_tool("flag_case", args)
            second = await c.call_tool("flag_case", args)
            listed = await c.call_tool("list_flagged", {})
            return first, second, listed
    first, second, listed = run(go())
    f1 = first.structured_content
    f2 = second.structured_content
    assert f1["flagged"] is True
    assert f2["flagged"] is False and f2["reason"] == "already flagged"
    flags = (tmp_path / "review" / "flags.jsonl").read_text().strip().splitlines()
    assert len(flags) == 1
    rows = listed.structured_content["result"]
    assert rows and rows[0]["case_id"] == "L3A_MOCK_001"


def test_flag_case_rejects_bad_reason(server):
    async def go():
        async with client(server) as c:
            return await c.call_tool(
                "flag_case", {"case_id": "L3A_MOCK_001", "reason_code": "bad reason!"})
    result = run(go())
    assert "invalid reason_code" in (result.structured_content or {}).get("error", "")


def test_list_cases(server):
    async def go():
        async with client(server) as c:
            return await c.call_tool("list_cases", {})
    result = run(go())
    rows = result.structured_content["result"]
    assert len(rows) == 100
    assert {"case_id", "primary_issue", "case_status", "recommended_refund_brl"} <= set(rows[0])


def _tools(server):
    async def go():
        async with client(server) as c:
            return {t.name: t for t in (await c.list_tools()).tools}
    return go()
