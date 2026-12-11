# Báo cáo Day 24 · Track 3 · Luong Thi Hong Hanh · 2A202603748

Fork: https://github.com/hatrang200715/K5-L3B-Track3-Day24-LuongThiHongHanh-2A202603748-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `8efa594` ("Giai phap L3A: solve_case multi-agent, kien truc, du doan thi nghiem")

Tổng quan cơ chế đã cài (căn cứ để dự đoán): một lần chạy `fault=0` mất 615 request MCP (≈6,15
request/case: get_order, get_order_items, get_payments, get_shipment, get_refunds, get_policy 1–2
topic). Mọi agent gọi qua `ResilientGateway` bằng `try_call`: lỗi tạm thời được retry tối đa 3 lần
(exponential backoff + jitter); hết retry thì agent tự hạ cấp case thành `insufficient_evidence`
thay vì để CLI ghi fallback — vì vậy tôi dự đoán `fallback_cases = 0` ở cả ba điều kiện.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tạm thời nào để retry; không call nào thất bại. |
| `fault=0.05` | 30–40 | 0 | ≈5% của 615 request ≈ 30 call bị lỗi tạm thời, mỗi call sinh 1–2 retry; gần như tất cả thành công ở lần retry đầu (p một call cạn 3 attempt ≈ 0.05³ ≈ 1,25×10⁻⁴ → kỳ vọng < 0,1 case). |
| `fault=0.2` | 130–160 | 0 | ≈20% của 615 ≈ 123 call lỗi lần đầu; retry lỗi tiếp ở vòng 2 (≈25) và vòng 3 (≈5) đẩy tổng retry lên ~153. Số call cạn 3 attempt: 615×0.2³ ≈ 5 → các case đó hạ cấp thành `insufficient_evidence` qua `try_call`, không phải fallback của CLI. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- Đúng: `fallback_cases = 0` ở cả ba điều kiện; `retries` của `fault=0.2` là 157, nằm trong dự
  đoán 130–160 (mô hình vòng lặp lỗi 123 + 25 + 5 ≈ 153 khớp sai số ±3%).
- Sai nhẹ: `retries` của `fault=0.05` là 29, thấp hơn đáy dự đoán 30 một đơn vị. Khi tính 30–40 tôi
  đã cộng thêm ~1–2 retry cho "lỗi ở vòng retry 2" nhưng với p=0.05 kỳ vọng chỉ ≈1,5, nên thực tế
  (29 ≈ 31 lần lỗi lần đầu trừ nhiễu) nằm dưới đáy khoảng. Bài học: khoảng dự đoán nên lấy từ kỳ
  vọng ± nhiễu Poisson (√31 ≈ 5,6), tức 25–37, thay vì cộng thêm cơ chế chưa đáng kể.
- Sai: tôi dự đoán 1–2 case bị hạ cấp ở `fault=0.2`, thực tế **4 case**
  (`L3A_MOCK_020`, `021`, `071`, `075`, đều `POLICY_EVIDENCE_UNAVAILABLE`, confidence 0.25) từ 5
  call cạn retry. Sai vì: (a) tôi nhân nhầm 0.2⁴ trong bản nháp đầu (4 attempt) trong khi
  `RetryPolicy.max_attempts = 3` — kỳ vọng đúng là 615×0.2³ ≈ 5 call; (b) tôi không dự liệu một
  case có thể hứng **2** call cạn retry (5 call / 4 case), và việc hạ cấp giữa chừng làm 2 topic
  policy kế tiếp không được gọi nên `requests` giảm 615 → 613.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`); `workflow_sha` `a3b7de1a3d5f` giống nhau ở cả 3 lần chạy nên khác biệt hoàn toàn
do điều kiện lỗi.

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | a3b7de1a3d5f | 615 | 615 | 0 | 0 | 0 |
| `fault=0.05` | a3b7de1a3d5f | 615 | 644 | 29 | 0 | 0 |
| `fault=0.2` | a3b7de1a3d5f | 613 | 770 | 157 | 5 | 0 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức nào?** Ở `fault=0.05`, 29 lần lỗi tạm thời đều được retry phục hồi
  (`failures=0`, `fallback_cases=0`, 100/100 output vẫn đúng phân loại như `fault=0`): retry che
  được 100% lỗi ở mức lỗi 5%. Ở `fault=0.2`, 157 retry phục hồi được 152/157 call (96,8%); 5 call
  cạn 3 attempt, tương ứng kỳ vọng lý thuyết 615×0.2³ ≈ 4,9. Dù vậy `fallback_cases` vẫn bằng 0 ở
  cả hai điều kiện vì agent dùng `try_call`: case thiếu evidence bị **hạ cấp** thành
  `insufficient_evidence` (4 case: `L3A_MOCK_020`, `021`, `071`, `075`) chứ không crash và không bịa
  dữ liệu.
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi?** `requests` đếm số lần agent gọi
  `gateway.call` (615 khi không hạ cấp giữa chừng); `server_calls` đếm số lần thật sự chạm server.
  Mỗi retry là một server call thêm: `server_calls − requests` đúng bằng `retries`
  (644−615 = 29 ở `fault=0.05`; 770−613 = 157 ở `fault=0.2`). Ở `fault=0.2` `requests` giảm còn 613
  vì 4 case hạ cấp sau lỗi policy nên 2 topic policy kế tiếp không được gọi.
- **Case nào bị fallback ở `fault=0.2` và ảnh hưởng?** Không case nào vào fallback của CLI. 4 case
  nói trên bị agent tự hạ cấp: kết luận của các case đó ở điều kiện lỗi là `insufficient_evidence`,
  confidence 0.25, 0 tiền hoàn — tức là mất tạm thông tin nghiệp vụ (3 case late_delivery và 1 case
  không xác định) nhưng không có kết luận sai. Vì bài được chấm theo lần chạy cuối (`fault=0`), 4
  case này không ảnh hưởng điểm nộp; chúng chỉ thể hiện giới hạn chịu lỗi của hệ thống.

## 2. Naive so với resilient (`day24 simulate`)

| scenario | naive | resilient | detail |
|---|---|---|---|
| happy_path | OK (4 calls) | OK (4 calls, 0 retry, 0 dedup) | — |
| transient_timeout | CRASH (2 calls) | OK (3 calls, 1 retry, 1 dedup) | naive: TimeoutError: MCP tool get_payments timed out |
| server_503_twice | CRASH (1 call) | OK (4 calls, 2 retry, 2 dedup) | naive: RuntimeError: 503 service unavailable |
| hung_call | OK (2 calls) | OK (3 calls, 1 retry, 1 dedup) | — |
| full_outage | CRASH (2 calls) | FALLBACK (4 calls, 2 retry, 2 dedup) | transient → insufficient_evidence |
| not_found | CRASH (1 call) | FALLBACK (1 call) | not_found → insufficient_evidence |
| bad_response | CRASH (2 calls) | FALLBACK (2 calls) | invalid_response → insufficient_evidence |
| duplicate_calls | OK (5 calls) | OK (2 calls, 3 dedup) | — |
| llm_primary_down | CRASH (1 call) | OK (1 call, secondary) | naive: LLMError: overloaded |
| llm_bad_json | CRASH (1 call) | OK (1 call, secondary) | naive: ValueError: no JSON in response |
| llm_all_down | CRASH (1 call) | FALLBACK (1 call, rule_fallback) | LLM down → rule |

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- **Gọi trùng (`duplicate_calls`):** naive mất 5 calls cho cùng một nhu cầu dữ liệu, resilient chỉ
  mất 2 (3 dedup). Cơ chế: **idempotency cache** — `idempotency_key(case_id, tool, args)` và
  `ResilientGateway._results` trả lại evidence đã có cho cùng key, kèm `_inflight` gộp các call
  đồng thời vào một future; cache bị xóa theo case bằng `forget_case` nên không lẫn sang case khác.
- **Naive crash (`transient_timeout`, `server_503_twice`):** naive raise ngay ở lần lỗi đầu; resilient
  sửa bằng **retry giới hạn** trong `RetryPolicy` (tối đa 3 attempt, exponential backoff 0.5s×2ⁿ
  ghóp 8s, jitter ±25%, `call_timeout` 60s) và phân loại lỗi qua `classify()` (transient mới retry,
  not_found vào cache âm, invalid_response không retry). Hết cách cứu thì `fallback.py` chuyển thành
  `insufficient_evidence` thay vì để case chết hoặc bịa dữ liệu.

## 3. Phân tích 3 case

### 3.1 Một case `insufficient_evidence`: `L3A_MOCK_007`

Lời khách: "I paid for order 17730abf… and never heard back." Coordinator giao order-agent gọi
`get_order` — server trả evidence `ev_MOCK_ra5LrLUeJJToCklMxWAbQW1Ugqq_m80E` với `data.found=false`:
đơn **không tồn tại** trong dữ liệu. Đây là bằng chứng của sự vắng mặt, không phải lỗi: order-agent
emit `tool_result_consumed` cho ref này rồi `handoff(ORDER_NOT_FOUND)`; coordinator không gọi thêm
agent nào (payment/shipment/refund đều vô nghĩa khi không có order) và kết luận
`insufficient_evidence`, `case_status=needs_investigation`, confidence 0.25, 0 tiền hoàn, trích
chính ref `found=false` làm bằng chứng. Không dùng `unsupported_claim` vì không có dữ liệu nào
**mâu thuẫn** với lời khách — chỉ có sự thiếu dữ liệu hoàn toàn; và không hoàn tiền theo lời khách
vì không có evidence nào chứng minh đã có capture.

### 3.2 Một case có `data_conflicts`: `L3A_MOCK_021`

Lời khách: "Order be8e8221… arrived 22 days late." Order-agent thấy `order.order_delivered_customer_date
= 2018-01-08 17:35:24`, shipment-agent thấy `shipment.delivered_at = 2018-01-09 19:35:24` — hai nguồn
lệch nhau. Coordinator giao policy-agent gọi `get_policy(topic="data_sources")`, luật trả về:
*"Carrier tracking (shipment) is authoritative over the order record"* → chọn nguồn shipment, ghi
`data_conflicts = {field: delivered_at, sources: [order, shipment], selected_source: shipment,
resolution_code: CARRIER_TRACKING_AUTHORITATIVE}`. Với ngày giao 2018-01-09 (nguồn chuẩn) so với
`order_estimated_delivery_date = 2017-12-18`: trễ 22 ngày theo ngày lịch — trùng đúng số ngày khách
nói. Policy `late_delivery` yêu cầu hoàn tổng `freight_value` (14,10 BRL) và xác định trách nhiệm
theo mốc bàn giao: `handed_to_carrier_at = 2017-11-29 18:59` sớm hơn `shipping_limit_date` muộn nhất
của item → seller đúng hạn, lỗi thuộc **hãng vận chuyển** (`logistics_provider`, `carrier_loggi`) →
`late_delivery_logistics`, confidence 0.9, hoàn 14,10 BRL. Trong case này kết luận "trễ" đúng cả khi
dùng nguồn order (01-08 vẫn sau 12-18), nhưng nguồn shipment mới cho đúng số ngày trễ mà chính sách
bồi thường dựa vào.

### 3.3 Một case bạn làm sai hoặc không chắc: `L3A_MOCK_004` (`refund_pending`)

Lời khách: "My order cdcdab9c… was canceled and I still haven't received my refund." Refund-agent
thấy một refund `status=pending`, `requested_at=2017-09-17`, `expected_by=2017-10-02` (15 ngày theo
`refund_sla`), amount 276,48 BRL. Tôi kết luận `refund_pending`, hoàn 0 BRL,
`resolution_actions=[INFORM_EXPECTED_REFUND_DATE]`, `case_status=action_required`, confidence 0.85.

Điểm không chắc: policy `refund_sla` nói *"No new refund; inform the customer of the expected date."*
Tôi hiểu "inform" là một hành động nên chọn `action_required` với 0 tiền hoàn; cách hiểu khác là
"no new refund" = không có gì phải làm ngoài truyền thông → `no_action`. Nếu scorer chờ `no_action`
thì cả `case_status` và `resolution_actions` của tôi sai ở 9 case `refund_pending`, và `confidence`
0.85 cũng nên thấp đi. Để phân định, tôi sẽ đối chiếu invariant của scorer ở phần consistency
("status/refund/action") — hiện tại bộ bất biến của tôi tự nhất quán (no_action ⇒ 0 tiền hoàn,
action_required ⇒ có hành động), nhưng kỳ vọng phía đáp án thì phải chờ feedback của scorer/coach
xác nhận.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, một hệ quả cụ thể cho kết luận của tôi:

1. **Dữ liệu** (đơn hàng/thanh toán Olist thật 2016–2018 + refund, trừ tiền trùng, thu thừa sinh
   tự động): các tình huống refund/duplicate/mismatch không tồn tại trong vận hành thật của Olist
   mà được sinh có chủ đích, mỗi loại đúng ~9–10 case — kết luận "9 case duplicate_charge" phản ánh
   thiết kế bộ case, không phản ánh tần suất lỗi thực của một sàn; số tiền hoàn 14,10–517,64 BRL
   chỉ có ý nghĩa trong thế giới dữ liệu này.
2. **Lời khiếu nại** (sinh từ mẫu câu tiếng Anh): lời khách luôn có từ khóa nhận dạng rõ
   ("twice", "late", "out of stock"), nên hệ số loại vấn đề từ message gần như không bao giờ bị
   nhiễu; một hệ thống thật với tin nhắn đa ngôn ngữ, mơ hồ, phóng đại sẽ khiến việc tách
   `valid_split_payment` khỏi `duplicate_charge` chỉ dựa vào dữ liệu (tổng capture vs tiền hàng) —
   đúng như tôi đã làm — nhưng việc hiểu claim để điền `claim_assessments` sẽ khó hơn nhiều.
3. **Evidence Gateway** (MCP server local, lỗi tiêm theo `--fault-rate`): lỗi 503/timeout xuất hiện
   đều đặn theo xác suất và retry luôn thành công sau vài trăm ms backoff — trong hệ thống nhiều
   dịch vụ thật, lỗi có thể kéo dài (outage hàng phút) khi đó 3 attempt là không đủ và tỷ lệ
   `insufficient_evidence` sẽ cao hơn hẳn mức 4/100 case tôi đo ở `fault=0.2`; kết luận về độ bền
   chỉ áp dụng cho chế độ lỗi ngắn, ngẫu nhiên.
4. **Cách chấm** (scorer so với đáp án của bộ case): điểm "đúng nghiệp vụ" đo mức khớp với đáp án
   cố định của 100 case, ví dụ lựa chọn `case_status` cho `refund_pending` (mục 3.3) đúng hay sai
   được quyết định bởi quy ước của người làm đáp án chứ không phải bởi đúng sai thực tế; hai hệ
   thống CSKH khác nhau, cả hai hợp lý, vẫn có thể chênh nhau điểm ở những case ranh giới như vậy.

## 5. Ghi nhận hỗ trợ

- **AI:** tôi dùng trợ lý AI (Mistral Vibe) khi làm bài: khảo sát dữ liệu 100 case qua MCP, viết và
  sửa `src/student_agent/workflow.py` (kiến trúc multi-agent, luật nghiệp vụ, verifier), điền
  `ARCHITECTURE.md`, tính toán và so đối chiếu dự đoán thí nghiệm với số đo trong `results/runs.csv`. Tôi đã đọc lại, chạy `day24 run` / `day24 validate` /
  `day24 verify` để kiểm chứng từng phần và hiểu được từng quyết định trong code.
- **Tài liệu:** README.md, docs/GUIDE.md, docs/mock-server.md, docs/resilience.md,
  contracts/schemas/ của bài lab; dữ liệu Olist từ Kaggle theo NOTICE.md.
- **Người:** chưa trao đổi với ai khác về lời giải; code, số đo và báo cáo là của riêng tôi.

## 6. Bonus

Tôi làm cả hai phần bonus trong `advanced/` (chi tiết chạy lặp lại trong `advanced/README.md`).

### 6.1 Bonus 1 — `advanced/case_review/` — MCP Apps: màn hình duyệt case

Server MCP có extension Apps: tool `review_case` gắn UI resource `ui://case-review/review.html`,
cùng `flag_case` (chỉ UI gọi được qua `_meta.ui.visibility=["app"]`), `list_cases`, `list_flagged`.
Server chỉ đọc `outputs/` và `traces/`; duy nhất flag ghi `review/flags.jsonl` (idempotent theo cặp
`case_id, reason_code`, ngoài vùng outputs/traces nên không đụng evidence).

Trang host demo (`/host`, mô phỏng chat/IDE hỗ trợ MCP Apps) bắt tay
`ui/initialize → initialized` với iframe, đẩy `tool-input` / `tool-result` vào view, và ủy quyền
mọi `tools/call` của view sang MCP server qua HTTP. View tự phát hiện evidence ref không được
consumer nào nhận (nhãn **UNLINKED**).

![Case review L3A_MOCK_001](assets/case_review_L3A_MOCK_001.png)

Case L3A_MOCK_021 — thấy xung đột nguồn `delivered_at` và bên chịu trách nhiệm logistics_provider:

![Case review L3A_MOCK_021](assets/case_review_L3A_MOCK_021.png)

Case L3A_MOCK_004 (refund_pending, đề xuất hoàn 0 BRL):

![Case review L3A_MOCK_004](assets/case_review_L3A_MOCK_004.png)

Chạy demo và test:

```bash
./.venv/bin/python -m advanced.case_review.server --port 8012
# mở http://127.0.0.1:8012/host?case=L3A_MOCK_001
./.venv/bin/python -m pytest advanced/case_review -q   # 7 passed
```

7 test in-process kiểm tra: meta/visibility của `flag_case`, MIME resource UI, phát hiện ref
UNLINKED, chặn path traversal (`../secrets`), flag idempotent, từ chối `reason_code` sai,
`list_cases` đủ 100 case.

### 6.2 Bonus 2 — `advanced/ag_ui_timeline/` — AG-UI: timeline điều tra trực tiếp

Gateway quan sát (`ObservingGateway` bọc `ResilientGateway`, không sửa `solve_case`) phát sự kiện
AG-UI theo chuẩn: `RUN_STARTED` → `STATE_SNAPSHOT` → cặp `TOOL_CALL_START/ARGS/END/RESULT` cho từng
lần gọi Evidence Gateway → `STEP_STARTED/FINISHED` theo agent (target của `task_assigned`, actor
của `handoff`) → `STATE_DELTA` (JSON Patch thêm vào `/timeline/-`) → `case_finalized` → `RUN_FINISHED`.
Solver lỗi thì `RUN_ERROR` và không gửi gì sau đó. Trang `index.html` parse SSE và áp JSON Patch;
chat hỏi–đáp theo `output` của case (cùng `threadId`).

![AG-UI timeline L3A_MOCK_004](assets/ag_ui_L3A_MOCK_004.png)

Chạy demo và test:

```bash
./.venv/bin/day24 mock-server            # terminal 1 (Evidence Gateway)
./.venv/bin/python -m advanced.ag_ui_timeline.server --port 8013   # terminal 2
# mở http://127.0.0.1:8013/?case=L3A_MOCK_004 (tham số ?case= tự chạy)
./.venv/bin/python -m pytest advanced/ag_ui_timeline -q  # 4 passed
```

4 test kiểm tra: thứ tự event (START→ARGS→END→RESULT đúng từng `toolCallId`, cặp STEP, đúng 1
message text), replay `STATE_SNAPSHOT`+`STATE_DELTA` ra `status=done` kèm `output.case_id`, chat
trả lời được từ `output`, và solver lỗi → `RUN_ERROR`.
