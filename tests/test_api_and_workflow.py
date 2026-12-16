from __future__ import annotations

import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services.order_manager import OrderManager

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def client() -> TestClient:
    app = create_app(OrderManager())
    return TestClient(app)


def test_static_ui_and_reference_endpoints(client: TestClient) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert "Livestream Chốt Đơn AI" in resp.text

    assert client.get("/static/styles.css").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/api/health").json() == {"status": "ok"}

    cat = client.get("/api/catalog").json()
    assert cat["total"] >= 30
    assert any(it["ma"] == "AT01" for it in cat["items"])

    demo = client.get("/api/comments/demo").json()
    assert demo["total"] >= 40
    assert demo["cursor"] == 0
    assert demo["comments"][0]["comment_id"] == "c001"

    ev = client.get("/api/evaluation").json()
    assert "intent_classification" in ev
    assert "ablation" in ev
    assert "no_pos" in ev["ablation"]
    assert "hybrid_with_pos" in ev["ablation"]


def test_stream_workflow_and_advanced_capabilities(client: TestClient) -> None:
    # Step 1: c001 (PDF sample) -> incomplete (missing items[1].mau & dia_chi_chi_tiet)
    step1 = client.post("/api/stream/next").json()
    assert step1["done"] is False
    assert step1["cursor"] == 1
    assert step1["prediction"]["comment_id"] == "c001"
    assert set(step1["prediction"].keys()) == {
        "comment_id",
        "user_id",
        "intent",
        "entities",
        "items",
        "sdt",
        "dia_chi",
        "thieu",
    }
    assert step1["metadata"]["order_action"] == "NEEDS_INFO"
    assert step1["metadata"]["draft_order_id"] is None
    assert step1["metadata"]["suggested_question"]

    # Run remaining 49 comments
    run_resp = client.post("/api/stream/run").json()
    assert run_resp["cursor"] == run_resp["total"]
    assert run_resp["processed"] == run_resp["total"] - 1

    # Next after end reports done=True
    done_resp = client.post("/api/stream/next").json()
    assert done_resp["done"] is True
    assert done_resp["prediction"] is None

    orders_payload = client.get("/api/orders").json()
    orders = orders_payload["orders"]
    pending = orders_payload["pending_sessions"]

    # Seller-in-the-loop invariant: ZERO orders may ever auto-confirm!
    assert len(orders) >= 10
    assert all(o["status"] in {"DRAFT", "CANCELLED"} for o in orders)
    assert orders_payload["stats"]["confirmed"] == 0

    # Check u01 multi-comment merge (c001 + c021 -> color merged + detailed address)
    u01_orders = [o for o in orders if o["user_id"] == "u01"]
    assert len(u01_orders) == 1
    assert u01_orders[0]["status"] == "DRAFT"
    assert len(u01_orders[0]["items"]) == 2
    assert u01_orders[0]["items"][1]["mau"] == "xanh nhạt"
    assert "120 Nguyễn Thị Thập" in u01_orders[0]["dia_chi"]

    # Check u14 multi-comment merge (c018 + c019 -> unique SKU QJ01)
    u14_orders = [o for o in orders if o["user_id"] == "u14"]
    assert len(u14_orders) == 1
    assert u14_orders[0]["items"][0]["ma"] == "QJ01"
    assert u14_orders[0]["sdt"] == "0988334455"

    # Check u03 SUA_DON updated DRAFT size to L (c003 -> c008)
    u03_orders = [o for o in orders if o["user_id"] == "u03"]
    assert len(u03_orders) == 1
    assert u03_orders[0]["items"][0]["size"] == "L"
    assert any(h["action"] == "SUA_DON" for h in u03_orders[0]["history"])

    # Check u04 HUY_DON cancelled DRAFT order (c012 -> c014)
    u04_orders = [o for o in orders if o["user_id"] == "u04"]
    assert len(u04_orders) == 1
    assert u04_orders[0]["status"] == "CANCELLED"

    # Check u06 duplicate detection (c007 + c027)
    u06_orders = [o for o in orders if o["user_id"] == "u06"]
    assert len(u06_orders) == 2
    assert all(o["duplicate_warning"] is True for o in u06_orders)

    # Check u17 pending edit + completion (c024 -> c025 -> c026)
    u17_orders = [o for o in orders if o["user_id"] == "u17"]
    assert len(u17_orders) == 1
    assert u17_orders[0]["items"][0]["mau"] == "trắng"
    assert u17_orders[0]["sdt"] == "0911667788"

    # Check u30 multi-item SUA_DON (c044 -> c045)
    u30_orders = [o for o in orders if o["user_id"] == "u30"]
    assert len(u30_orders) == 1
    assert len(u30_orders[0]["items"]) == 2
    assert u30_orders[0]["items"][0]["mau"] == "be"
    assert u30_orders[0]["items"][1]["ma"] == "MU01"

    # No pending left for completed users
    pending_users = {p["user_id"] for p in pending}
    assert "u01" not in pending_users
    assert "u17" not in pending_users

    # Check u28 HUY_DON with no draft emitted warning
    feed = client.get("/api/feed").json()["feed"]
    c041 = next(f for f in feed if f["prediction"]["comment_id"] == "c041")
    assert c041["metadata"]["order_action"] == "NO_DRAFT_TO_CANCEL"
    assert c041["metadata"]["warning"]

    # Reset stream clears everything cleanly
    reset_resp = client.post("/api/stream/reset").json()
    assert reset_resp["cursor"] == 0
    assert client.get("/api/orders").json()["orders"] == []
    assert client.get("/api/feed").json()["feed"] == []


def test_khac_followup_merge_and_multi_item_negation_and_confirmed_guards(client: TestClient) -> None:
    # 1. Multi-comment session where follow-up might be classified KHAC ("màu xanh nhé", "0911222333 15 Nguyễn Trãi, Q1")
    r1 = client.post(
        "/api/analyze",
        json={"user_id": "u_follow", "content": "lấy 1 áo sơ mi kẻ sọc size L"},
    ).json()
    assert r1["metadata"]["order_action"] == "NEEDS_INFO"

    r2 = client.post(
        "/api/analyze",
        json={"user_id": "u_follow", "content": "màu xanh nhé"},
    ).json()
    assert r2["metadata"]["order_action"] == "NEEDS_INFO"

    r3 = client.post(
        "/api/analyze",
        json={"user_id": "u_follow", "content": "0911222333 15 Nguyễn Trãi, Q1"},
    ).json()
    assert r3["metadata"]["order_action"] == "DRAFT_CREATED"
    draft_id = r3["metadata"]["draft_order_id"]
    assert draft_id is not None

    # Verify merged item resolved to SM02
    orders = client.get("/api/orders").json()["orders"]
    created = next(o for o in orders if o["order_id"] == draft_id)
    assert created["items"][0]["mau"] == "xanh"
    assert created["items"][0]["ma"] == "SM02"
    assert created["sdt"] == "0911222333"

    # 2. Multi-item negation selection on SUA_DON ("không lấy áo đen nữa, lấy trắng")
    m1 = client.post(
        "/api/analyze",
        json={
            "user_id": "u_multi",
            "content": "lấy 1 áo thun đen M và 1 quần jean xanh nhạt L, 10 Lê Lợi Q1 0900123456",
        },
    ).json()
    assert m1["metadata"]["order_action"] == "DRAFT_CREATED"
    multi_id = m1["metadata"]["draft_order_id"]

    m2 = client.post(
        "/api/analyze",
        json={"user_id": "u_multi", "content": "không lấy áo đen nữa, lấy trắng nha shop"},
    ).json()
    assert m2["metadata"]["order_action"] == "DRAFT_UPDATED"
    multi_order = next(o for o in client.get("/api/orders").json()["orders"] if o["order_id"] == multi_id)
    assert multi_order["items"][0]["mau"] == "trắng"
    assert multi_order["items"][1]["mau"] == "xanh nhạt"

    # 3. Seller edit + validation guards (404, 422, 409)
    assert client.patch("/api/orders/ORD-9999", json={"sdt": "0900111222"}).status_code == 404
    assert client.post("/api/orders/ORD-9999/confirm").status_code == 404
    assert client.post("/api/orders/ORD-9999/cancel").status_code == 404

    assert client.patch(f"/api/orders/{multi_id}", json={"items": []}).status_code == 422
    assert (
        client.patch(
            f"/api/orders/{multi_id}",
            json={"items": [{"san_pham": "áo thun", "mau": "trắng", "size": "M", "so_luong": 0}]},
        ).status_code
        == 422
    )

    patched = client.patch(
        f"/api/orders/{multi_id}",
        json={
            "sdt": "0988777666",
            "dia_chi": "20 Lê Lợi, Quận 1",
            "items": [{"san_pham": "áo thun cổ tròn", "mau": "trắng", "size": "L", "so_luong": 2}],
        },
    )
    assert patched.status_code == 200
    assert patched.json()["items"][0]["ma"] == "AT04"
    assert patched.json()["items"][0]["so_luong"] == 2

    # Confirm transitions DRAFT -> CONFIRMED
    confirmed = client.post(f"/api/orders/{multi_id}/confirm")
    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "CONFIRMED"

    # CONFIRMED immutability on Seller endpoints (409)
    assert client.patch(f"/api/orders/{multi_id}", json={"sdt": "0900000000"}).status_code == 409
    assert client.post(f"/api/orders/{multi_id}/confirm").status_code == 409
    assert client.post(f"/api/orders/{multi_id}/cancel").status_code == 409

    # CONFIRMED immutability against customer SUA_DON / HUY_DON comments
    after_edit = client.post(
        "/api/analyze",
        json={"user_id": "u_multi", "content": "đổi sang size S nhé shop"},
    ).json()
    assert after_edit["metadata"]["order_action"] == "NO_DRAFT_TO_MODIFY"
    assert "CONFIRMED" in (after_edit["metadata"]["warning"] or "")

    after_cancel = client.post(
        "/api/analyze",
        json={"user_id": "u_multi", "content": "hủy đơn giúp e nha"},
    ).json()
    assert after_cancel["metadata"]["order_action"] == "NO_DRAFT_TO_CANCEL"
    assert "CONFIRMED" in (after_cancel["metadata"]["warning"] or "")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_live_uvicorn_http_smoke() -> None:
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # Wait up to 20s for server startup
        ready = False
        with httpx.Client(timeout=5.0) as http:
            for _ in range(40):
                try:
                    r = http.get(f"{base_url}/api/health")
                    if r.status_code == 200:
                        ready = True
                        break
                except httpx.ConnectError:
                    pass
                time.sleep(0.5)
            assert ready, "uvicorn server failed to start in time"

            assert http.get(f"{base_url}/").status_code == 200
            assert http.post(f"{base_url}/api/stream/next").status_code == 200
            run_r = http.post(f"{base_url}/api/stream/run")
            assert run_r.status_code == 200

            analyze_r = http.post(
                f"{base_url}/api/analyze",
                json={"user_id": "u_smoke", "content": "chốt 1 áo thun cổ tròn trắng size L, 12 Hai Bà Trưng Q1, 0900999888"},
            )
            assert analyze_r.status_code == 200
            order_id = analyze_r.json()["metadata"]["draft_order_id"]
            assert order_id is not None

            patch_r = http.patch(
                f"{base_url}/api/orders/{order_id}",
                json={"sdt": "0911999888"},
            )
            assert patch_r.status_code == 200
            assert patch_r.json()["sdt"] == "0911999888"

            confirm_r = http.post(f"{base_url}/api/orders/{order_id}/confirm")
            assert confirm_r.status_code == 200
            assert confirm_r.json()["status"] == "CONFIRMED"

            assert http.patch(f"{base_url}/api/orders/{order_id}", json={"sdt": "0900000000"}).status_code == 409
            assert http.post(f"{base_url}/api/orders/{order_id}/cancel").status_code == 409
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_user_name_and_comment_history_endpoint(client: TestClient) -> None:
    # Demo CSV user u03 resolves synthetic display name and timestamp
    for _ in range(8):
        client.post("/api/stream/next")
    hist_u03 = client.get("/api/users/u03/history")
    assert hist_u03.status_code == 200
    h3 = hist_u03.json()
    assert h3["user_id"] == "u03"
    assert h3["user_name"] == "Lê Thu Hà"
    assert h3["comment_count"] == 2
    assert len(h3["orders"]) == 1
    assert len(h3["orders"][0]["source_comments"]) == 2
    assert "c003" in [c["comment_id"] for c in h3["orders"][0]["source_comments"]]

    # Custom live commenter preserves explicit user_name across comments & orders
    r1 = client.post(
        "/api/analyze",
        json={"user_id": "u_custom", "user_name": "Phạm Thu Trang", "content": "áo thun giá bn shop?"},
    )
    assert r1.status_code == 200
    assert r1.json()["metadata"]["user_name"] == "Phạm Thu Trang"

    r2 = client.post(
        "/api/analyze",
        json={"user_id": "u_custom", "content": "lấy 1 áo thun đen size M, 15 Lê Lợi Q1 0900123456"},
    )
    assert r2.status_code == 200
    assert r2.json()["metadata"]["user_name"] == "Phạm Thu Trang"

    hist_custom = client.get("/api/users/u_custom/history").json()
    assert hist_custom["user_name"] == "Phạm Thu Trang"
    assert hist_custom["comment_count"] == 2
    assert len(hist_custom["orders"]) == 1
    assert hist_custom["orders"][0]["user_name"] == "Phạm Thu Trang"
    assert len(hist_custom["orders"][0]["source_comments"]) == 1


def test_stock_catalog_warnings_contact_reuse_multi_draft_and_pending_edit(client: TestClient) -> None:
    # 1. Catalog variant warning ("màu cam" not in catalog) + backend pricing on AT01
    r_cam = client.post(
        "/api/analyze",
        json={"user_id": "u_cat", "content": "lấy 1 áo thun màu cam size M, ship 12 Lê Lợi Q1 0900111222"},
    ).json()
    oid_cam = r_cam["metadata"]["draft_order_id"]
    ord_cam = next(o for o in client.get("/api/orders").json()["orders"] if o["order_id"] == oid_cam)
    assert any("màu" in w.lower() for w in ord_cam["catalog_warnings"])
    assert ord_cam["price_complete"] is False

    # 2. Stock validation & deduction on confirm (AT01 starts at 45)
    r_stock = client.post(
        "/api/analyze",
        json={"user_id": "u_stk", "content": "lấy 50 mã AT01 đen size M, 15 Lê Lợi Q1 0900111333"},
    ).json()
    oid_stk = r_stock["metadata"]["draft_order_id"]
    ord_stk = next(o for o in client.get("/api/orders").json()["orders"] if o["order_id"] == oid_stk)
    assert len(ord_stk["stock_warnings"]) == 1
    assert ord_stk["estimated_total"] == 50 * 149000
    # Exceeding stock blocks confirm with 409
    assert client.post(f"/api/orders/{oid_stk}/confirm").status_code == 409

    # Phone validation on PATCH rejects invalid phone (422)
    assert client.patch(f"/api/orders/{oid_stk}", json={"sdt": "12345"}).status_code == 422

    # Fix qty to 2, confirm succeeds and deducts AT01 stock 45 -> 43
    assert (
        client.patch(
            f"/api/orders/{oid_stk}",
            json={"items": [{"san_pham": "áo thun cổ tròn", "ma": "AT01", "mau": "đen", "size": "M", "so_luong": 2}]},
        ).status_code
        == 200
    )
    assert client.post(f"/api/orders/{oid_stk}/confirm").status_code == 200
    at01 = next(it for it in client.get("/api/catalog").json()["items"] if it["ma"] == "AT01")
    assert at01["ton_kho"] == 43

    # 3. Additive merge + contact reuse + targeted HUY_DON across multiple DRAFT orders
    o1 = client.post(
        "/api/analyze",
        json={"user_id": "u_multi2", "content": "lấy 1 mã AT01 đen M, 20 Nguyễn Huệ Q1 0911222444"},
    ).json()["metadata"]["draft_order_id"]
    # Additive comment without repeating SĐT/địa chỉ merges into o1
    r_add = client.post(
        "/api/analyze",
        json={"user_id": "u_multi2", "content": "lấy thêm 1 quần jean xanh nhạt size L"},
    ).json()
    assert r_add["metadata"]["order_action"] == "DRAFT_UPDATED"
    assert r_add["metadata"]["draft_order_id"] == o1

    # Second separate order reuses saved SĐT/địa chỉ automatically
    r_o2 = client.post(
        "/api/analyze",
        json={"user_id": "u_multi2", "content": "đặt 1 đầm suông be size M"},
    ).json()
    o2 = r_o2["metadata"]["draft_order_id"]
    assert o2 and o2 != o1
    o2_rec = next(o for o in client.get("/api/orders").json()["orders"] if o["order_id"] == o2)
    assert o2_rec["auto_filled_contact"] is True
    assert o2_rec["sdt"] == "0911222444"

    # Targeted cancel for "đầm suông" cancels o2 instead of o1, or vice versa for "áo thun"
    r_cancel_o1 = client.post(
        "/api/analyze",
        json={"user_id": "u_multi2", "content": "hủy đơn áo thun giúp em nha"},
    ).json()
    assert r_cancel_o1["metadata"]["draft_order_id"] == o1
    orders_m2 = {o["order_id"]: o["status"] for o in client.get("/api/orders").json()["orders"] if o["user_id"] == "u_multi2"}
    assert orders_m2[o1] == "CANCELLED"
    assert orders_m2[o2] == "DRAFT"

    # 4. Seller edits & promotes NEEDS_INFO pending session directly to DRAFT
    r_p = client.post(
        "/api/analyze",
        json={"user_id": "u_pend", "content": "cho e 1 váy hoa nhí đỏ"},
    ).json()
    assert r_p["metadata"]["order_action"] == "NEEDS_INFO"
    prom = client.patch(
        "/api/pending/u_pend",
        json={
            "items": [{"san_pham": "váy hoa nhí", "mau": "đỏ", "size": "S", "so_luong": 1}],
            "sdt": "0988111999",
            "dia_chi": "18 Lê Văn Sỹ, Quận 3",
            "promote_if_complete": True,
        },
    )
    assert prom.status_code == 200
    assert prom.json()["status"] == "PROMOTED"
    assert prom.json()["order"]["status"] == "DRAFT"
    assert prom.json()["order"]["items"][0]["ma"] == "VD01"


def test_add_items_variants_quantity_confirmed_and_dataset(client: TestClient) -> None:
    # 1. Same product, different color/size ("bổ sung thêm") appends new line item instead of overwriting
    o1 = client.post(
        "/api/analyze",
        json={"user_id": "u_add1", "content": "chốt 1 mã AT01 đen size M, 15 Lê Lợi Q1 0900111222"},
    ).json()["metadata"]["draft_order_id"]
    r_diff = client.post(
        "/api/analyze",
        json={"user_id": "u_add1", "content": "bổ sung thêm 1 áo thun trắng size L nha shop"},
    ).json()
    assert r_diff["metadata"]["order_action"] == "DRAFT_UPDATED"
    assert r_diff["metadata"]["draft_order_id"] == o1
    ord1 = next(o for o in client.get("/api/orders").json()["orders"] if o["order_id"] == o1)
    assert [(it["ma"], it["so_luong"]) for it in ord1["items"]] == [("AT01", 1), ("AT04", 1)]

    # 2. Same variant ("lấy thêm 1 mã AT01 đen size M nữa") increments quantity 1 -> 2
    r_same = client.post(
        "/api/analyze",
        json={"user_id": "u_add1", "content": "cho e lấy thêm 1 mã AT01 đen size M nữa"},
    ).json()
    assert r_same["metadata"]["order_action"] == "DRAFT_UPDATED"
    ord1_after = next(o for o in client.get("/api/orders").json()["orders"] if o["order_id"] == o1)
    assert [(it["ma"], it["so_luong"]) for it in ord1_after["items"]] == [("AT01", 2), ("AT04", 1)]

    # 3. Adding items after CONFIRMED creates a new DRAFT (auto-filling contact) with clear warning
    assert client.post(f"/api/orders/{o1}/confirm").status_code == 200
    r_after_conf = client.post(
        "/api/analyze",
        json={"user_id": "u_add1", "content": "lấy thêm 1 mũ lưỡi trai be freesize giúp e"},
    ).json()
    o2 = r_after_conf["metadata"]["draft_order_id"]
    assert o2 and o2 != o1
    assert "CONFIRMED" in (r_after_conf["metadata"]["warning"] or "")
    ord2 = next(o for o in client.get("/api/orders").json()["orders"] if o["order_id"] == o2)
    assert ord2["status"] == "DRAFT"
    assert ord2["auto_filled_contact"] is True
    assert ord2["sdt"] == "0900111222"

    # 4. Switch to add_items demo dataset (12 comments) and run end-to-end
    sw = client.post("/api/stream/dataset", json={"dataset": "add_items"})
    assert sw.status_code == 200
    assert sw.json()["total"] == 12
    run_r = client.post("/api/stream/run")
    assert run_r.status_code == 200
    assert run_r.json()["processed"] == 12

    state_end = client.get("/api/orders").json()
    assert state_end["pending_sessions"] == []
    by_user = {o["user_id"]: o for o in state_end["orders"]}
    assert [it["ma"] for it in by_user["u01"]["items"]] == ["AT01", "MU01", "TX01"]
    assert [(it["ma"], it["so_luong"]) for it in by_user["u03"]["items"]] == [("AT01", 1), ("AT04", 1)]
    assert [(it["ma"], it["so_luong"]) for it in by_user["u06"]["items"]] == [("AT01", 2)]
    assert [it["ma"] for it in by_user["u11"]["items"]] == ["VD01", "TX02"]
    assert [it["ma"] for it in by_user["u17"]["items"]] == ["SM01", "CV01", "K08"]

    # Switch back to default dataset cleanly
    sw_def = client.post("/api/stream/dataset", json={"dataset": "default"})
    assert sw_def.status_code == 200
    assert sw_def.json()["total"] == 50



