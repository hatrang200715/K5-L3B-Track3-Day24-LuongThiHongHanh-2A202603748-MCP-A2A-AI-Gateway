# Báo cáo Day 24 · Track 3 · Luong Thi Hong Hanh · 2A202603748

Fork: https://github.com/hatrang200715/K5-L3B-Track3-Day24-LuongThiHongHanh-2A202603748-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit>

Tổng quan cơ chế đã cài (căn cứ để dự đoán): một lần chạy `fault=0` mất 615 request MCP (≈6,15
request/case: get_order, get_order_items, get_payments, get_shipment, get_refunds, get_policy 1–2
topic). Mọi agent gọi qua `ResilientGateway` bằng `try_call`: lỗi tạm thời được retry tối đa 3 lần
(exponential backoff + jitter); hết retry thì agent tự hạ cấp case thành `insufficient_evidence`
thay vì để CLI ghi fallback — vì vậy tôi dự đoán `fallback_cases = 0` ở cả ba điều kiện.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tạm thời nào để retry; không call nào thất bại. |
| `fault=0.05` | 30–40 | 0 | ≈5% của 615 request ≈ 30 call bị lỗi tạm thời, mỗi call sinh 1–2 retry; gần như tất cả thành công ở lần retry đầu (p một call cạn 3 retry ≈ 0.05⁴ ≈ 6×10⁻⁶ → kỳ vọng < 0,01 case). |
| `fault=0.2` | 130–160 | 0 | ≈20% của 615 ≈ 123 call lỗi; một phần bị lỗi lại ở lần retry 1 và 2 (0.2², 0.2³), nên tổng retry cao hơn số call lỗi lần đầu. Số call cạn kiệt retry: 615×0.2×0.2³ ≈ 1–2 case → hạ cấp thành `needs_investigation`, không phải fallback của CLI. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

1. **Dữ liệu** (đơn hàng/thanh toán Olist thật 2016–2018 + refund, trừ trùng, thu thừa sinh tự
   động): <điền hệ quả>
2. **Lời khiếu nại** (sinh từ mẫu câu tiếng Anh): <điền hệ quả>
3. **Evidence Gateway** (MCP server local, lỗi tiêm theo `--fault-rate`): <điền hệ quả>
4. **Cách chấm** (scorer so với đáp án bộ case): <điền hệ quả>

## 5. Ghi nhận hỗ trợ

<điền>
