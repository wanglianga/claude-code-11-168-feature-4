"""实时字幕与更正办理 — 真实浏览器 E2E（需后端已启动于 127.0.0.1:8000）。

覆盖：临时稿先行显示与更正徽标、统计从事件算、临时引用确认与需复核、乱序旧
修订留痕、缺失缺口与迟到补入、同秒两说话人稳定序、终稿重复幂等、终稿后跳修
订被拒、说话人被误认的补正与勘误、私房字幕不串会、中途撤成员权、终稿检索引
用页、字幕员手动录入。
"""
import os
import re
import sys

import requests
from playwright.sync_api import sync_playwright

BASE = os.environ.get("E2E_BASE", "http://127.0.0.1:8000")
RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + ((" — " + str(detail)) if detail else ""))
    return bool(cond)


def invite_code(page):
    txt = page.inner_text(".meeting-meta .sub")
    m = re.search(r"邀请码\s*([A-Z0-9]+)", txt)
    return m.group(1) if m else None


def api(page, method, path, **kw):
    body = kw.get("json")
    js = """async ({method,path,body}) => {
      const init = {method, headers:{'Content-Type':'application/json'}, credentials:'same-origin'};
      if (body !== null && body !== undefined) init.body = JSON.stringify(body);
      const r = await fetch(path, init);
      let data = null; try { data = await r.json(); } catch(e) {}
      return {status: r.status, data};
    }"""
    res = page.evaluate(js, {"method": method, "path": path, "body": body})
    if isinstance(res.get("data"), dict) and res["data"].get("ok") is True:
        res["data"] = res["data"].get("data")
    return res


def caps(page):
    return api(page, "GET", "/api/me")["data"]["captions"]


def lines_text(page):
    return [l["text"] for l in caps(page)["lines"]]


def main():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"])
        host_ctx = browser.new_context(viewport={"width": 1500, "height": 1000})
        pa_ctx = browser.new_context(viewport={"width": 1500, "height": 1000})
        pb_ctx = browser.new_context(viewport={"width": 1500, "height": 1000})
        host, pa, pb = host_ctx.new_page(), pa_ctx.new_page(), pb_ctx.new_page()
        for p in (host, pa, pb):
            p.on("pageerror", lambda e: print("PAGEERR:", str(e)[:200]))

        # ---- 0. 会议：主持人 + 甲、乙入场
        host.goto(BASE)
        host.click(".tabs button:has-text('发起会议')")
        host.fill("input[placeholder='产品评审会']", "字幕演示会")
        host.click(".lobby-card button.primary")
        host.wait_for_selector(".app-header", timeout=15000)
        code = invite_code(host)
        for page, name in ((pa, "甲"), (pb, "乙")):
            page.goto(BASE)
            page.fill("input[placeholder='例如 R1A2B3']", code)
            page.fill("input[placeholder='参会者姓名']", name)
            page.click(".lobby-card button.primary")
            page.wait_for_function("() => document.body.innerText.includes('等待')", timeout=15000)
            host.wait_for_selector(f".member:has-text('{name}')", timeout=10000)
            host.click(f".member:has-text('{name}') button:has-text('批准入场')")
            page.wait_for_selector(".caption-bar", timeout=15000)
        check("三人进入房间，字幕栏就绪", host.locator(".caption-bar").count() == 1)

        # ---- 1. 样例场景：临时稿先行 + 终稿更正（真实时钟推进）
        host.select_option(".sim-panel select", "sample10")
        host.click("button:has-text('▶ 开始')")
        host.wait_for_selector(".caption-line .cap-badge.temp", timeout=8000)
        check("临时稿先行：0 秒即可读且显著标临时", "延期15天" in host.inner_text(".caption-lines"))
        host.wait_for_selector(".caption-line .cap-badge.final", timeout=12000)
        check("3 秒终稿替换临时：延期50天", "延期50天" in host.inner_text(".caption-lines"))
        check("更正徽标出现", host.locator(".cap-badge.corrected").count() >= 1)
        check("首次可读时间逐段展示", host.locator(".cap-first").count() >= 1)
        check("模拟声明可见", "不作为实际录音证明" in host.inner_text(".caption-bar"))
        # 等片段 2 临时稿出现后暂停，消除引用竞态
        host.wait_for_function("() => document.querySelectorAll('.caption-line').length >= 2",
                               timeout=12000)
        host.click("button:has-text('⏸ 暂停')")
        host.wait_for_timeout(400)
        st = caps(host)["stats"]
        check("统计从事件算：初显/更正随事件增长", st["firstDisplays"] >= 2 and st["corrections"] >= 1, st)

        # ---- 2. 引用临时稿：先确认；恢复推进终稿到达后引用标需复核且原文不变
        pa.wait_for_function("() => document.querySelectorAll('.caption-line').length >= 2",
                             timeout=10000)
        pa.locator(".caption-line", has_text="延期15天").first.locator("button:has-text('引用')").click()
        pa.wait_for_selector(".modal.narrow", timeout=5000)
        check("引用临时稿需先确认", "临时" in pa.inner_text(".modal.narrow"))
        pa.click("button:has-text('仍要引用（带临时标记）')")
        pa.wait_for_timeout(600)
        cits = caps(pa)["citations"]
        check("临时引用已存且带 TEMP 状态", len(cits) == 1 and cits[0]["status"] == "TEMP", cits)
        cited_text = cits[0]["text"]
        host.click("button:has-text('继续')")
        pa.wait_for_function(
            "() => document.querySelectorAll('.cap-badge.final').length >= 2", timeout=15000)
        pa.wait_for_timeout(800)
        cits = caps(pa)["citations"]
        check("终稿到达后引用标需复核", cits[0]["needsReview"] is True)
        check("引用文本不被悄悄改掉", cits[0]["text"] == cited_text, cits[0]["text"])

        # ---- 3. 终稿检索引用页
        pa.click("button:has-text('终稿检索与引用')")
        pa.wait_for_selector(".search-modal", timeout=5000)
        pa.fill(".search-row input", "延期")
        pa.click(".search-row button:has-text('检索')")
        pa.wait_for_timeout(700)
        check("检索页只列终稿（含已勘误）", pa.locator(".result-card").count() >= 1)
        check("我的引用显示需复核", pa.locator(".citation.needs-review").count() == 1)
        pa.click(".search-modal .modal-head button:has-text('关闭')")

        # ---- 4. 乱序旧修订 / 缺失缺口 / 迟到补入
        api(host, "POST", "/api/captions/reset")
        api(host, "POST", "/api/captions/sim/start", json={"scenario": "out-of-order"})
        host.wait_for_selector(".caption-gap", timeout=9000)
        check("片段缺失显示时间缺口并请求补传", "已请求补传" in host.inner_text(".caption-gap"))
        host.wait_for_selector(".cap-badge.late", timeout=9000)
        check("迟到片段补入（不插队尾冒充正在说）", "补入" in host.inner_text(".caption-lines"))
        starts = [l["startMs"] for l in caps(host)["lines"]]
        check("补入片段按发言时间插入排序位", starts == sorted(starts), starts)
        check("乱序旧修订在事件留痕中", "乱序旧修订" in host.inner_text(".event-feed"))
        st = caps(host)["stats"]
        check("乱序旧修订不计显示更新", st["stale"] >= 1, st)

        # ---- 5. 同秒两说话人：稳定序
        api(host, "POST", "/api/captions/reset")
        api(host, "POST", "/api/captions/sim/start", json={"scenario": "same-second"})
        host.wait_for_function(
            "() => document.querySelectorAll('.caption-line').length >= 2", timeout=9000)
        host.wait_for_timeout(2500)
        spk = [(l["speakerName"], l["startMs"]) for l in caps(host)["lines"]]
        check("同秒两说话人按到达序稳定排列",
              spk[0][1] == spk[1][1] == 5000 and spk[0][0] == "甲" and spk[1][0] == "乙", spk)

        # ---- 6. 终稿重复：幂等
        api(host, "POST", "/api/captions/reset")
        api(host, "POST", "/api/captions/sim/start", json={"scenario": "duplicate-final"})
        host.wait_for_timeout(3800)
        st = caps(host)["stats"]
        check("终稿重复幂等：重复不计更新", st["duplicates"] == 2 and st["corrections"] == 1, st)
        check("事件留痕含重复判定", "重复" in host.inner_text(".event-feed"))

        # ---- 7. 终稿后跳修订：拒绝，须走勘误
        api(host, "POST", "/api/captions/reset")
        api(host, "POST", "/api/captions/sim/start", json={"scenario": "post-final"})
        host.wait_for_timeout(3600)
        st = caps(host)["stats"]
        check("更高修订不能越过终稿：被拒绝", st["rejected"] >= 2, st)
        check("显示仍是已确认终稿", any("违约金按 5%" in t for t in lines_text(host)))
        check("留痕提示走勘误", "勘误" in host.inner_text(".event-feed"))

        # ---- 8. 说话人被误认：乙提补正 → 字幕员批准 → 勘误改归属
        api(host, "POST", "/api/captions/reset")
        api(host, "POST", "/api/captions/sim/start", json={"scenario": "misattribution"})
        host.wait_for_function("() => document.querySelectorAll('.caption-line').length >= 1",
                               timeout=9000)
        pb.wait_for_function("() => document.querySelectorAll('.caption-line').length >= 1",
                             timeout=9000)
        pb.wait_for_timeout(1200)
        pb.locator(".caption-line", has_text="这笔款我不同意").first.locator(
            "button:has-text('纠错')").click()
        pb.wait_for_selector(".req-form", timeout=5000)
        pb_id = api(pb, "GET", "/api/me")["data"]["me"]["id"]
        pb.select_option(".req-form select", value=pb_id)  # 乙认领（按 value 选择）
        pb.fill(".req-form input[placeholder^='依据']", "会议记录 12:03 可证是我说的")
        pb.click(".req-form button:has-text('提交补正请求')")
        host.wait_for_selector(".req-card", timeout=8000)
        check("字幕员看到原片段与依据", "会议记录 12:03" in host.inner_text(".req-card"))
        host.click(".req-card button:has-text('批准')")
        host.wait_for_timeout(1200)
        ln = caps(host)["lines"][0]
        check("勘误后发言人改为乙", ln["speakerName"] == "乙", ln["speakerName"])
        check("已勘误徽标", host.locator(".cap-badge.errata").count() >= 1)
        hist = api(host, "GET", f"/api/captions/fragments/{ln['id']}/history")["data"]
        check("原归属可追（甲→乙）",
              hist["errata"][0]["oldSpeaker"] == "甲" and hist["errata"][0]["newSpeaker"] == "乙")

        # ---- 9. 私房字幕不串会 + 中途撤成员权
        api(host, "POST", "/api/captions/reset")
        api(host, "POST", "/api/captions/sim/start", json={"scenario": "room-leak"})
        host.wait_for_timeout(3200)
        check("授权成员（甲）可见受限房字幕", any("内部底价" in t for t in lines_text(pa)))
        check("未授权成员（乙）不见受限房字幕", all("内部底价" not in t for t in lines_text(pb)))
        check("乙仍可见主会场字幕", any("公开决议" in t for t in lines_text(pb)))
        host.click(".room-card .room-member:has-text('甲') button:has-text('撤权')")
        pa.wait_for_timeout(1500)
        check("中途撤权后甲不再见受限房字幕", all("内部底价" not in t for t in lines_text(pa)))

        # ---- 10. 字幕员手动录入（与模拟端同一摄入规则）
        api(host, "POST", "/api/captions/reset")
        host.click(".manual-entry summary")
        pa_id = api(pa, "GET", "/api/me")["data"]["me"]["id"]
        host.select_option(".manual-grid select >> nth=0", value=pa_id)
        host.fill(".manual-grid label:has-text('片段号') input", "1")
        host.fill(".manual-grid label:has-text('开始 ms') input", "0")
        host.fill(".manual-grid label:has-text('结束 ms') input", "2000")
        host.fill(".manual-grid label:has-text('修订序') input", "0")
        host.fill(".manual-grid label:has-text('文本') input", "字幕员手记：手工录入的一句。")
        host.click(".manual-grid button:has-text('录入事件')")
        host.wait_for_timeout(1000)
        check("字幕员手动录入即时上屏", any("手工录入" in t for t in lines_text(host)))

        browser.close()

    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    if failed:
        print("FAILED:", failed)
        sys.exit(1)


if __name__ == "__main__":
    main()
