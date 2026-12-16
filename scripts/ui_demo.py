"""Headless UI demo: drives the seller dashboard end to end and saves screenshots."""
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
OUT = Path(sys.argv[2] if len(sys.argv) > 2 else "demo_shots")
OUT.mkdir(parents=True, exist_ok=True)
errors: list[str] = []


def shot(page, name):
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=True)
    print("screenshot", OUT / f"{name}.png")


with sync_playwright() as p:
    page = p.chromium.launch().new_page(viewport={"width": 1440, "height": 1000})
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.on("pageerror", lambda e: errors.append(str(e)))

    page.goto(URL)
    page.wait_for_load_state("networkidle")
    page.click("#btnResetStream")
    page.wait_for_timeout(800)
    shot(page, "01_loaded")

    for _ in range(10):  # stream 10 comments one by one
        page.click("#btnNextComment")
        page.wait_for_timeout(250)
    print("progress:", page.inner_text("#streamProgressText"), "| feed:", page.inner_text("#feedCount"))
    shot(page, "02_streamed_10")

    page.fill("#inputUserId", "demo_cam")
    page.fill("#inputUserName", "Nguyễn Thanh Thảo")
    page.fill("#inputContent", "lấy 1 áo thun màu cam size M, ship 12 Lê Lợi Q1 0900111222")
    page.click("#btnAnalyze")
    page.wait_for_timeout(1200)
    page.fill("#inputUserId", "demo_vay")
    page.fill("#inputUserName", "Trần Mai Linh")
    page.fill("#inputContent", "cho e 1 váy đen")
    page.click("#btnAnalyze")
    page.wait_for_timeout(1200)
    feed = page.inner_text("#feedList")
    print("cam in feed:", "cam" in feed, "| follow-up question shown:", "shop xin thêm" in feed or "Dạ" in feed)
    shot(page, "03_manual_comments")

    # Open customer history drawer for u03 (who has 2 comments + 1 draft order)
    page.locator(".open-user-history[data-user-id='u03']").first.click()
    page.wait_for_selector("#historyDrawerBackdrop", state="visible")
    page.wait_for_timeout(600)
    drawer_txt = page.inner_text("#userHistoryDrawer")
    print("drawer shows u03 name & history:", "Lê Thu Hà" in drawer_txt and "c003" in drawer_txt and "c008" in drawer_txt)
    shot(page, "03b_user_history_drawer")
    page.click("#btnCloseDrawer")
    page.wait_for_timeout(300)

    kpi = lambda: {k: page.inner_text(f"#kpi{k}") for k in ("Pending", "Draft", "Confirmed", "Cancelled")}
    print("KPI before seller action:", kpi())

    page.locator(".select-order-ticket").first.click()
    page.wait_for_timeout(300)
    page.locator(".edit-order-btn").first.click()
    page.wait_for_selector("#editModalBackdrop", state="visible")
    qty = page.locator("#editItemsContainer input[type=number]").first
    qty.fill("3")
    shot(page, "04_edit_modal")
    page.click("#editOrderForm button[type=submit]")
    page.wait_for_timeout(1000)

    page.locator(".confirm-order-btn").first.click()
    page.wait_for_timeout(1000)
    page.locator(".cancel-order-btn").first.click()
    page.wait_for_timeout(1000)
    print("KPI after edit/confirm/cancel:", kpi())
    shot(page, "05_after_confirm")

    page.click("button[data-tab=evaluation]")
    page.wait_for_timeout(1000)
    print("evaluation tab mentions POS:", "POS" in page.inner_text("#evaluationContent"))
    shot(page, "06_evaluation")

    page.click("button[data-tab=catalog]")
    page.wait_for_timeout(600)
    shot(page, "07_catalog")

print("JS errors:", errors or "none")
