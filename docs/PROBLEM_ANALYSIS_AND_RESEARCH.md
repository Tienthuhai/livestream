# Problem Analysis & Industry Research: Vietnamese Livestream Comment-to-Order AI Pipeline

**Project**: Vietnamese Livestream Comment-to-Order AI Prototype (`facebook_pipeline`)  
**Reference Specification**: `/home/tien/course/NLP/Practice/Đề tài Hackathon NLP Chốt đơn AI.pdf`  
**Technical Specification**: `SPEC.md` (Requirements R1–R4)  

---

## 1. Executive Summary

Vietnamese social-commerce livestreaming relies heavily on high-velocity customer interactions in Facebook Live comment streams. Sellers routinely receive hundreds of noisy, colloquial, abbreviated, and unaccented Vietnamese comments per session while simultaneously presenting products on camera. Manual transcription leads to missed orders, incorrect item variants (color, size, quantity), and delayed fulfillment.

This document presents:
1. A detailed **problem requirements analysis** derived from the 7-page hackathon specification (*Đề tài Hackathon NLP: Chốt đơn AI*), covering business pain points, mandatory requirements, chosen advanced capabilities, strict Unicode NFC output contracts, and evaluation criteria.
2. Research on **how Facebook (Meta) supports livestream commerce** via the Graph API, Live Video API (SSE & Webhooks), permissions, Private Replies, and the regulatory/App Review constraints that motivate CSV stream replay in prototypes.
3. Research on **how Vietnamese commercial SaaS platforms** (Pancake, HaraSocial/Haravan, Sapo, KiotViet) implement livestream order closing in production.
4. A comparative analysis of **academic and modern Vietnamese social-NLP techniques** (ViLexNorm, ViSoLex, VnCoreNLP, PhoNLP, Underthesea, CRF vs. PhoBERT/LLMs, and RapidFuzz vs. dense embeddings).
5. A concrete **architecture mapping** from industry and academic practices to our implemented prototype modules (`app/nlp/*`, `app/services/order_manager.py`, `app/api/routes.py`, `app/static/*`), alongside explicit **R4 Data Privacy & Transparency** disclosures.

---

## 2. Problem Requirements Analysis (Reference PDF Specification)

### 2.1 Business Context & Linguistic Challenges

During a Vietnamese Facebook Live sales broadcast, customers express purchase intent in free-form comments rather than structured checkout forms. Real-world livestream comments exhibit seven compounding NLP challenges:

1. **Social Abbreviations & Teencode**: Shoppers compress common words to type quickly on mobile keyboards—e.g., `c` (*chị*), `e` (*em*), `sz` (*size*), `sl` (*số lượng*), `vs` (*với*), `ko`/`k`/`kh` (*không*), `dc`/`đc` (*được*), `ib` (*inbox*), `bn` (*bao nhiêu*), `q7` (*Quận 7*), `hcm`/`sg` (*Hồ Chí Minh*).
2. **Missing Diacritics (Không dấu)**: Many users disable Vietnamese IME input or type rapidly without tone marks (e.g., `"ao den m 2 cai"` instead of `"áo đen M 2 cái"`), introducing lexical ambiguity (`quan` -> *quần* vs. *quận*; `do` -> *đỏ* vs. *đồ* vs. *do*).
3. **Multi-Product Clauses in a Single Comment**: Customers frequently bundle multiple items with distinct quantities, colors, and sizes in one message (e.g., `"c ơi lấy e 2 áo thun đen sz M vs 1 quần jean L, ship q7 nha 0900000000"` or `"1 áo M 2 quần L"`). Attribute attachment must isolate each clause so attributes do not leak across adjacent products.
4. **Negations, Corrections, and Cancellations**: Buyers change their mind mid-comment or in follow-up comments (`"không lấy áo đen nữa, lấy trắng"`, `"đổi sang size L nha"`, `"cho c hủy đơn nãy"`). Naïve keyword or entity matching falsely extracts negated items as active purchases.
5. **Ambiguous Numeric Tokens**: Numbers serve three distinct semantic roles depending on syntactic context: quantity (`2 áo`), numeric size (`size 29`, `quần jean 30`), or phone/street numbers (`0900000000`, `12/5 Lê Lợi`).
6. **Inquiries Mixed with Orders**: Questions about price, stock, or sizing (`"áo này còn size M không"`, `"cái này giá bn ạ"`) contain product, color, and size entities (`SP`, `MAU`, `SIZE`) without purchase intent and **must not** generate draft orders.
7. **Fragmented Multi-Comment Ordering**: Buyers often post product details first and send their phone number or address in a subsequent comment (`"0911222333 15 Nguyễn Trãi, Q1"`), requiring session state tracking per `user_id`.

### 2.2 Breakdown of the 8 Mandatory Requirements (PDF p. 1)

| # | Requirement (Reference PDF) | Engineering Interpretation in Prototype |
|---|---|---|
| **1** | Read comments sequentially from a CSV file, simulating a livestream | Stream `data/comments_demo.csv` (`comment_id,user_id,timestamp,content`) one event at a time via `/api/stream/next` and `/api/stream/run`, preserving chronological `user_id` session state. |
| **2** | Vietnamese text normalization and word segmentation | Offset-preserving Unicode NFC normalizer (`normalizer.py`) expanding abbreviations/diacritic-less phrases while retaining exact `(raw_start, raw_end)` mappings, followed by Vietnamese word segmentation & POS tagging (`segmenter.py`). |
| **3** | Classify intent of each comment | 5-class classifier (`DAT_HANG`, `SUA_DON`, `HUY_DON`, `HOI_THONG_TIN`, `KHAC`) trained on `data/train.jsonl` using word + char n-gram TF-IDF features (`intent.py`). |
| **4** | Extract entities using a self-trained NER model, optionally combined with regex and dictionaries | Self-trained BIO CRF (`sklearn-crfsuite`) predicting 7 entity types (`SP`, `MA`, `MAU`, `SIZE`, `SL`, `SDT`, `DIA_CHI` — 15 BIO tags), optionally fused with regex (`SDT`, `MA`) and cue guardrails (`ner.py`). |
| **5** | Link quantity, color, and size accurately to each product, then match against product catalog | Clause-level POS-assisted linker (`linker.py`) handling multi-item boundaries and negation scope, followed by `RapidFuzz` SKU matching (`catalog.py`) enforcing `ma = null` unless uniquely resolved. |
| **6** | Output strict JSON: create draft order if complete; list missing fields and suggest follow-up question if incomplete | Deterministic `PipelinePrediction` 8-key JSON output (`schemas.py`), computing `thieu` and generating a Vietnamese follow-up prompt when fields are missing. |
| **7** | Provide a UI for the seller to view, edit, and confirm orders | FastAPI + HTML/CSS/JS localhost workstation (`127.0.0.1:8000`) displaying livestream playback, NER span highlights, raw JSON, draft queue, edit modal, and explicit Confirm/Cancel controls (`DRAFT -> CONFIRMED`). |
| **8** | Compare results with and without POS-tag features | Quantitative ablation on held-out `data/test.jsonl` across `no_pos`, `with_pos`, and `hybrid_with_pos`, reporting both span-level NER F1 and exact end-to-end order match rate (`evaluate.py`). |

### 2.3 Selected Advanced Capabilities (PDF p. 2)

The specification requires implementing at least one advanced capability. Our prototype implements **two** integrated advanced capabilities end-to-end:

1. **Multi-Comment Session Merging, Order Edits (`SUA_DON`), Cancellations (`HUY_DON`), and Duplicate Detection**:
   - Incomplete `DAT_HANG` comments buffer into `pending_sessions[user_id]`. Follow-up comments from the same `user_id` carrying slot entities (`SDT`, `DIA_CHI`, `MAU`, `SIZE`, `SL`, `SP`, `MA`) merge into the pending buffer—even if the standalone follow-up is classified as `KHAC` (e.g., `"màu đen nhé"` or `"0911222333 15 Nguyễn Trãi, Q1"`), promoting to a `DRAFT` order once `thieu == []`.
   - `SUA_DON` modifies only the user's latest `DRAFT` or `pending` session (selecting the target item by `san_pham` or negated attribute first) and records an edit history event.
   - `HUY_DON` cancels the user's latest `DRAFT` or clears `pending_sessions[user_id]`.
   - **Confirmed Order Immutability**: Both `SUA_DON` and `HUY_DON` strictly refuse to mutate already-`CONFIRMED` orders, returning an explicit warning (`NO_DRAFT_TO_MODIFY` / `NO_DRAFT_TO_CANCEL`).
   - **Duplicate Detection**: Compares new/merged order items against all non-`CANCELLED` (`DRAFT` and `CONFIRMED`) orders for the same `user_id` and surfaces `duplicate_warning = True` when identical normalized `(san_pham, mau, size, so_luong)` tuples occur.
2. **Diacritic-Less Comment Handling**:
   - Integrated across normalization (context-guarded accent restoration), intent classification (dual normalized + accent-stripped TF-IDF features), CRF NER (accent-stripped token features), and catalog matching (`RapidFuzz` on accent-stripped strings).

### 2.4 Strict Output JSON Schema & Evaluation Criteria

#### Exact 8-Key Core Schema (PDF pp. 3–4)
Every comment processed by the core NLP pipeline must emit strictly these 8 keys in `PipelinePrediction.to_spec_dict()`:

```json
{
  "comment_id": "c001",
  "user_id": "u01",
  "intent": "DAT_HANG",
  "entities": [
    {"nhan": "SL", "text": "2", "start": 11, "end": 12},
    {"nhan": "SP", "text": "áo thun", "start": 13, "end": 20},
    {"nhan": "MAU", "text": "đen", "start": 21, "end": 24},
    {"nhan": "SIZE", "text": "M", "start": 28, "end": 29},
    {"nhan": "SL", "text": "1", "start": 33, "end": 34},
    {"nhan": "SP", "text": "quần jean", "start": 35, "end": 44},
    {"nhan": "SIZE", "text": "L", "start": 45, "end": 46},
    {"nhan": "DIA_CHI", "text": "q7", "start": 53, "end": 55},
    {"nhan": "SDT", "text": "0900000000", "start": 60, "end": 70}
  ],
  "items": [
    {"san_pham": "áo thun", "ma": null, "mau": "đen", "size": "M", "so_luong": 2},
    {"san_pham": "quần jean", "ma": null, "mau": null, "size": "L", "so_luong": 1}
  ],
  "sdt": "0900000000",
  "dia_chi": "Quận 7",
  "thieu": ["items[1].mau", "dia_chi_chi_tiet"]
}
```

Key schema invariants:
- **Unicode NFC Offsets**: All `[start, end)` indices are 0-indexed character offsets on `unicodedata.normalize("NFC", raw_text)` such that `raw_nfc[start:end] == entity["text"]`.
- **Catalog SKU Uniqueness (`ma: null` Contract)**: `ma` is populated *only* when the item resolves uniquely to **exactly one** SKU row in `data/catalog.csv`. When zero or `>= 2` SKUs match (e.g., multiple `"áo thun"` SKUs in `đen`/`M` or multiple `"quần jean"` SKUs in `L`), `ma` must remain `null`.
- **Default Quantity**: `so_luong` defaults to `1` whenever `SL` is omitted.
- **Deterministic `thieu` Rules**:
  - `HOI_THONG_TIN`, `KHAC`, `HUY_DON`: `items: []`, `thieu: []` (entities are still extracted unconditionally for evaluation and slot merging).
  - `SUA_DON`: extracts replacement/delta `items` (allowing `san_pham: null` for attribute-only edits like `"đổi sang size L nha"`), `thieu: []`.
  - `DAT_HANG`: checks non-empty `items`, per-item `mau`/`size`, `sdt`, `dia_chi`, and whether `dia_chi` contains street/house-number detail (emitting `"dia_chi_chi_tiet"` when only district/ward/city is provided).

#### Evaluation Rubric & Hard-Case Categories (PDF pp. 6–7)
The hackathon rubric (100 points total) weights:
- **Exact End-to-End Order Match Rate (15 pts)** on held-out test comments (requiring exact match across `intent`, canonicalized `sdt`, canonicalized `dia_chi`, and every item's `san_pham`, `mau`, `size`, and `so_luong`).
- **Span-Level NER F1 (10 pts)** requiring exact match on both character boundaries `(start, end)` and entity label `nhan`.
- **Intent Classification Macro-F1 (10 pts)** across all 5 classes.
- **End-to-End Application (25 pts)** satisfying all 8 mandatory requirements without runtime errors.
- **Data Consistency, POS Ablation & Error Analysis (20 pts)** including dual-annotated IAA (`iaa_50.jsonl`), POS ablation comparison, and analysis of the 5 required hard-case categories:
  1. `inquiry` (`"áo này còn size M không"` -> `HOI_THONG_TIN`, no order)
  2. `negation_edit` (`"không lấy áo đen nữa, lấy trắng"` -> `SUA_DON`, color white)
  3. `diacritic_less` (`"ao den m 2 cai"` -> 2 items, black, size M)
  4. `multi_product` (`"1 áo M 2 quần L"` -> 2 items without size cross-contamination)
  5. `ambiguous_number` (`"lấy 2 cái size 29"` -> `so_luong=2`, `size="29"`)
- **Advanced Capabilities (10 pts)** and **Presentation & Q&A (10 pts)**.

---

## 3. How Facebook / Meta Supports Livestream Commerce in Practice

In production, social-commerce integrations connect to Facebook Pages via the **Meta Graph API** and **Live Video API**.

### 3.1 Comment Ingestion Mechanisms: Polling, SSE, and Webhooks

Meta exposes three primary mechanisms to ingest comments on a Page's live broadcast:

1. **Graph API Polling (`GET /{live-video-id}/comments`)**:
   - Periodically polls the edge for comments on an active live video.
   - Simple to prototype, but vulnerable to Graph API rate-limit exhaustion during high-traffic broadcasts and introduces polling latency.
2. **Server-Sent Events Streaming (`GET https://streaming-graph.facebook.com/{live-video-id}/live_comments`)**:
   - Meta provides a dedicated streaming host (`streaming-graph.facebook.com`) pushing live comment JSON payloads over HTTP **Server-Sent Events (SSE)** using a Page Access Token.
   - Avoids repetitive polling overhead, though Meta applies automated quality/velocity filtering when comment rates spike intensely, meaning ultra-high-volume streams may drop low-ranked comments on the SSE feed.
3. **Page Webhooks (`feed` / `live_videos` / `live_comments`)**:
   - Production SaaS backends subscribe a verified HTTPS webhook endpoint to the Page object (`pages_manage_metadata` + `feed` / `live_comments` fields).
   - Meta pushes real-time `POST` payloads containing `comment_id`, `post_id`, `from` (`id`, `name`), `message`, and `created_time` whenever a comment is added or edited (`verb: "add" | "edited"`).

### 3.2 Required Meta Permissions & Private Replies Workflow

Operating an automated comment-to-order integration requires specific OAuth scopes tied to a **Page Access Token**:
- **`pages_read_engagement`** (often paired with `pages_show_list` and `pages_read_user_content`): Required to read live video objects, posts, and user comments on managed Pages.
- **`pages_manage_metadata`**: Required to subscribe the Page to real-time Webhooks and configure Messenger profile/page settings.
- **`pages_messaging`**: Required to send Messenger replies via `POST /{page-id}/messages`, including **Private Replies**—a Meta API capability that lets a Page send a single direct Messenger message in response to a specific `comment_id` (within 7 days of the comment). Once the customer replies in Messenger, standard 24-hour messaging window rules apply.
- **Comment Moderation (`POST /{comment-id}` with `is_hidden=true`)**: Used by production tools immediately after detecting a phone number or address to hide sensitive PII from public view and prevent competitors from poaching the customer.

### 3.3 Practical, Privacy & Regulatory Constraints (Why Prototypes Replay CSV)

As noted in the reference specification (PDF p. 5), connecting a custom app to live Facebook Page traffic faces substantial non-technical barriers:
- **Meta App Review**: Permissions such as `pages_read_engagement`, `pages_manage_metadata`, and `pages_messaging` cannot leave Development Mode without formal App Review, including screencast walkthroughs demonstrating end-to-end comment-to-Messenger execution and reviewer test credentials.
- **Business Verification**: Meta typically requires verified legal business entity documentation (business license, utility/tax records) in Meta Business Suite before granting production access to Page/Messenger data at scale.
- **User Privacy & Scoped IDs**: Meta restricts user identifiers to App-Scoped User IDs (`ASID`) / Page-Scoped IDs (`PSID`) and prohibits unauthorized scraping of third-party pages.
- **Rate Limits & Reproducibility**: Streaming live third-party pages is non-deterministic and violates privacy policies. Consequently, hackathon and research prototypes replay deterministic, synthetic/authorized CSV event logs (`data/comments_demo.csv`) that mirror Meta Webhook/SSE comment records (`comment_id`, `user_id`, `timestamp`, `content`) while keeping the ingestion interface swappable for a live Webhook/SSE adapter later.

---

## 4. How Vietnamese Industry Systems Implement Livestream Order Closing

Vietnam's social-commerce ecosystem is anchored by specialized omnichannel SaaS platforms—most notably **Pancake (Pancake POS / Vpage / Botcake)**, **Haravan (HaraSocial)**, **Sapo (Sapo Social / Go)**, and **KiotViet (Facebook POS / Kiot Online)**.

### 4.1 Platform Capabilities & Market Roles

| Platform | Primary Strength | Core Livestream Order-Closing Mechanics |
|---|---|---|
| **Pancake (POS / Vpage / Botcake)** | High-speed Facebook/TikTok livestream operations & chatbot automation | Rapid SKU keyword matching per live session, automated comment hiding (`is_hidden`), Messenger confirmation via Botcake, multi-comment merging, and live-specific pricing rules. |
| **HaraSocial (Haravan)** | Omnichannel retail & structured Messenger/cart workflows | Flexible auto-order rules (keyword syntax + manual click-to-order), automatic Messenger webview/checkout forms for missing phone/address, inventory sync, and shipping carrier integration. |
| **Sapo (Sapo Social / Go)** | SME retail & unified POS/e-commerce inventory | Campaign-scoped variant keyword dictionaries (color/size), phone regex extraction, draft order creation, and stock deduction per live session. |
| **KiotViet (Facebook POS)** | Accounting, multi-branch inventory & receipt printing | Automatic thermal ticket printing for matched livestream comments, phone number capture, and direct sync into KiotViet POS invoices/inventory. |

### 4.2 Five Production Engineering Patterns in Vietnamese Social Commerce

1. **Syntax-Driven Keyword Triggers (`Mã + SĐT`)**:
   - Commercial systems prompt sellers to instruct viewers to comment in rigid templates (e.g., `A1 đỏ M 0901234567` or just `A1`).
   - *Limitation*: Shoppers frequently ignore strict syntax and type natural Vietnamese sentences (`"c ơi lấy e 2 áo thun đen sz M vs 1 quần jean L"`), where simple prefix/keyword rules fail or misassign attributes across items.
2. **Hybrid Regex + Campaign Dictionary + ML/NER**:
   - Production backends pair fast Vietnamese phone regexes (`(03|05|07|08|09)\d{8}`) and pre-configured SKU/color/size dictionaries with statistical or neural classifiers to handle unstructured variations, negations, and inquiries.
3. **Multi-Comment Customer Aggregation ("Dồn đơn")**:
   - Because livestream shoppers buy incrementally across a 1–3 hour broadcast, platforms group incoming comments and Messenger replies by `PSID` / `user_id` or phone number, merging items into a single draft order to avoid duplicate shipping fees and packing labor.
4. **Automated Comment Hiding ("Ẩn bình luận")**:
   - Immediately upon detecting a phone number or order keyword via Webhook, platforms call the Graph API to hide the comment publicly so competitors cannot harvest buyer contact details ("cướp đơn").
5. **Inventory Reservation & Seller-in-the-Loop Confirmation**:
   - Matched comments generate temporary **draft orders** or trigger automated Messenger Private Replies requesting missing address/phone fields. Final stock deduction, carrier dispatch (GHN, GHTK, ViettelPost), and invoice confirmation remain gated behind human review or explicit customer confirmation to avoid costly return-to-origin ("bom hàng") losses from misparsed jokes or inquiries.

---

## 5. Academic & Modern NLP Pipeline Techniques for Vietnamese Social Text

Bridging the gap between rigid commercial keyword rules and noisy free-form Vietnamese livestream comments requires four specialized NLP stages.

### 5.1 Vietnamese Social Text Normalization: ViLexNorm & ViSoLex

Standard Vietnamese NLP taggers degrade sharply on Facebook comments because they assume clean orthography and diacritics.
- **ViLexNorm** (introduced at EACL 2024) is the benchmark corpus for Vietnamese social media lexical normalization, comprising **10,467 annotated comment pairs** (8:1:1 train/dev/test split, non-commercial research use) mapping slang, teencode, misspellings, and unaccented words to canonical Vietnamese.
- **ViSoLex** builds on ViLexNorm as an open-source multitask toolkit combining Non-Standard Word (NSW) detection, lexicon lookup, and neural normalization.
- **Critical Engineering Adaptation for NER**: End-to-end sequence-to-sequence text rewriters destroy character indices needed by the specification's strict Unicode NFC `[start, end]` entity schema. Therefore, production NER pipelines must use **offset-preserving token/phrase normalization** (mapping every expanded token back to its `(raw_start, raw_end)` span on the original NFC string) plus context guards for ambiguous diacritic-less words (e.g., `quan` before a digit -> `quận`, `quan` before `jean`/`short`/`tây` -> `quần`; `do` after a garment/color cue -> `đỏ`).

### 5.2 Word Segmentation & POS Tagging: VnCoreNLP, PhoNLP, Underthesea

Vietnamese spaces separate syllables (*tiếng*), not words (*từ*), making word segmentation and Part-of-Speech (POS) tagging critical structural steps:
- **VnCoreNLP** (Vu et al., NAACL 2018): Fast, accurate Java-based pipeline (RDRsegmenter + MarMoT POS + BiLSTM-CRF NER + transition-based dependency parsing). Requires a JVM runtime, adding operational weight in pure-Python microservices.
- **PhoNLP** (Nguyen & Nguyen, NAACL 2021): A joint multi-task model built atop **PhoBERT** that shares representations across POS tagging, NER, and dependency parsing. While state-of-the-art on VLSP benchmarks, its pre-trained NER head targets generic entity classes (`PER`, `ORG`, `LOC`, `MISC`) rather than e-commerce slots (`SP`, `MA`, `MAU`, `SIZE`, `SL`), and requires PyTorch/transformer inference.
- **Underthesea**: Pure-Python toolkit providing fast CPU-only Vietnamese word segmentation (`word_tokenize`) and POS tagging (`pos_tag`) with zero JVM dependency.

**Why POS Tagging Resolves Livestream Ambiguities**:
As highlighted in PDF p. 3, Vietnamese noun phrases exhibit regular word-order asymmetries:
1. **Numeral-before-Noun (`M` preceding `N`)**: Quantitative tokens and classifiers appear *before* the head noun (`2/M cái/Nc áo_thun/N`), marking `2` as `SL` (quantity).
2. **Adjective-after-Noun (`A` following `N`)**: Color/style modifiers appear *after* the product noun (`áo_thun/N đen/A`), distinguishing color `MAU` from product headwords.
3. **Numeric Disambiguation (`2 cái size 29`)**: `2` precedes a classifier/noun (`M` before `Nc`/`N`), whereas `29` follows the noun cue `size` (`N` + `M`), preventing quantity/size confusion.

### 5.3 Intent Detection & NER: Self-Trained CRF vs. PhoBERT / LLMs

| Dimension | Lightweight Pipeline (TF-IDF + LogReg & `sklearn-crfsuite` CRF) | Fine-Tuned Transformer (PhoBERT / PhoNLP) | Zero/Few-Shot LLM API |
|---|---|---|---|
| **Hardware & Latency** | CPU-only; `< 5 ms`/comment; `< 20 MB` artifacts | GPU recommended (50–150 ms/comment on CPU); ~500 MB+ weights | Remote network call; 500–2000 ms/comment |
| **Offline Determinism** | 100% deterministic, zero external API keys | Deterministic locally | Non-deterministic; API rate/cost variance |
| **Data Efficiency (`~500` samples)** | High with engineered lexical, shape, and POS features | Strong contextual generalization, risks overfitting small classes without tuning | Zero training required, sensitive to prompt format |
| **Exact NFC Offset Fidelity** | Guaranteed via token-to-raw span alignment | Requires subword BPE (`PhoBERT`) to raw-char realignment | High risk of hallucinated text or drifted character offsets |
| **Specification Compliance** | Directly fulfills "self-trained NER model" on CPU-only environments | Fulfills self-trained requirement if fine-tuned on domain tags | Prohibited as primary NER step per PDF p. 2 ("Bước NER chính phải là mô hình nhóm tự huấn luyện") |

Combining a **char+word TF-IDF Logistic Regression intent classifier** with a **self-trained BIO CRF (`sklearn-crfsuite`)**—enhanced by POS features and modular regex/cue post-fusion—delivers fast, reproducible, CPU-friendly inference while allowing clean scientific ablation (`no_pos` vs. `with_pos` vs. `hybrid_with_pos`).

### 5.4 Catalog Matching & Strict Ambiguity Control

- **Fuzzy String Matching (`RapidFuzz`)**: Computes `token_set_ratio` / `WRatio` against normalized and accent-stripped catalog titles in sub-millisecond time. Ideal for short, high-precision SKU titles (`"áo thun cổ tròn"`, `"quần jean ống suông"`) with an explicit similarity threshold (e.g., `>= 78.0`) to prevent spurious matches.
- **Dense Sentence Embeddings**: Useful for semantic paraphrase retrieval across thousands of unstructured product descriptions, but heavier to serve on CPU and prone to over-matching broad categories if thresholds are not tightly calibrated.
- **Ambiguity Contract**: Regardless of matcher choice, returning `ma = null` whenever `matching_skus != 1` protects sellers from shipping the wrong variant when a customer writes a generic term like `"áo thun đen size M"` across multiple catalog styles (`AT01` vs. `AT02`).

---

## 6. Architecture Mapping to Our Implemented Prototype

### 6.1 End-to-End Stage Mapping Table

| Pipeline Stage | Industry / Meta / Academic Practice | Exact Prototype Module (`SPEC.md`) |
|---|---|---|
| **1. Livestream Ingestion** | Meta Graph API SSE (`live_comments`) / Webhooks (`feed`) with Page Access Token; CSV replay for prototype safety | `data/comments_demo.csv` + `app/api/routes.py` (`/api/stream/next`, `/api/stream/run`, `/api/analyze`) |
| **2. Social Text Normalization** | ViLexNorm / ViSoLex lexical normalization adapted to preserve exact raw character offsets | `app/nlp/normalizer.py` (Unicode NFC, regex punctuation tokenization, slang & context-guarded diacritic-less expansion retaining `(raw_start, raw_end)`) |
| **3. Word Segmentation & POS** | VnCoreNLP / PhoNLP / Underthesea word segmentation (`áo_thun`) & POS cues (`M`, `N`, `A`) | `app/nlp/segmenter.py` (`underthesea.word_tokenize` + `pos_tag` with greedy char-cursor alignment & deterministic fallback) |
| **4. Intent Classification** | Filtering inquiries/chitchat from actionable purchase, edit, and cancel comments | `app/nlp/intent.py` (Word `(1,2)` + Char-wb `(3,5)` TF-IDF on normalized & accent-stripped text + balanced `LogisticRegression`) |
| **5. Self-Trained BIO NER** | Custom domain NER (`SP`, `MA`, `MAU`, `SIZE`, `SL`, `SDT`, `DIA_CHI`) + regex phone/SKU guardrails | `app/nlp/ner.py` (`sklearn-crfsuite` L-BFGS BIO CRF with toggleable `use_pos_features` and separated `use_post_fusion`) |
| **6. Attribute Linking & Negation** | Clause splitting, negation scope filtering, POS-guided `SL`/`MAU`/`SIZE` attachment | `app/nlp/linker.py` (clause segmentation at `SP`/conjunctions, negation handling, number-word normalization, canonical address expansion) |
| **7. Catalog SKU Matching** | Campaign SKU dictionary & fuzzy lookup with strict uniqueness verification | `app/nlp/catalog.py` + `data/catalog.csv` (`RapidFuzz` matching; populates `ma` iff `len(matching_skus) == 1`, else `null`) |
| **8. Session Merging & Order State** | Industry "dồn đơn" (multi-comment aggregation), edit/cancel handling, duplicate alerts | `app/services/order_manager.py` + `app/schemas.py` (`pending_sessions[user_id]`, `SUA_DON`/`HUY_DON`, `CONFIRMED` immutability, duplicate detection) |
| **9. Seller Review UI & Ablation** | Seller-in-the-loop order management workstation + quantitative POS ablation | `app/main.py`, `app/static/*`, `app/nlp/train.py`, `app/nlp/evaluate.py` (`DRAFT -> CONFIRMED`/`CANCELLED`, NER highlights, JSON inspector, `evaluation_report.*`) |

### 6.2 Seller-in-the-Loop Invariant & Workflow Safety

Mirroring commercial best practices and the hackathon specification's non-negotiable decision rule (PDF p. 7: *"hệ thống chỉ tạo đơn nháp, người bán luôn là người xác nhận"*):
1. **No Auto-Confirmation**: The NLP pipeline and `OrderManager` can only instantiate orders in `DRAFT` status (and only when `thieu == []`). No API route or UI script automatically promotes an order to `CONFIRMED`.
2. **Non-Order Guardrails**: `HOI_THONG_TIN` and `KHAC` comments never create draft orders (`order_action = "NO_ORDER"`), though entity extraction still runs so follow-up slot replies (`"màu đen nhé"`) can safely merge into an existing `pending_sessions[user_id]`.
3. **Immutability of Confirmed Orders**: Once a seller clicks **Confirm** (`POST /api/orders/{order_id}/confirm`), the order transitions `DRAFT -> CONFIRMED` and becomes immutable to automated `SUA_DON` or `HUY_DON` comments (which return a seller warning instead of mutating fulfilled records).

### 6.3 Requirement R4: Data Privacy, Ethics & Transparency Disclosures

To satisfy Requirement R4 and the hackathon honesty guidelines (PDF p. 7):

1. **No External Scraping & Zero Real PII**:
   - No comments were scraped from third-party Facebook pages or live user profiles.
   - All livestream comments (`data/comments_demo.csv`), training/test examples (`data/train.jsonl`, `data/test.jsonl`, `data/iaa_50.jsonl`), user IDs (`u01`, `u_001`, ...), phone numbers (`0900xxxxxx`, `0911xxxxxx`, `0988xxxxxx`), and street addresses are **100% synthetic/anonymized**.
2. **Full Attribution of Pre-Existing Libraries & Tools**:
   - **Web & Validation**: `FastAPI`, `Uvicorn`, `Pydantic`, `python-multipart`.
   - **NLP & Machine Learning**: `underthesea` (Vietnamese word segmentation and POS tagging), `pyvi` (auxiliary fallback), `scikit-learn` (TF-IDF vectorization and Logistic Regression intent classification), `sklearn-crfsuite` (CRF sequence labeling for BIO NER), `rapidfuzz` (fuzzy string matching for catalog SKUs), `joblib` (model serialization).
   - **Testing**: `pytest`, `httpx`.
3. **Self-Trained Models vs. AI-Assisted Synthetic Data**:
   - All predictive models (`artifacts/intent_model.joblib`, `artifacts/ner_crf_pos.joblib`, `artifacts/ner_crf_nopos.joblib`) are trained strictly from scratch on `data/train.jsonl` without calling external LLM APIs at inference time.
   - Synthetic training, demo, and evaluation examples were constructed with AI assistance under explicit `ANNOTATION_GUIDELINES.md` rules and programmatically verified for Unicode NFC span exactness (`raw_nfc[start:end] == entity["text"]`).
   - **Transparent IAA Disclosure**: `data/iaa_50.jsonl` is a **dual-pass / simulated consistency check** across 50 comments used to validate guideline clarity and compute agreement metrics (% agreement, Cohen's $\kappa$, span F1), rather than annotations produced by two independent external human labelers.
4. **Held-Out Test Isolation**:
   - `data/test.jsonl` (`>= 120` comments) is strictly isolated from `data/train.jsonl` (zero overlap in `comment_id`, normalized text, or masked templates) and is never inspected during model training, hyperparameter fitting, or normalizer/lexicon construction.

---

## 7. References

1. *Đề tài Hackathon NLP: Chốt đơn AI* (Reference Specification, 7 pages, Dec 2026).
2. Meta for Developers — *Live Video API: Reading Live Comments (`/{live-video-id}/live_comments` SSE)*, *Page Webhooks (`feed`, `live_videos`)*, *Messenger Private Replies API*, and *App Review / Business Verification Guidelines*.
3. Nguyen, L. T., & Nguyen, D. Q. (2021). *PhoNLP: A joint multi-task learning model for Vietnamese part-of-speech tagging, named entity recognition and dependency parsing*. NAACL-HLT 2021.
4. Vu, T., Nguyen, D. Q., Pham, S. B., Nguyen, K. A., & Nguyen, D. Q. (2018). *VnCoreNLP: A Vietnamese Natural Language Processing Toolkit*. NAACL-HLT 2018.
5. Nguyen, D. Q., & Nguyen, A. T. (2020). *PhoBERT: Pre-trained language models for Vietnamese*. Findings of EMNLP 2020.
6. *ViLexNorm: A Vietnamese Lexical Normalization Corpus for Social Media Text* (EACL 2024; 10,467 annotated pairs) and *ViSoLex* open-source Vietnamese social media normalization toolkit.
7. Vietnamese Social Commerce Industry Documentation — Pancake POS / Vpage, Haravan HaraSocial, Sapo Social, and KiotViet Facebook POS livestream workflows.
