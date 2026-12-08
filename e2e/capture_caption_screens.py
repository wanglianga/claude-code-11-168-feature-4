"""Capture caption-feature screenshots (FONTCONFIG_FILE=/tmp/fonts/fonts.conf)."""
import os, re
from playwright.sync_api import sync_playwright

BASE = os.environ.get("E2E_BASE", "http://127.0.0.1:8000")
OUT = os.path.join(os.path.dirname(__file__), "..", "docs", "screenshots")


def api(pg, method, path, body=None):
    js = """async ({method,path,body}) => {const init={method,headers:{'Content-Type':'application/json'},credentials:'same-origin'}; if(body!==null)init.body=JSON.stringify(body); const r=await fetch(path,init); let d=null; try{d=await r.json()}catch(e){} return {status:r.status,data:d};}"""
    res = pg.evaluate(js, {"method": method, "path": path, "body": body})
    if isinstance(res.get("data"), dict) and res["data"].get("ok") is True:
        res["data"] = res["data"]["data"]
    return res


def main():
    os.makedirs(OUT, exist_ok=True)
    with sync_playwright() as pw:
        b = pw.chromium.launch(args=["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"])
        host = b.new_context(viewport={"width": 1560, "height": 1080}).new_page()
        pa = b.new_context(viewport={"width": 1560, "height": 1080}).new_page()
        pb = b.new_context(viewport={"width": 1560, "height": 1080}).new_page()

        host.goto(BASE)
        host.click(".tabs button:has-text('发起会议')")
        host.fill("input[placeholder='产品评审会']", "季度经营会 · 实时字幕演示")
        host.click(".lobby-card button.primary")
        host.wait_for_selector(".app-header")
        code = re.search(r"邀请码\s*([A-Z0-9]+)", host.inner_text(".meeting-meta .sub")).group(1)
        for page, name in ((pa, "甲"), (pb, "乙")):
            page.goto(BASE)
            page.fill("input[placeholder='例如 R1A2B3']", code)
            page.fill("input[placeholder='参会者姓名']", name)
            page.click(".lobby-card button.primary")
            page.wait_for_function("() => document.body.innerText.includes('等待')")
            host.wait_for_selector(f".member:has-text('{name}')")
            host.click(f".member:has-text('{name}') button:has-text('批准入场')")
            page.wait_for_selector(".caption-bar")

        # 1. 样例场景：临时先行 + 终稿更正（暂停在两段之间的状态）
        host.select_option(".sim-panel select", "sample10")
        host.click("button:has-text('▶ 开始')")
        host.wait_for_function("() => document.querySelectorAll('.caption-line').length >= 3",
                               timeout=20000)
        host.click("button:has-text('⏸ 暂停')")
        host.wait_for_timeout(700)
        host.screenshot(path=f"{OUT}/c1-caption-live.png")

        # 2. 乱序旧修订 + 缺口 + 迟到补入
        api(host, "POST", "/api/captions/reset")
        api(host, "POST", "/api/captions/sim/start", {"scenario": "out-of-order"})
        host.wait_for_selector(".caption-gap", timeout=9000)
        host.wait_for_timeout(300)
        host.screenshot(path=f"{OUT}/c2-caption-gap.png")
        host.wait_for_selector(".cap-badge.late", timeout=9000)
        host.wait_for_timeout(400)

        # 3. 说话人被误认 → 乙提补正；甲先引用该终稿，主持人批准后引用标需复核
        api(host, "POST", "/api/captions/reset")
        api(host, "POST", "/api/captions/sim/start", {"scenario": "misattribution"})
        pb.wait_for_function("() => document.querySelectorAll('.caption-line').length >= 1")
        pb.wait_for_timeout(1400)
        pa.wait_for_function("() => document.querySelectorAll('.cap-badge.final').length >= 1")
        pa.locator(".caption-line").first.locator("button:has-text('引用')").click()
        pa.wait_for_timeout(700)  # 终稿引用无需确认，直接入列
        pb.locator(".caption-line", has_text="这笔款我不同意").first.locator(
            "button:has-text('纠错')").click()
        pb.wait_for_selector(".req-form")
        pb_id = api(pb, "GET", "/api/me")["data"]["me"]["id"]
        pb.select_option(".req-form select", value=pb_id)
        pb.fill(".req-form input[placeholder^='依据']", "会议记录 12:03 可证是我说的")
        pb.click(".req-form button:has-text('提交补正请求')")
        host.wait_for_selector(".req-card", timeout=8000)
        host.locator(".req-card").scroll_into_view_if_needed()
        host.wait_for_timeout(400)
        host.screenshot(path=f"{OUT}/c3-caption-request.png")
        host.click(".req-card button:has-text('批准')")
        host.wait_for_timeout(900)

        # 4. 终稿检索引用页（已勘误片段 + 追溯 + 需复核引用）
        pa.click("button:has-text('终稿检索与引用')")
        pa.wait_for_selector(".search-modal")
        pa.fill(".search-row input", "不同意")
        pa.click(".search-row button:has-text('检索')")
        pa.wait_for_timeout(700)
        pa.locator(".result-card button:has-text('追溯')").first.click()
        pa.wait_for_timeout(700)
        pa.screenshot(path=f"{OUT}/c4-caption-search.png")
        pa.click(".search-modal .modal-head button:has-text('关闭')")

        # 5. 私房字幕：受限房授权 + 甲见乙不见
        api(host, "POST", "/api/captions/reset")
        api(host, "POST", "/api/captions/sim/start", {"scenario": "room-leak"})
        host.wait_for_timeout(3200)
        host.screenshot(path=f"{OUT}/c5-caption-rooms.png")
        pa.screenshot(path=f"{OUT}/c6-caption-restricted.png")

        b.close()
    print("captured caption screenshots")


if __name__ == "__main__":
    main()
