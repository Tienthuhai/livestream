from __future__ import annotations

import csv
import json
import socket
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import httpx
import pytest

from app.nlp.pipeline import OrderExtractionPipeline

ROOT = Path(__file__).resolve().parent.parent
DOCS_DIR = ROOT / "docs"
DATA_DIR = ROOT / "data"
REPORTS_DIR = ROOT / "reports"

SPEC_KEYS = {"comment_id", "user_id", "intent", "entities", "items", "sdt", "dia_chi", "thieu"}
VALID_INTENTS = {"DAT_HANG", "SUA_DON", "HUY_DON", "HOI_THONG_TIN", "KHAC"}
VALID_ENTITY_LABELS = {"SP", "MA", "MAU", "SIZE", "SL", "SDT", "DIA_CHI"}
HARD_CATEGORIES = {
    "inquiry",
    "negation_edit",
    "diacritic_less",
    "multi_product",
    "ambiguous_number",
}
PDF_SAMPLE_TEXT = "c ơi lấy e 2 áo thun đen sz M vs 1 quần jean L, ship q7 nha 0900000000"


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _load_jsonl(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _normalize_text_for_disjointness(text: str) -> str:
    s = _nfc(text).lower().replace("đ", "d")
    s = "".join(ch for ch in unicodedata.normalize("NFD", s) if unicodedata.category(ch) != "Mn")
    return " ".join(s.split())


def _assert_valid_nfc_entities(raw_text: str, entities: list[dict], context: str) -> None:
    raw_nfc = _nfc(raw_text)
    assert raw_text == raw_nfc, f"{context}: text is not Unicode NFC"
    prev_end = 0
    for ent in sorted(entities, key=lambda e: (e["start"], e["end"])):
        assert set(ent.keys()) == {"nhan", "text", "start", "end"}, f"{context}: unexpected keys {ent}"
        assert ent["nhan"] in VALID_ENTITY_LABELS, f"{context}: invalid label {ent['nhan']}"
        start, end = ent["start"], ent["end"]
        assert isinstance(start, int) and isinstance(end, int)
        assert 0 <= start < end <= len(raw_nfc), f"{context}: out-of-range offsets [{start}, {end}]"
        assert start >= prev_end, f"{context}: overlapping entities {entities}"
        assert raw_nfc[start:end] == ent["text"], (
            f"{context}: offset slice {raw_nfc[start:end]!r} != {ent['text']!r}"
        )
        prev_end = end


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _get_order_id(order: dict) -> str:
    oid = order.get("order_id") or order.get("id")
    assert isinstance(oid, str) and oid, f"Missing order identifier in {order}"
    return oid


@pytest.fixture(scope="module")
def pipeline() -> OrderExtractionPipeline:
    return OrderExtractionPipeline()


@pytest.fixture(scope="module")
def live_server_url():
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 30.0
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=2)
                pytest.fail(f"uvicorn exited prematurely ({proc.returncode}):\nSTDOUT:\n{out}\nSTDERR:\n{err}")
            try:
                resp = httpx.get(f"{base_url}/api/health", timeout=1.5)
                if resp.status_code == 200:
                    break
            except Exception as exc:  # noqa: BLE001
                last_err = exc
            time.sleep(0.25)
        else:
            pytest.fail(f"Timed out waiting for live server at {base_url}: {last_err}")

        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


# ==============================================================================
# 1. Research & Documentation Acceptance (R1 & R4)
# ==============================================================================


def test_acceptance_research_and_r4_documentation():
    doc_path = DOCS_DIR / "PROBLEM_ANALYSIS_AND_RESEARCH.md"
    assert doc_path.exists(), "docs/PROBLEM_ANALYSIS_AND_RESEARCH.md is missing"
    content = doc_path.read_text(encoding="utf-8")
    low = content.lower()

    # Facebook Live Video API / Graph API mechanics & permissions
    for kw in ("live video api", "graph api", "webhook", "pages_read_engagement", "pages_manage_metadata", "app review"):
        assert kw in low, f"Research doc missing Facebook API topic: {kw}"

    # Vietnamese commercial social-commerce systems
    for system in ("pancake", "harasocial", "sapo"):
        assert system in low, f"Research doc missing industry system: {system}"

    # Academic Vietnamese NLP tools
    for tool in ("vilexnorm", "visolex", "phonlp", "vncorenlp"):
        assert tool in low, f"Research doc missing NLP tool/corpus: {tool}"

    # R4 privacy & attribution disclosures across docs
    assert "scraping" in low or "scrape" in low
    assert "iaa_50.jsonl" in low
    assert (ROOT / "README.md").exists()
    assert (DATA_DIR / "ANNOTATION_GUIDELINES.md").exists()


# ==============================================================================
# 2. Dataset & Isolation Acceptance (R2 & R4)
# ==============================================================================


def test_acceptance_datasets_counts_isolation_and_nfc_offsets():
    train = _load_jsonl(DATA_DIR / "train.jsonl")
    test = _load_jsonl(DATA_DIR / "test.jsonl")
    iaa = _load_jsonl(DATA_DIR / "iaa_50.jsonl")

    assert len(train) >= 500
    assert len(test) >= 100
    assert len(iaa) == 50

    train_ids = {r["comment_id"] for r in train}
    test_ids = {r["comment_id"] for r in test}
    assert train_ids.isdisjoint(test_ids), "train.jsonl and test.jsonl share comment_ids"

    train_texts = {_normalize_text_for_disjointness(r["text"]) for r in train}
    test_texts = {_normalize_text_for_disjointness(r["text"]) for r in test}
    assert train_texts.isdisjoint(test_texts), "train.jsonl and test.jsonl share normalized text"
    assert _normalize_text_for_disjointness(PDF_SAMPLE_TEXT) not in train_texts

    for split_name, records in (("train", train), ("test", test)):
        seen_intents = set()
        seen_labels = set()
        for r in records:
            assert r["intent"] in VALID_INTENTS
            seen_intents.add(r["intent"])
            _assert_valid_nfc_entities(r["text"], r["entities"], f"{split_name}/{r['comment_id']}")
            for e in r["entities"]:
                seen_labels.add(e["nhan"])
            if r["expected_sdt"] is not None:
                assert r["expected_sdt"][:4] in {"0900", "0911", "0988"}, "Real/non-synthetic phone detected"
        assert seen_intents == VALID_INTENTS
        assert seen_labels == VALID_ENTITY_LABELS

    test_cats = {r["category"] for r in test}
    assert HARD_CATEGORIES.issubset(test_cats)

    for r in iaa:
        for ann in (r["annotator_a"], r["annotator_b"]):
            assert ann["intent"] in VALID_INTENTS
            _assert_valid_nfc_entities(r["text"], ann["entities"], f"iaa/{r['comment_id']}")


def test_acceptance_catalog_and_demo_csv_contracts():
    with (DATA_DIR / "catalog.csv").open("r", encoding="utf-8") as f:
        cat_reader = csv.DictReader(f)
        assert cat_reader.fieldnames == ["ma", "ten", "mau", "size", "gia", "ton_kho"]
        cat_rows = list(cat_reader)

    assert len(cat_rows) >= 20
    ao_thun_den_m = [
        r["ma"]
        for r in cat_rows
        if "áo thun" in r["ten"].lower() and r["mau"].lower() == "đen" and r["size"].upper() == "M"
    ]
    quan_jean_l = [
        r["ma"]
        for r in cat_rows
        if "quần jean" in r["ten"].lower() and r["size"].upper() == "L"
    ]
    assert len(ao_thun_den_m) >= 2, "Catalog must keep >= 2 áo thun đen M SKUs so c001 resolves ma=null"
    assert len(quan_jean_l) >= 2, "Catalog must keep >= 2 quần jean L SKUs so c001 resolves ma=null"

    with (DATA_DIR / "comments_demo.csv").open("r", encoding="utf-8") as f:
        demo_reader = csv.DictReader(f)
        assert demo_reader.fieldnames == ["comment_id", "user_id", "timestamp", "content"]
        demo_rows = list(demo_reader)

    assert len(demo_rows) >= 40
    assert demo_rows[0]["comment_id"] == "c001"
    assert demo_rows[0]["user_id"] == "u01"
    assert demo_rows[0]["content"] == PDF_SAMPLE_TEXT


# ==============================================================================
# 3. PDF Sample & Strict 8-Key JSON Schema Acceptance
# ==============================================================================


def test_acceptance_pdf_sample_strict_8_key_contract(pipeline: OrderExtractionPipeline):
    res = pipeline.process_comment("c001", "u01", PDF_SAMPLE_TEXT)
    spec = res.prediction.to_spec_dict()

    assert set(spec.keys()) == SPEC_KEYS
    assert spec["comment_id"] == "c001"
    assert spec["user_id"] == "u01"
    assert spec["intent"] == "DAT_HANG"
    assert spec["entities"] == [
        {"nhan": "SL", "text": "2", "start": 11, "end": 12},
        {"nhan": "SP", "text": "áo thun", "start": 13, "end": 20},
        {"nhan": "MAU", "text": "đen", "start": 21, "end": 24},
        {"nhan": "SIZE", "text": "M", "start": 28, "end": 29},
        {"nhan": "SL", "text": "1", "start": 33, "end": 34},
        {"nhan": "SP", "text": "quần jean", "start": 35, "end": 44},
        {"nhan": "SIZE", "text": "L", "start": 45, "end": 46},
        {"nhan": "DIA_CHI", "text": "q7", "start": 53, "end": 55},
        {"nhan": "SDT", "text": "0900000000", "start": 60, "end": 70},
    ]
    _assert_valid_nfc_entities(PDF_SAMPLE_TEXT, spec["entities"], "c001")

    assert spec["items"] == [
        {"san_pham": "áo thun", "ma": None, "mau": "đen", "size": "M", "so_luong": 2},
        {"san_pham": "quần jean", "ma": None, "mau": None, "size": "L", "so_luong": 1},
    ]
    assert spec["sdt"] == "0900000000"
    assert spec["dia_chi"] == "Quận 7"
    assert spec["thieu"] == ["items[1].mau", "dia_chi_chi_tiet"]
    assert res.metadata.order_action == "NEEDS_INFO"
    assert res.metadata.suggested_question


@pytest.mark.parametrize(
    ("text", "expected_intent", "check_fn"),
    [
        (
            "áo này còn size M không",
            "HOI_THONG_TIN",
            lambda s: s["items"] == [] and s["thieu"] == [],
        ),
        (
            "không lấy áo đen nữa, lấy trắng",
            "SUA_DON",
            lambda s: len(s["items"]) == 1 and s["items"][0]["mau"] == "trắng" and s["thieu"] == [],
        ),
        (
            "ao den m 2 cai",
            "DAT_HANG",
            lambda s: (
                len(s["items"]) == 1
                and s["items"][0]["mau"] == "đen"
                and s["items"][0]["size"] == "M"
                and s["items"][0]["so_luong"] == 2
            ),
        ),
        (
            "1 áo M 2 quần L",
            "DAT_HANG",
            lambda s: (
                len(s["items"]) == 2
                and s["items"][0]["size"] == "M"
                and s["items"][0]["so_luong"] == 1
                and s["items"][1]["size"] == "L"
                and s["items"][1]["so_luong"] == 2
            ),
        ),
        (
            "lấy 2 cái size 29",
            "DAT_HANG",
            lambda s: len(s["items"]) == 1 and s["items"][0]["so_luong"] == 2 and s["items"][0]["size"] == "29",
        ),
    ],
)
def test_acceptance_pdf_hard_case_examples(
    pipeline: OrderExtractionPipeline,
    text: str,
    expected_intent: str,
    check_fn,
):
    spec = pipeline.process_comment("hc_01", "u_hc", text).prediction.to_spec_dict()
    assert set(spec.keys()) == SPEC_KEYS
    assert spec["intent"] == expected_intent
    _assert_valid_nfc_entities(text, spec["entities"], f"hard_case:{text}")
    assert check_fn(spec), f"Failed hard-case contract for {text!r}: {spec}"


def test_acceptance_predictions_demo_json_contract():
    preds_path = REPORTS_DIR / "predictions_demo.json"
    assert preds_path.exists()
    preds = json.loads(preds_path.read_text(encoding="utf-8"))

    with (DATA_DIR / "comments_demo.csv").open("r", encoding="utf-8") as f:
        demo_rows = list(csv.DictReader(f))

    assert len(preds) == len(demo_rows)
    for pred, row in zip(preds, demo_rows):
        assert set(pred.keys()) == SPEC_KEYS
        assert pred["comment_id"] == row["comment_id"]
        assert pred["user_id"] == row["user_id"]
        assert pred["intent"] in VALID_INTENTS
        _assert_valid_nfc_entities(row["content"], pred["entities"], f"predictions_demo/{row['comment_id']}")

    c001 = preds[0]
    assert c001["comment_id"] == "c001"
    assert c001["intent"] == "DAT_HANG"
    assert c001["items"][0]["ma"] is None
    assert c001["items"][1]["ma"] is None
    assert c001["sdt"] == "0900000000"
    assert c001["dia_chi"] == "Quận 7"
    assert c001["thieu"] == ["items[1].mau", "dia_chi_chi_tiet"]


# ==============================================================================
# 4. Evaluation & POS Ablation Acceptance
# ==============================================================================


def test_acceptance_evaluation_report_and_pos_ablation():
    report_json = REPORTS_DIR / "evaluation_report.json"
    report_md = REPORTS_DIR / "evaluation_report.md"
    assert report_json.exists()
    assert report_md.exists()

    report = json.loads(report_json.read_text(encoding="utf-8"))
    assert report["dataset"]["test_samples"] >= 100

    # Intent Macro-F1 across all 5 classes
    intent_cls = report["intent_classification"]
    assert 0.0 < intent_cls["macro_f1"] <= 1.0
    assert set(intent_cls["per_class"].keys()) == VALID_INTENTS

    # POS Ablation: no_pos vs with_pos vs hybrid_with_pos for both span NER F1 and E2E exact match
    ablation = report["ablation"]
    assert set(ablation.keys()) == {"no_pos", "with_pos", "hybrid_with_pos"}
    for cfg in ("no_pos", "with_pos", "hybrid_with_pos"):
        assert "span_ner_f1" in ablation[cfg]
        assert "exact_order_match_rate" in ablation[cfg]
        assert 0.0 <= ablation[cfg]["span_ner_f1"] <= 1.0
        assert 0.0 <= ablation[cfg]["exact_order_match_rate"] <= 1.0

    assert ablation["with_pos"]["exact_order_match_rate"] >= ablation["no_pos"]["exact_order_match_rate"]
    assert ablation["hybrid_with_pos"]["exact_order_match_rate"] >= ablation["no_pos"]["exact_order_match_rate"]

    # Quantitative breakdown across all 5 difficult case categories
    breakdown = report["category_breakdown"]
    for cat in HARD_CATEGORIES:
        assert cat in breakdown, f"Missing difficult category {cat} in category_breakdown"
        assert breakdown[cat]["count"] >= 15
        for cfg in ("no_pos", "with_pos", "hybrid_with_pos"):
            assert "span_ner_f1" in breakdown[cat][cfg]
            assert "exact_order_match_rate" in breakdown[cat][cfg]

    assert "error_analysis" in report
    for cat in HARD_CATEGORIES:
        assert cat in report["error_analysis"]


# ==============================================================================
# 5. Localhost Web App & Seller-in-the-Loop Acceptance
# ==============================================================================


def test_acceptance_localhost_ui_and_static_assets(live_server_url: str):
    with httpx.Client(base_url=live_server_url, timeout=10.0) as client:
        root_resp = client.get("/")
        assert root_resp.status_code == 200
        assert "text/html" in root_resp.headers.get("content-type", "")
        html = root_resp.text
        assert "static/app.js" in html
        assert "static/styles.css" in html

        js_resp = client.get("/static/app.js")
        assert js_resp.status_code == 200
        assert len(js_resp.text.strip()) > 0
        assert "/api/orders" in js_resp.text or "/api/stream" in js_resp.text

        css_resp = client.get("/static/styles.css")
        assert css_resp.status_code == 200
        assert len(css_resp.text.strip()) > 0

        assert client.get("/api/health").json()["status"] == "ok"
        assert client.get("/api/catalog").status_code == 200
        assert client.get("/api/comments/demo").status_code == 200
        assert client.get("/api/evaluation").status_code == 200


def test_acceptance_localhost_stream_draft_only_and_pending_sessions(live_server_url: str):
    with httpx.Client(base_url=live_server_url, timeout=20.0) as client:
        assert client.post("/api/stream/reset").status_code == 200

        # c001: incomplete PDF sample -> pending_sessions, no DRAFT order yet
        r1 = client.post("/api/stream/next")
        assert r1.status_code == 200
        b1 = r1.json()
        assert set(b1["prediction"].keys()) == SPEC_KEYS
        assert b1["prediction"]["comment_id"] == "c001"
        assert b1["metadata"]["order_action"] == "NEEDS_INFO"

        # c002: incomplete DAT_HANG -> pending_sessions
        r2 = client.post("/api/stream/next")
        assert r2.status_code == 200
        assert r2.json()["metadata"]["order_action"] == "NEEDS_INFO"

        state_mid = client.get("/api/orders").json()
        assert len(state_mid["orders"]) == 0
        pending = state_mid["pending_sessions"]
        assert len(pending) >= 2

        # c003: complete DAT_HANG -> creates DRAFT order
        r3 = client.post("/api/stream/next")
        assert r3.status_code == 200
        assert r3.json()["metadata"]["order_action"] == "DRAFT_CREATED"

        # c004 (HOI_THONG_TIN) & c005 (KHAC) -> NO_ORDER, do not create orders
        r4 = client.post("/api/stream/next")
        assert r4.status_code == 200
        assert r4.json()["prediction"]["intent"] == "HOI_THONG_TIN"
        assert r4.json()["metadata"]["order_action"] == "NO_ORDER"

        r5 = client.post("/api/stream/next")
        assert r5.status_code == 200
        assert r5.json()["prediction"]["intent"] == "KHAC"
        assert r5.json()["metadata"]["order_action"] == "NO_ORDER"

        # Process remaining comments via /api/stream/run without 500 errors
        run_resp = client.post("/api/stream/run")
        assert run_resp.status_code == 200

        state_end = client.get("/api/orders").json()
        orders = state_end["orders"]
        assert len(orders) >= 10
        # Seller-in-the-loop invariant: ZERO auto-confirmed orders
        assert all(o["status"] != "CONFIRMED" for o in orders), f"Auto-confirmed order found: {orders}"
        assert any(o["status"] == "DRAFT" for o in orders)
        assert any(o["status"] == "CANCELLED" for o in orders)


def test_acceptance_localhost_multi_comment_merge_and_seller_workflow(live_server_url: str):
    with httpx.Client(base_url=live_server_url, timeout=15.0) as client:
        assert client.post("/api/stream/reset").status_code == 200

        # 1. Incomplete order for merge_u1 -> stored in pending_sessions
        step1 = client.post(
            "/api/analyze",
            json={
                "comment_id": "bb_01",
                "user_id": "merge_u1",
                "content": "chốt e 1 váy hoa nhí đỏ size S nhé shop",
            },
        )
        assert step1.status_code == 200
        d1 = step1.json()
        assert set(d1["prediction"].keys()) == SPEC_KEYS
        assert d1["metadata"]["order_action"] == "NEEDS_INFO"
        assert d1["metadata"]["draft_order_id"] is None

        # 2. Follow-up comment with phone & address -> merges & promotes to DRAFT
        step2 = client.post(
            "/api/analyze",
            json={
                "comment_id": "bb_02",
                "user_id": "merge_u1",
                "content": "0900112233 18 Lê Văn Sỹ, Quận 3 nha shop",
            },
        )
        assert step2.status_code == 200
        d2 = step2.json()
        assert d2["metadata"]["order_action"] == "DRAFT_CREATED"
        order_id = d2["metadata"]["draft_order_id"]
        assert order_id

        orders = client.get("/api/orders").json()["orders"]
        created = next(o for o in orders if _get_order_id(o) == order_id)
        assert created["status"] == "DRAFT"
        assert created["sdt"] == "0900112233"
        assert "Lê Văn Sỹ" in (created["dia_chi"] or "")

        # 3. SUA_DON updates DRAFT order
        step3 = client.post(
            "/api/analyze",
            json={
                "comment_id": "bb_03",
                "user_id": "merge_u1",
                "content": "shop ơi đổi sang size M nha cho đơn nãy",
            },
        )
        assert step3.status_code == 200
        d3 = step3.json()
        assert d3["prediction"]["intent"] == "SUA_DON"
        assert d3["metadata"]["order_action"] == "DRAFT_UPDATED"

        orders = client.get("/api/orders").json()["orders"]
        updated = next(o for o in orders if _get_order_id(o) == order_id)
        assert updated["status"] == "DRAFT"
        assert updated["items"][0]["size"] == "M"

        # 4. Seller validation on PATCH (422 on invalid items, 404 on unknown order)
        bad_patch = client.patch(f"/api/orders/{order_id}", json={"items": []})
        assert bad_patch.status_code == 422
        assert client.patch("/api/orders/ORD-DOES-NOT-EXIST", json={"sdt": "0900112233"}).status_code == 404

        # 5. Seller edits DRAFT order -> PATCH /api/orders/{id}
        ok_patch = client.patch(
            f"/api/orders/{order_id}",
            json={
                "items": updated["items"],
                "sdt": "0900999888",
                "dia_chi": "20 Lê Văn Sỹ, Quận 3",
            },
        )
        assert ok_patch.status_code == 200
        patched_order = ok_patch.json()
        assert patched_order["status"] == "DRAFT"
        assert patched_order["sdt"] == "0900999888"

        # 6. Seller explicitly confirms DRAFT -> CONFIRMED
        confirm_resp = client.post(f"/api/orders/{order_id}/confirm")
        assert confirm_resp.status_code == 200
        assert confirm_resp.json()["status"] == "CONFIRMED"

        # 7. CONFIRMED immutability via API (409 on edit, re-confirm, cancel)
        assert client.patch(f"/api/orders/{order_id}", json={"sdt": "0900111111"}).status_code == 409
        assert client.post(f"/api/orders/{order_id}/confirm").status_code == 409
        assert client.post(f"/api/orders/{order_id}/cancel").status_code == 409

        # 8. CONFIRMED immutability against automated SUA_DON & HUY_DON comments
        edit_confirmed = client.post(
            "/api/analyze",
            json={
                "comment_id": "bb_04",
                "user_id": "merge_u1",
                "content": "đổi sang size L nha shop",
            },
        )
        assert edit_confirmed.status_code == 200
        ec_data = edit_confirmed.json()
        assert ec_data["metadata"]["order_action"] == "NO_DRAFT_TO_MODIFY"
        assert ec_data["metadata"]["warning"]

        cancel_confirmed = client.post(
            "/api/analyze",
            json={
                "comment_id": "bb_05",
                "user_id": "merge_u1",
                "content": "cho c hủy đơn nãy nha shop",
            },
        )
        assert cancel_confirmed.status_code == 200
        cc_data = cancel_confirmed.json()
        assert cc_data["metadata"]["order_action"] == "NO_DRAFT_TO_CANCEL"
        assert cc_data["metadata"]["warning"]

        orders_after = client.get("/api/orders").json()["orders"]
        final_u1 = next(o for o in orders_after if _get_order_id(o) == order_id)
        assert final_u1["status"] == "CONFIRMED"
        assert final_u1["sdt"] == "0900999888"
        assert final_u1["items"][0]["size"] == "M"

        # 9. Duplicate order detection & HUY_DON on a DRAFT order
        dup_resp = client.post(
            "/api/analyze",
            json={
                "comment_id": "bb_06",
                "user_id": "merge_u1",
                "content": "chốt 1 váy hoa nhí đỏ size M, 20 Lê Văn Sỹ Q3 0900999888",
            },
        )
        assert dup_resp.status_code == 200
        dup_id = dup_resp.json()["metadata"]["draft_order_id"]
        assert dup_id and dup_id != order_id

        orders_dup = client.get("/api/orders").json()["orders"]
        dup_order = next(o for o in orders_dup if _get_order_id(o) == dup_id)
        assert dup_order["status"] == "DRAFT"
        assert dup_order["duplicate_warning"] is True

        cancel_draft = client.post(
            "/api/analyze",
            json={
                "comment_id": "bb_07",
                "user_id": "merge_u1",
                "content": "hủy đơn giúp e với shop ơi",
            },
        )
        assert cancel_draft.status_code == 200
        assert cancel_draft.json()["metadata"]["order_action"] == "ORDER_CANCELLED"

        orders_final = client.get("/api/orders").json()["orders"]
        assert next(o for o in orders_final if _get_order_id(o) == dup_id)["status"] == "CANCELLED"
        assert next(o for o in orders_final if _get_order_id(o) == order_id)["status"] == "CONFIRMED"


def test_acceptance_optional_playwright_browser_smoke(live_server_url: str):
    sync_api = pytest.importorskip("playwright.sync_api")
    console_errors: list[str] = []
    page_errors: list[str] = []

    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Headless Chromium unavailable: {exc}")
        page = browser.new_page()
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.goto(live_server_url, wait_until="networkidle")
        assert page.title()
        browser.close()

    assert not console_errors, f"Browser console errors: {console_errors}"
    assert not page_errors, f"Browser page errors: {page_errors}"
