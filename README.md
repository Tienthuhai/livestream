# Vietnamese Livestream Comment-to-Order AI Prototype

Hệ thống nguyên mẫu AI hỗ trợ đọc luồng comment livestream bán hàng tiếng Việt, phân loại ý định, trích xuất thực thể (NER), ghép thuộc tính theo ngữ cảnh POS tag, khớp danh mục sản phẩm và quản lý đơn hàng nháp theo quy trình **người bán xác nhận (Seller-in-the-loop)**.

---

## 1. Tính năng chính

- **Chuẩn hóa & Tách từ tiếng Việt (`app/nlp/normalizer.py`, `app/nlp/segmenter.py`):**
  - Chuẩn hóa Unicode NFC, bảo toàn chính xác chỉ số ký tự `(start, end)` trên comment gốc.
  - Chuẩn hóa viết tắt mạng xã hội (`c -> chị`, `e -> em`, `sz -> size`, `vs -> với`, `q7 -> quận 7`, `ko -> không`) và phục hồi comment không dấu (`ao den m 2 cai`).
  - Tích hợp `underthesea` (`word_tokenize`, `pos_tag`) với cơ chế căn chỉnh token xác định (deterministic alignment).
- **Mô hình NLP tự huấn luyện (`app/nlp/intent.py`, `app/nlp/ner.py`):**
  - Phân loại 5 ý định (`DAT_HANG`, `SUA_DON`, `HUY_DON`, `HOI_THONG_TIN`, `KHAC`) bằng TF-IDF (word + char_wb) + LogisticRegression.
  - Trích xuất 7 nhãn thực thể BIO (`SP`, `MA`, `MAU`, `SIZE`, `SL`, `SDT`, `DIA_CHI`) bằng **CRF (`sklearn-crfsuite`)** tự huấn luyện, hỗ trợ bật/tắt đặc trưng POS tag (`use_pos_features`) để thực nghiệm ablation và kết hợp post-fusion (regex SĐT/mã SKU + giải nhập nhằng số lượng vs. size số).
- **Ghép thuộc tính & Khớp danh mục (`app/nlp/linker.py`, `app/nlp/catalog.py`):**
  - Tách mệnh đề đa sản phẩm (`1 áo M 2 quần L`), xử lý phủ định/sửa đơn (`không lấy áo đen nữa, lấy trắng`).
  - Khớp danh mục `data/catalog.csv` qua `rapidfuzz`; chỉ điền `ma` khi xác định duy nhất 1 SKU.
- **Tính năng nâng cao & Quản lý Đơn hàng (`app/services/order_manager.py`):**
  - **Gộp nhiều comment theo `user_id`:** Comment bổ sung SĐT/địa chỉ/thuộc tính tự động ghép vào đơn đang chờ (`pending_sessions`).
  - **Sửa đơn (`SUA_DON`), Hủy đơn (`HUY_DON`), Phát hiện đơn trùng:** Chỉ thao tác trên đơn `DRAFT`/pending; bảo toàn tuyệt đối đơn đã `CONFIRMED`.
  - **Xử lý tốt comment không dấu.**
- **Giao diện Web cho Người bán (`FastAPI` + `HTML/CSS/JS`):**
  - Phát luồng comment từ `data/comments_demo.csv`, thử nghiệm comment thời gian thực, xem trực quan thực thể NER, JSON đầu ra chuẩn 8 trường, bảng so sánh POS ablation và hàng đợi duyệt đơn (`Edit` / `Confirm` / `Cancel`).

---

## 2. Yêu cầu Môi trường & Cài đặt

Dự án sử dụng **Python 3.12** và **`uv`**.

```bash
# 1. Tạo môi trường ảo Python 3.12 và cài đặt toàn bộ thư viện
uv venv --python 3.12
uv sync --all-extras
```

### Các lệnh vận hành chuẩn

```bash
# 2. Huấn luyện mô hình Intent + CRF NER (có POS và không POS)
uv run python -m app.nlp.train

# 3. Đánh giá trên tập test độc lập & chạy thực nghiệm POS ablation
uv run python -m app.nlp.evaluate

# 4. Chạy bộ kiểm thử tự động
uv run pytest -v

# 5. Khởi động ứng dụng Web tại http://127.0.0.1:8000
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

---

## 3. Cấu trúc Dự án & Dữ liệu

```text
facebook_pipeline/
├── data/
│   ├── ANNOTATION_GUIDELINES.md   # Quy tắc gán nhãn & chuẩn dữ liệu
│   ├── catalog.csv                # 35 SKU sản phẩm mẫu (UTF-8 NFC)
│   ├── comments_demo.csv          # 50 comment mô phỏng livestream (bắt đầu từ c001)
│   ├── train.jsonl                # 658 comment huấn luyện có nhãn
│   ├── test.jsonl                 # 135 comment kiểm thử độc lập (disjoint templates)
│   └── iaa_50.jsonl               # 50 comment kiểm tra nhất quán gán nhãn kép
├── docs/
│   └── PROBLEM_ANALYSIS_AND_RESEARCH.md
├── app/                           # Mã nguồn NLP pipeline, OrderManager & FastAPI UI
├── tests/                         # Kiểm thử dữ liệu, pipeline, đánh giá & API
├── pyproject.toml
└── README.md
```

Chi tiết quy tắc gán nhãn và định dạng JSONL xem tại `data/ANNOTATION_GUIDELINES.md`.

---

## 4. Minh bạch Nguồn lực, Dữ liệu & Quyền riêng tư (R4)

- **Quyền riêng tư (No Scraping):** Dự án **không** thu thập/cào comment từ bất kỳ trang Facebook thực tế nào. Mọi comment, `user_id`, số điện thoại (`0900xxxxxx`, `0911xxxxxx`, `0988xxxxxx`) và địa chỉ giao hàng đều là dữ liệu giả lập tổng hợp.
- **Thư viện & Công cụ có sẵn:**
  - `underthesea`, `pyvi`: tách từ và gán nhãn từ loại (POS tagging) tiếng Việt.
  - `scikit-learn`: trích xuất đặc trưng TF-IDF và mô hình phân loại ý định (Logistic Regression).
  - `sklearn-crfsuite`: thư viện huấn luyện mô hình CRF cho bài toán nhận diện thực thể (NER).
  - `rapidfuzz`: so khớp chuỗi mờ với danh mục sản phẩm `catalog.csv`.
  - `fastapi`, `uvicorn`, `pydantic`, `httpx`, `pytest`: khung web API và kiểm thử.
- **Mã nguồn tự viết & Dữ liệu có hỗ trợ AI:**
  - Toàn bộ pipeline chuẩn hóa văn bản, căn chỉnh token bảo toàn offset NFC, trích xuất đặc trưng NER, bộ ghép thuộc tính theo POS/phủ định, bộ quản lý trạng thái đơn hàng theo `user_id` và giao diện người bán đều là mã nguồn xây dựng riêng cho dự án.
  - Các bộ dữ liệu `train.jsonl`, `test.jsonl`, `comments_demo.csv` và `iaa_50.jsonl` được tạo tổng hợp có sự hỗ trợ của AI kèm bộ kiểm tra tự động (offset NFC, tách biệt template train/test). Tập `iaa_50.jsonl` là kiểm tra nhất quán hai lượt mô phỏng (*simulated dual-pass consistency check*), được công bố rõ trong `data/ANNOTATION_GUIDELINES.md`.
- **Nguyên tắc Người bán quyết định:** Hệ thống chỉ tự động tạo đơn ở trạng thái `DRAFT` khi đủ thông tin; mọi chuyển đổi `DRAFT -> CONFIRMED` bắt buộc do người bán xác nhận thủ công trên giao diện hoặc API.
