from __future__ import annotations

import unicodedata

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.nlp.pipeline import OrderExtractionPipeline
from app.services.order_manager import OrderManager


@pytest.fixture(scope="module")
def pipeline() -> OrderExtractionPipeline:
    return OrderExtractionPipeline()


def _assert_nfc_offsets(raw_text: str, entities: list) -> None:
    nfc = unicodedata.normalize("NFC", raw_text)
    for ent in entities:
        assert 0 <= ent.start < ent.end <= len(nfc)
        assert nfc[ent.start : ent.end] == ent.text


# ---------------------------------------------------------------------------
# 1. Passing Boundary, Unicode/Emoji, Difficult NLP & State Machine Guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_text",
    [
        "🔥❤️👗 c o\u031bi la\u0302\u0301y e 2 a\u0301o thun đen sz M vs 1 qua\u0302\u0300n jean L, ship q7 nha 0900000000 🔥",
        "❤️ a\u0301o thun đen size M 1 ca\u0301i 0911222333 15 Nguye\u0302\u0303n Tra\u0303i, Q1 🔥🔥",
        "",
        "   \t\n  ",
        "!!! ??? ... ,,,",
        "🔥🔥🔥❤️❤️❤️👗👗",
        ("chốt 1 áo thun đen size M " * 60) + "ship 15 Nguyễn Trãi, Q1 0900000000",
        "chốt 1 áo thun đen M, 2 quần jean xanh L, 1 váy hoa nhí vàng S, 3 áo sơ mi trắng XL, 1 túi xách đeo chéo be freesize, ship 10 Lê Lợi Q1 0900000000",
        "lấy 1 áo thun đen size M ship 12 Lê Lợi Q1 0900111222 hoặc 0911222333",
    ],
)
def test_unicode_emoji_nfd_and_boundary_inputs_keep_nfc_offsets(
    pipeline: OrderExtractionPipeline, raw_text: str
) -> None:
    res = pipeline.process_comment("edge", "u_edge", raw_text)
    _assert_nfc_offsets(raw_text, res.prediction.entities)


def test_difficult_nlp_cases_baseline(pipeline: OrderExtractionPipeline) -> None:
    r1 = pipeline.process_comment("d1", "u1", "lấy 2 cái size 29")
    assert r1.prediction.intent == "DAT_HANG"
    assert r1.prediction.items[0].so_luong == 2
    assert r1.prediction.items[0].size == "29"

    r2 = pipeline.process_comment("d2", "u1", "cho 3 quần size 31")
    assert r2.prediction.intent == "DAT_HANG"
    assert r2.prediction.items[0].so_luong == 3
    assert r2.prediction.items[0].size == "31"

    r3 = pipeline.process_comment("d3", "u1", "chốt 1 áo size 28 màu đen")
    assert r3.prediction.intent == "DAT_HANG"
    assert r3.prediction.items[0].so_luong == 1
    assert r3.prediction.items[0].size == "28"
    assert r3.prediction.items[0].mau == "đen"

    r4 = pipeline.process_comment("d4", "u1", "cho e 2 ao thun trang size L ship q1 0911222333")
    assert r4.prediction.intent == "DAT_HANG"
    assert r4.prediction.items[0].so_luong == 2
    assert r4.prediction.items[0].mau == "trắng"
    assert r4.prediction.items[0].size == "L"
    assert r4.prediction.dia_chi == "Quận 1"
    assert r4.prediction.sdt == "0911222333"

    r5 = pipeline.process_comment("d5", "u1", "áo này còn size M không")
    assert r5.prediction.intent == "HOI_THONG_TIN"
    assert r5.prediction.items == []

    r6 = pipeline.process_comment("d6", "u1", "ship q7 bao nhiêu vậy shop")
    assert r6.prediction.intent == "HOI_THONG_TIN"
    assert r6.prediction.items == []


def test_api_state_machine_error_contracts_and_confirmed_immutability() -> None:
    client = TestClient(create_app(OrderManager()))
    assert client.post("/api/stream/reset").status_code == 200

    # Create a complete DRAFT order
    res = client.post(
        "/api/analyze",
        json={
            "comment_id": "sm_1",
            "user_id": "u_sm",
            "content": "chốt 1 áo thun đen size M ship 15 Nguyễn Trãi, Q1 0900111222",
        },
    )
    assert res.status_code == 200
    oid = res.json()["metadata"]["draft_order_id"]
    assert res.json()["metadata"]["order_action"] == "DRAFT_CREATED"

    # Invalid PATCH -> 422
    assert (
        client.patch(
            f"/api/orders/{oid}",
            json={"items": [{"san_pham": "áo thun", "mau": "đen", "size": "M", "so_luong": 0}]},
        ).status_code
        == 422
    )
    assert client.patch(f"/api/orders/{oid}", json={"items": []}).status_code == 422

    # Confirm -> 200; double confirm -> 409; PATCH/cancel after confirm -> 409
    assert client.post(f"/api/orders/{oid}/confirm").status_code == 200
    assert client.post(f"/api/orders/{oid}/confirm").status_code == 409
    assert client.patch(f"/api/orders/{oid}", json={"sdt": "0999888777"}).status_code == 409
    assert client.post(f"/api/orders/{oid}/cancel").status_code == 409

    # SUA_DON / HUY_DON after CONFIRMED must NOT mutate CONFIRMED order
    before = client.get("/api/orders").json()["orders"][0]
    r_sua = client.post(
        "/api/analyze",
        json={"comment_id": "sm_2", "user_id": "u_sm", "content": "đổi sang size L nha shop"},
    )
    assert r_sua.json()["metadata"]["order_action"] == "NO_DRAFT_TO_MODIFY"
    r_huy = client.post(
        "/api/analyze",
        json={"comment_id": "sm_3", "user_id": "u_sm", "content": "hủy đơn giúp em nhé"},
    )
    assert r_huy.json()["metadata"]["order_action"] == "NO_DRAFT_TO_CANCEL"
    after = client.get("/api/orders").json()["orders"][0]
    assert after == before

    # Rapid sequential stream/next + mid-stream reset
    for _ in range(5):
        assert client.post("/api/stream/next").status_code == 200
    rst = client.post("/api/stream/reset")
    assert rst.status_code == 200
    assert rst.json()["cursor"] == 0
    nxt = client.post("/api/stream/next")
    assert nxt.status_code == 200
    assert nxt.json()["prediction"]["comment_id"] == "c001"


# ---------------------------------------------------------------------------
# 2. Reproducible Regression Tests for Discovered Edge-Case Defects
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "lấy số ² áo thun đen",
        "lấy ① áo thun đen",
    ],
)
def test_unicode_non_ascii_digits_do_not_crash_pipeline_or_api(
    pipeline: OrderExtractionPipeline, text: str
) -> None:
    # Defect: str.isdigit() is True for '²'/'①' while int() raises ValueError in ner.py & linker.py
    res = pipeline.process_comment("u_dig", "u1", text)
    assert res.prediction.comment_id == "u_dig"
    _assert_nfc_offsets(text, res.prediction.entities)


def test_sua_don_doi_qua_size_updates_draft_order() -> None:
    # Defect: normalizer.py converts 'qua' -> 'quá' in accented comments,
    # breaking linker.py REPLACEMENT_CUE_WORDS ('qua') so items becomes [].
    client = TestClient(create_app(OrderManager()))
    r1 = client.post(
        "/api/analyze",
        json={
            "comment_id": "q1",
            "user_id": "u_qua",
            "content": "chốt 1 áo thun đen size M ship 15 Nguyễn Trãi, Q1 0900111222",
        },
    )
    oid = r1.json()["metadata"]["draft_order_id"]
    r2 = client.post(
        "/api/analyze",
        json={
            "comment_id": "q2",
            "user_id": "u_qua",
            "content": "bỏ size M đổi qua size L",
        },
    )
    assert r2.status_code == 200
    assert r2.json()["prediction"]["intent"] == "SUA_DON"
    assert len(r2.json()["prediction"]["items"]) == 1
    assert r2.json()["prediction"]["items"][0]["size"] == "L"

    orders = [o for o in client.get("/api/orders").json()["orders"] if o["order_id"] == oid]
    assert orders[0]["items"][0]["size"] == "L"


def test_accented_color_cam_and_product_mu_len_not_corrupted_by_normalizer(
    pipeline: OrderExtractionPipeline,
) -> None:
    # Defect: DIACRITIC_LESS_UNAMBIGUOUS runs on accented text too, corrupting 'cam' -> 'cảm' and 'len' -> 'lên'
    r_cam = pipeline.process_comment("c_cam", "u1", "lấy 1 áo thun màu cam size M, ship Q1 0900111222")
    assert r_cam.prediction.items[0].mau == "cam"

    r_len = pipeline.process_comment("c_len", "u1", "lấy 1 mũ len màu đen freesize, ship Q1 0900111222")
    assert r_len.prediction.items[0].san_pham == "mũ len"
