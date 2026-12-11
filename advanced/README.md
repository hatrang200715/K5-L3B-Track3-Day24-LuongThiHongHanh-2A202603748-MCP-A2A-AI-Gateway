# advanced/ · Bài tập nâng cao (bonus, tối đa +10)

| Thư mục | Bài | Điểm | Chạy test |
|---|---|---|---|
| `case_review/` | MCP Apps: màn hình duyệt case | +5 | `python -m pytest advanced/case_review/tests -q` |
| `ag_ui_timeline/` | AG-UI: timeline điều tra + chat | +5 | `python -m pytest advanced/ag_ui_timeline/tests -q` |

Cài phụ thuộc: `python -m pip install -e ".[dev,advanced]"`. Chi tiết cách chạy và demo: README
trong từng thư mục. Cả hai đều chỉ đọc `outputs/`/`traces/` của lần `day24 run` gần nhất.

## Bonus 1 · case-review (MCP Apps)

```sh
.venv/bin/python -m advanced.case_review.server            # http://127.0.0.1:8012/mcp
```

- Tool `review_case` (gắn UI `ui://case-review/review.html`), `flag_case` (chỉ UI gọi,
  `_meta.ui.visibility=["app"]`, idempotent vào `review/flags.jsonl`), `list_cases`, `list_flagged`.
- HTML thuần, tự chứa; bắt tay `ui/initialize` → `initialized`; chỉ tin message từ
  `window.parent`; render bằng `textContent`.
- Test client in-process (`mcp.Client(server)`): meta tool, MIME của resource, phát hiện ref
  không có `tool_result_consumed`, chặn `../secrets`, idempotency của flag.
- Demo host hỗ trợ MCP Apps: repo `modelcontextprotocol/ext-apps` có `examples/basic-host`.

## Bonus 2 · ag_ui_timeline (AG-UI)

```sh
day24 mock-server                                          # terminal riêng, cần chạy trước
.venv/bin/python -m advanced.ag_ui_timeline.server         # mở http://127.0.0.1:8013/
```

- Không sửa `solve_case`: `ObservingGateway` + `ObservingTrace` đẩy event vào queue, stream SSE
  bằng `ag_ui.encoder.EventEncoder`: `RUN_STARTED` → `STATE_SNAPSHOT` → (`TOOL_CALL_*`,
  `STEP_*`, `STATE_DELTA`) → tin nhắn tóm tắt → `RUN_FINISHED` (solver lỗi → `RUN_ERROR`).
- Khung chat trả lời **chỉ từ output đã có** (rule-based, cùng `threadId`).
- Trace demo ghi ra `traces/agui-trace.jsonl`, không trộn với trace nộp bài.
- Test: thứ tự event (START→ARGS→END→RESULT cho từng tool call, STEP pair khớp tên,
  TEXT_MESSAGE cùng messageId), replay STATE_SNAPSHOT+DELTA ra `status=done` + output đúng +
  đủ 5 event bắt buộc, chat từ output, solver ném lỗi → `RUN_ERROR`.
