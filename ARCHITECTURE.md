# Architecture Record · Day 24 · Track 3

Thiết kế của Luong Thi Hong Hanh (2A202603748), cài đặt trong `src/student_agent/workflow.py`.

## 1. System overview

```text
inputs/L3A_MOCK_xxx.json
        │  (CLI ghi case_received)
        ▼
  Coordinator (solve_case)
        │  task_assigned ──► order-agent ──► get_order, get_order_items ──► handoff
        │  task_assigned ──► payment-agent ─► get_payments ──────────────► handoff
        │  task_assigned ──► shipment-agent ► get_shipment ──────────────► handoff
        │  task_assigned ──► refund-agent ──► get_refunds ───────────────► handoff
        │  task_assigned ──► policy-agent ──► get_policy(topic) ─────────► policy_decided
        ▼
  Coordinator tổng hợp Draft (primary_issue, refund, parties, conflicts)
        ▼
  Verifier (không gọi tool) ── verification_completed (PASS hoặc DOWNGRADE_*)
        ▼
  outputs/<case_id>.json  +  traces/trace.jsonl  (CLI ghi case_finalized)
```

Mỗi case chạy tuần tự: coordinator lần lượt giao việc cho từng specialist (mỗi lần giao là một
`task_assigned`), specialist gọi tool qua `ResilientGateway`, emit `tool_result_consumed` cho mỗi
evidence nó dùng, rồi `handoff` về coordinator. Khi đã có đủ evidence, coordinator ghép `Draft`,
verifier kiểm chéo, sau đó output được ghi. Không có vòng lặp: mỗi agent chỉ được giao đúng một lần
trong một case, và coordinator không bao giờ gọi tool trực tiếp.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case`, `gateway`, `trace` | Giao việc theo thứ tự, ghép evidence thành `Draft`, quyết định topic cho policy agent. Không gọi tool. | `task_assigned` cho từng agent; output cuối sau khi verifier PASS |
| Order/item | `task_assigned(LOOKUP_ORDER)` | `get_order`, `get_order_items`. Xác nhận đơn tồn tại (`found=false` là bằng chứng vắng mặt), lấy danh sách item, `seller_id`, tổng tiền hàng + phí ship, `shipping_limit_date`. | `handoff(ORDER_FOUND / ORDER_NOT_FOUND / GATEWAY_UNAVAILABLE)` |
| Payment | `task_assigned(CHECK_PAYMENTS)` | `get_payments`. Danh sách capture, tổng đã trừ, phát hiện capture trùng (cùng `authorization_id` + cùng số tiền) và tổng vượt tiền hàng. | `handoff` sau khi emit `tool_result_consumed` |
| Shipment | `task_assigned(CHECK_SHIPMENT)` | `get_shipment`. Ngày bàn giao cho hãng (`handed_to_carrier_at`), ngày giao thực tế, hãng vận chuyển; `found=false` với đơn chưa giao. | `handoff` |
| Refund | `task_assigned(CHECK_REFUNDS)` | `get_refunds`. Trạng thái hoàn tiền (pending/failed), số tiền, hạn xử lý. | `handoff` |
| Policy | `task_assigned(FETCH_POLICY_<TOPIC>)` | `get_policy(topic)` với topic do coordinator chọn: `refund`, `refund_sla`, `payments`, `late_delivery`, `data_sources`. Không tự suy ra luật ngoài nội dung tool trả về. | `policy_decided(APPLY_<TOPIC>_POLICY)` |
| Verifier | `Draft` + danh sách `evidence_ref` đã consume | Kiểm chéo (mục 6). Không gọi tool. | `verification_completed(PASS / DOWNGRADE_*)` |

Quyền gọi tool bị chặt theo miền: order-agent chỉ gọi 2 tool của mình, payment-agent chỉ
`get_payments`, v.v. Không agent nào được gọi tool của miền khác; coordinator và verifier không gọi
tool nào. `get_seller`, `get_product`, `get_customer` không cần cho bất kỳ quyết định nào (seller_id
lấy từ items), nên không được gọi.

## 3. Giao tiếp giữa các agent

- **Envelope:** mọi event trace mang `case_id` — đó là khóa correlatation duy nhất. Gateway cache
  theo `(case_id, tool, args)` nên evidence không bao giờ trôi sang case khác; CLI gọi
  `gateway.forget_case(case_id)` sau mỗi case.
- **Điều kiện handoff:** order-agent trả `ORDER_FOUND` mới cho phép các agent còn lại chạy;
  `ORDER_NOT_FOUND` thì coordinator kết thúc case bằng `insufficient_evidence` (trích ref của
  `get_order`). Với `GATEWAY_UNAVAILABLE` (hết retry), case hạ cấp thay vì đoán.
- **Timeout:** nằm ở gateway (`call_timeout` 60s, retry tối đa 3 lần exponential backoff + jitter,
  xem `resilience.py`) — agent không tự đặt timeout hay tự retry.
- **Không vòng lặp:** thứ tự agent cố định (order → payment → shipment → refund → policy →
  verifier); không agent gọi lại agent nào; mỗi `(case_id, tool, args)` chỉ có một idempotency key.
- **Trace chỉ ghi quan sát được:** `task_assigned`, `tool_result_consumed`, `handoff`,
  `policy_decided`, `verification_completed` kèm `decision_code` dạng mã (ví dụ `ORDER_FOUND`).
  Không ghi lời khách, prompt hay suy luận nội bộ.

## 4. Evidence lifecycle

1. **Validate:** `EvidenceGateway.call` tự kiểm từng response theo
   `mcp-evidence-response-v1.schema.json`; response sai contract không bao giờ tới agent.
2. **Lưu ref:** mỗi evidence có `evidence_ref`; `CaseContext.consumed()` ghi ref vào danh sách
   `ctx.refs` và emit `tool_result_consumed` ngay khi agent bắt đầu dùng evidence đó.
3. **Map vào output:** mọi `evidence_refs` trong output (gốc `evidence_refs`, `claim_assessments`,
   `verification_completed`) đều lấy từ `ctx.refs` — tức là chỉ gồm ref đã được một agent consume
   trong case này. Kết luận nào cũng trỏ về ít nhất một ref (verifier chặn case không có ref).
4. **Không tái sử dụng:** `ResilientGateway.forget_case` xóa cache theo case sau khi case kết thúc;
  `try_call`/`call` luôn truyền đúng `case_id` của case hiện tại.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Hết lần retry thì `GatewayError(transient)`, case ra `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key | `try_call` để agent hạ cấp kết luận, hoặc fallback của CLI | `FALLBACK_TOOL_NOT_FOUND` |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Rule fallback bắt buộc | Không trace prompt; ghi `provider` vào attributes nếu cần |
| Source conflict | Không retry (không phải lỗi) | `get_policy(topic="data_sources")` → shipment (carrier tracking) là nguồn chuẩn cho `delivered_at`; ghi `data_conflicts` với `resolution_code=CARRIER_TRACKING_AUTHORITATIVE` | `policy_decided(APPLY_DATA_SOURCES_POLICY)` |
| Invalid specialist result | Không | Verifier hạ cấp cả case: `primary_issue=insufficient_evidence`, 0 tiền hoàn, `decision_code=DOWNGRADE_<LÝ_DO>` | `verification_completed(DOWNGRADE_*)` |

Thiết kế riêng của bản này: **mọi agent dùng `gateway.try_call` thay vì `call`.** Một nguồn chết
sau khi hết retry không làm cả case rơi vào fallback của CLI; agent thiếu evidence cần cho kết luận
sẽ trả `insufficient_evidence` (kèm mã `*_EVIDENCE_UNAVAILABLE`, confidence 0.25) hoặc
`needs_investigation`, còn evidence của các agent khác vẫn được giữ lại trong output.

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`).

Retry phải có giới hạn và idempotent. Không chuyển missing evidence thành dữ liệu phỏng đoán.

## 6. Verification invariants

Verifier chạy trước finalize, mỗi thất bại tạo một mã trong `DOWNGRADE_*`:

1. **Money totals:** tổng `refund_lines[].amount_brl` (làm tròn 2 chữ số) bằng
   `recommended_refund_brl`.
2. **Status/refund consistency:** `case_status=no_action` thì `recommended_refund_brl=0`;
   `primary_issue=insufficient_evidence` thì không có tiền hoàn.
3. **Confidence bounds:** `confidence` trong [0, 1]; `insufficient_evidence` phải có
   `confidence ≤ 0.5`.
4. **Evidence ownership:** case kết luận có nội dung phải có ít nhất một `evidence_ref` đã được
   consume trong cùng case (ref luôn nằm trong audit của key mình, do gateway cấp).
5. **Claim linkage:** `claim_assessments[0]` mang verdict của lời khách kèm chính các ref đó.
6. **Responsibility/action consistency:** mỗi issue có đúng một `ranked_causes` và bộ
   `responsible_parties`/`resolution_actions` sinh cùng lúc với `refund_lines` từ một nhánh nghiệp
   vụ duy nhất, nên không thể lệch nhau.

Khi bất kỳ kiểm tra nào thất bại: hạ cấp toàn bộ case thay vì "sửa cho đẹp".

## 7. Reproducibility

- Không dùng LLM: `LLM_PROVIDER` rỗng, mọi quyết định là luật nghiệp vụ all-deterministic
  (`workflow.py`), không có random seed, không có concurrency (chạy tuần tự từng case).
- Dependency: cài bằng `python -m pip install -e ".[dev]"` (Python 3.11); `pip freeze` của môi
  trường chạy nằm trong `submission.zip` manifest nếu `day24 package` yêu cầu.
- Chạy: `day24 mock-server` (terminal riêng) → `day24 run --note "<mô tả>"` → `day24 validate`.
- Dữ liệu: `sh scripts/download_data.sh` tạo `mock-data/world.json` với mã băm khớp bộ dữ liệu
  khoá học; server không được sửa.
- Giới hạn: 100 case × ~6 lời gọi MCP, chạy local, không cần GPU; một lần chạy không lỗi mất vài
  giây.
