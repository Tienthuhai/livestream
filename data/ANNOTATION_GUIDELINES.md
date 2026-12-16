# Quy tắc Gán nhãn & Chuẩn bị Dữ liệu (Annotation Guidelines)

Tài liệu này quy định chuẩn gán nhãn ý định (Intent) và thực thể có tên (BIO NER) cho bài toán **Vietnamese Livestream Comment-to-Order AI Prototype**, bám sát đặc tả `Đề tài Hackathon NLP Chốt đơn AI.pdf` và `SPEC.md`.

---

## 1. Quy chuẩn Mã hóa & Vị trí Ký tự (Unicode NFC)

- Toàn bộ dữ liệu văn bản (`catalog.csv`, `comments_demo.csv`, `train.jsonl`, `test.jsonl`, `iaa_50.jsonl`) được chuẩn hóa **Unicode NFC** (`unicodedata.normalize("NFC", text)`).
- Mọi thực thể có dạng:
  ```json
  {"nhan": "<LABEL>", "text": "<substring>", "start": 11, "end": 12}
  ```
- `start` và `end` là vị trí ký tự 0-indexed trên chuỗi gốc sau khi chuẩn hóa NFC, thỏa mãn bất biến:
  ```python
  unicodedata.normalize("NFC", text)[start:end] == entity["text"]
  ```
- Các thực thể trong cùng một comment không được phép chồng lấn (`prev_end <= next_start`).

---

## 2. Bộ nhãn Ý định (5 Intent Classes)

| Nhãn | Ý nghĩa | Quy tắc `expected_items` & Đơn hàng | Ví dụ |
|---|---|---|---|
| `DAT_HANG` | Người xem muốn đặt mua sản phẩm mới | Trích xuất danh sách `expected_items`. Đủ thông tin mới tạo đơn `DRAFT`; thiếu thì liệt kê vào `thieu`. | `"chốt e 1 váy đỏ size S"` |
| `SUA_DON` | Người xem sửa, đổi hoặc phủ định thuộc tính/sản phẩm của đơn vừa đặt | Trích xuất item thay thế/delta (`san_pham` có thể `null` nếu không nhắc lại tên SP, `so_luong` mặc định `1`). Chỉ sửa đơn `DRAFT`/pending, **không** sửa đơn `CONFIRMED`. | `"đổi sang size L nha"`, `"không lấy áo đen nữa, lấy trắng"` |
| `HUY_DON` | Người xem yêu cầu hủy đơn đã đặt | `expected_items: []`, `thieu: []`. Hủy đơn `DRAFT`/pending gần nhất, **không** hủy đơn `CONFIRMED`. | `"cho c hủy đơn nãy"` |
| `HOI_THONG_TIN` | Hỏi giá, size, màu, chất liệu, tồn kho, phí ship | `expected_items: []`, `thieu: []`. **Không** tạo đơn. Vẫn gán nhãn thực thể bình thường. | `"áo này còn size M không"` |
| `KHAC` | Trò chuyện, chào hỏi, khen ngợi, tương tác ngoài đơn hàng | `expected_items: []`, `thieu: []`. **Không** tạo đơn. | `"shop dễ thương quá"` |

> **Lưu ý gộp nhiều comment cùng `user_id`:** Các comment chỉ chứa SĐT/địa chỉ bổ sung (ví dụ `"0900112233 18 Lê Văn Sỹ, Q3"`) được gán thực thể `SDT`/`DIA_CHI` đầy đủ; khi xử lý luồng livestream theo `user_id`, thông tin này tự động gộp vào phiên đặt hàng đang chờ (`pending_sessions[user_id]`).

---

## 3. Bộ nhãn Thực thể (7 Entity Labels — Chuẩn BIO)

Hệ thống sử dụng 15 nhãn BIO (`O` và `B-<LABEL>`, `I-<LABEL>` cho 7 loại thực thể):

| Nhãn | Nội dung | Ví dụ | Quy tắc ranh giới & phân biệt |
|---|---|---|---|
| `SP` | Tên sản phẩm | `áo thun`, `quần jean`, `váy hoa nhí` | Giữ nguyên cụm danh từ sản phẩm (không gộp số lượng, màu, size vào `SP`). |
| `MA` | Mã sản phẩm (SKU) | `AT01`, `A12`, `B05` | Mã định danh sản phẩm theo catalog. Phân biệt với size (`M`, `L`, `XL`). |
| `MAU` | Màu sắc | `đen`, `be`, `xanh nhạt`, `xanh đậm` | Tính từ chỉ màu sắc (kể cả không dấu như `den`, `trang`, `reu`). |
| `SIZE` | Kích cỡ | `M`, `XL`, `freesize`, `29`, `38` | **Quan trọng:** Số đứng sau `size`/`sz`/`cỡ`/`số` (ví dụ `size 29`, `cỡ 38`) luôn gán `SIZE`, **không** gán `SL`. |
| `SL` | Số lượng | `2`, `1`, `một`, `hai`, `ba` | Số đếm đứng trước sản phẩm hoặc từ chỉ số lượng (`2 cái`). Mặc định `so_luong = 1` nếu không nêu. |
| `SDT` | Số điện thoại | `0900000000`, `0911222333` | Chuỗi 10–11 chữ số bắt đầu bằng `0`. |
| `DIA_CHI` | Địa chỉ giao hàng | `q7`, `12 Lê Lợi, Q1`, `Bình Thạnh` | Bao gồm số nhà, tên đường, phường/quận/huyện. Trong `expected_dia_chi`, viết tắt quận như `q7` được chuẩn hóa thành `Quận 7`. |

### Quy tắc Khớp Danh mục (`ma` trong `expected_items`)
- Trường `ma` chỉ được điền khi sản phẩm (kèm `mau`/`size` nếu có, hoặc mã `MA` tường minh) khớp **duy nhất 1 dòng** trong `data/catalog.csv`.
- Nếu có `>= 2` SKU phù hợp (ví dụ `"áo thun đen sz M"` khớp cả `AT01` *áo thun cổ tròn* và `AT02` *áo thun polo*; `"quần jean L"` khớp cả `QJ01` và `QJ02`), trường `ma` **bắt buộc để `null`**.

### Quy tắc Xử lý Phủ định & Không dấu
- Với câu phủ định/thay thế (ví dụ `"không lấy áo đen nữa, lấy trắng"`), tất cả thực thể xuất hiện trong câu (`áo`, `đen`, `trắng`) vẫn được gán nhãn ở bước `entities`, còn ở bước `expected_items`, phần nằm trong phạm vi phủ định (`không lấy ... nữa`, `bỏ ...`) bị loại bỏ và chỉ giữ phần thay thế (`mau: "trắng"`).
- Với câu không dấu (ví dụ `"ao den m 2 cai"`), `entities` lưu đúng chuỗi gốc (`"ao"`, `"den"`, `"m"`, `"2"`), còn `expected_items` chuẩn hóa về tiếng Việt có dấu chuẩn (`san_pham: "áo"`, `mau: "đen"`, `size: "M"`, `so_luong: 2`).

---

## 4. Cấu trúc các Tập Dữ liệu & Tách biệt Train/Test

1. **`data/catalog.csv`** (35 SKU): Danh mục sản phẩm thời trang & phụ kiện (áo thun, quần jean, váy, đầm, sơ mi, áo khoác, quần tây, quần short, túi, giày, mũ, mã đơn chữ-số như `A12`, `B05`, `K08`), đảm bảo có `>= 2` SKU `áo thun đen M` và `>= 2` SKU `quần jean L`.
2. **`data/comments_demo.csv`** (50 comments, `c001`–`c050`): Luồng livestream mô phỏng theo thứ tự thời gian, dòng đầu `c001` giữ nguyên ví dụ chuẩn của đề bài.
3. **`data/train.jsonl`** (658 comments): Tập huấn luyện đa dạng phủ đủ 5 ý định, 7 loại thực thể và 6 nhóm ca (`standard`, `inquiry`, `negation_edit`, `diacritic_less`, `multi_product`, `ambiguous_number`).
4. **`data/test.jsonl`** (135 comments): Tập kiểm thử độc lập (held-out), **tách rời hoàn toàn** khỏi `train.jsonl` cả về nội dung lẫn bộ khung câu (template) để tránh rò rỉ dữ liệu, gồm `>= 20` mẫu cho mỗi nhóm ca khó (`inquiry`, `negation_edit`, `diacritic_less`, `multi_product`, `ambiguous_number`) và 35 mẫu `standard`.
5. **`data/iaa_50.jsonl`** (50 comments): Tập đánh giá độ nhất quán gán nhãn kép (`annotator_a`, `annotator_b`).

---

## 5. Minh bạch Dữ liệu & Quyền riêng tư (R4)

- **Không thu thập trái phép (Zero Scraping):** Hệ thống không cào dữ liệu từ bất kỳ trang Facebook hay người dùng thực tế nào.
- **Dữ liệu giả lập 100%:** Toàn bộ tên người dùng (`u01`, `u_tr_01`, ...), số điện thoại giả (`0900xxxxxx`, `0911xxxxxx`, `0988xxxxxx`), địa chỉ và nội dung bình luận đều là dữ liệu tổng hợp phục vụ mục đích nghiên cứu/thử nghiệm.
- **Công bố minh bạch về AI & IAA:** Các tập dữ liệu `train.jsonl`, `test.jsonl`, `comments_demo.csv` và `iaa_50.jsonl` được sinh tổng hợp có hỗ trợ của AI theo đúng quy tắc kiểm chứng chương trình (programmatic NFC offset & template isolation verification). Tập `iaa_50.jsonl` là kiểm tra nhất quán hai lượt mô phỏng (**simulated dual-pass annotation check** giữa `annotator_a` và `annotator_b`) nhằm kiểm chứng độ rõ ràng của bộ quy tắc gán nhãn, không phải hai người gán nhãn độc lập ngoài đời thực.
