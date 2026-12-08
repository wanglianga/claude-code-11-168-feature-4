"""实时字幕与更正办理 — 规则测试。

覆盖：样例场景统计（10 初显 + 10 更正）、乱序旧修订、丢修订由终稿恢复、
同秒两说话人稳定序、终稿重复幂等、终稿后跳修订拒绝、勘误替代关系与原终稿
可追、缺失片段缺口与补传、迟到片段不插底、引用快照不被后改、私房不串会、
中途撤权、字幕员权限、普通参会者不能代别人确认。
"""
import pytest

from app import db  # noqa: E402


@pytest.fixture()
def croom(app_client):
    """会议：主持人 + 已入场参会者 甲、乙。"""
    app, c = app_client
    r = c.post("/api/meetings", json={"title": "字幕会"})
    code = r.json()["data"]["meeting"]["inviteCode"]
    from fastapi.testclient import TestClient

    pa = TestClient(app)
    pa.post("/api/join", json={"inviteCode": code, "name": "甲"})
    pa_id = pa.get("/api/me").json()["data"]["me"]["id"]
    pb = TestClient(app)
    pb.post("/api/join", json={"inviteCode": code, "name": "乙"})
    pb_id = pb.get("/api/me").json()["data"]["me"]["id"]
    c.post(f"/api/members/{pa_id}/approve")
    c.post(f"/api/members/{pb_id}/approve")
    me = c.get("/api/me").json()["data"]
    main_room = me["captions"]["rooms"][0]["id"]
    return {"host": c, "pa": pa, "pb": pb, "pa_id": pa_id, "pb_id": pb_id,
            "host_id": me["me"]["id"], "room": main_room, "code": code}


def ev(client, room, speaker, no, start, end, rev, status, text, kind="CAPTIONER"):
    return client.post("/api/captions/events", json={
        "roomId": room, "sourceKind": kind, "speakerId": speaker, "fragmentNo": no,
        "startMs": start, "endMs": end, "revision": rev, "status": status, "text": text})


def caps(client):
    return client.get("/api/me").json()["data"]["captions"]


# ------------------------------------------------------------------ 样例场景
def test_sample10_counts_from_events(croom):
    """样例：10 片段 × (0s 临时 → 3s 终稿)。临时先行协议：10 次初显 + 10 次更正，
    数字从事件流现算，首次可读时间逐片段来自首个被应用事件。"""
    c = croom["host"]
    r = c.post("/api/captions/sim/start", json={"scenario": "sample10"})
    assert r.status_code == 200, r.json()
    for _ in range(20):  # 10 TEMP + 10 FINAL，逐条真实注入
        c.post("/api/captions/sim/step")
    cp = caps(c)
    st = cp["stats"]
    assert st["fragments"] == 10 and st["applied"] == 20
    assert st["firstDisplays"] == 10 and st["corrections"] == 10
    lines = cp["lines"]
    assert len(lines) == 10
    for i, ln in enumerate(lines):
        assert ln["firstStatus"] == "TEMP"          # 临时先行：0 秒即可读
        assert ln["status"] == "FINAL"
        assert "延期50天" in ln["text"]              # 终稿替换临时
        assert ln["updates"] == 2                    # 初显 + 终稿更正
        assert ln["startMs"] == i * 4000
    # 首次可读时间来自事件：逐片段递增且与事件流一致
    firsts = [ln["firstReadableAt"] for ln in lines]
    assert firsts == sorted(firsts)
    evs = cp["events"]
    for ln in lines:
        first_ev = min(e["recvAt"] for e in evs if e["fragmentNo"] == ln["fragmentNo"])
        assert abs(first_ev - ln["firstReadableAt"]) < 1e-6


def test_sample10_final_text_replaces_temp(croom):
    c = croom["host"]
    c.post("/api/captions/sim/start", json={"scenario": "sample10"})
    c.post("/api/captions/sim/step")  # 片段1 TEMP
    cp = caps(c)
    assert cp["lines"][0]["text"].endswith("延期15天。")
    assert cp["lines"][0]["status"] == "TEMP"
    c.post("/api/captions/sim/step")  # 片段1 FINAL
    cp = caps(c)
    assert cp["lines"][0]["text"].endswith("延期50天。")
    assert cp["lines"][0]["status"] == "FINAL"
    assert cp["lines"][0]["finalText"].endswith("延期50天。")


# ------------------------------------------------------------------ 摄入规则
def test_out_of_order_revision_is_stale(croom):
    c, room, sp = croom["host"], croom["room"], croom["pa_id"]
    assert ev(c, room, sp, 1, 0, 2000, 0, "TEMP", "初稿：预算不变。").json()["data"]["verdict"] == "APPLIED"
    assert ev(c, room, sp, 1, 0, 2000, 2, "FINAL", "终稿：预算核减两成。").json()["data"]["verdict"] == "APPLIED"
    r = ev(c, room, sp, 1, 0, 2000, 1, "TEMP", "乱序旧修订：预算拟减一成。")
    assert r.json()["data"]["verdict"] == "STALE"
    ln = caps(c)["lines"][0]
    assert ln["text"] == "终稿：预算核减两成。"
    assert ln["updates"] == 2  # 乱序旧修订不计显示更新


def test_lost_revision_recovered_by_final(croom):
    c, room, sp = croom["host"], croom["room"], croom["pa_id"]
    ev(c, room, sp, 1, 0, 2000, 0, "TEMP", "临时：金额一百万。")
    r = ev(c, room, sp, 1, 0, 2000, 2, "FINAL", "终稿：金额一百五十万。")
    data = r.json()["data"]
    assert data["verdict"] == "APPLIED" and "未到达" in (data["reason"] or "")
    ln = caps(c)["lines"][0]
    assert ln["status"] == "FINAL" and ln["text"] == "终稿：金额一百五十万。"


def test_same_second_two_speakers_stable_order(croom):
    c, room = croom["host"], croom["room"]
    a, b = croom["pa_id"], croom["pb_id"]
    ev(c, room, a, 1, 5000, 7000, 0, "TEMP", "甲同秒。")
    ev(c, room, b, 2, 5000, 7000, 0, "TEMP", "乙同秒。")
    lines = caps(c)["lines"]
    assert [(l["speakerId"], l["fragmentNo"]) for l in lines] == [(a, 1), (b, 2)]
    # 再到的修订不改变既有排序
    ev(c, room, b, 2, 5000, 7000, 1, "FINAL", "乙同秒终稿。")
    ev(c, room, a, 1, 5000, 7000, 1, "FINAL", "甲同秒终稿。")
    lines = caps(c)["lines"]
    assert [(l["speakerId"], l["fragmentNo"]) for l in lines] == [(a, 1), (b, 2)]


def test_duplicate_final_is_idempotent(croom):
    c, room, sp = croom["host"], croom["room"], croom["pa_id"]
    ev(c, room, sp, 1, 0, 2000, 0, "TEMP", "临时：金额一百万。")
    ev(c, room, sp, 1, 0, 2000, 1, "FINAL", "终稿：金额一百五十万。")
    r = ev(c, room, sp, 1, 0, 2000, 1, "FINAL", "终稿：金额一百五十万。")
    assert r.json()["data"]["verdict"] == "DUPLICATE"
    cp = caps(c)
    assert len(cp["lines"]) == 1 and cp["lines"][0]["updates"] == 2
    assert cp["stats"]["duplicates"] == 1


def test_post_final_revision_rejected(croom):
    """同段更高修订不能越过已确认终稿直接当新终稿。"""
    c, room, sp = croom["host"], croom["room"], croom["pa_id"]
    ev(c, room, sp, 1, 0, 2000, 0, "TEMP", "临时：违约金 3%。")
    ev(c, room, sp, 1, 0, 2000, 1, "FINAL", "终稿：违约金 5%。")
    r = ev(c, room, sp, 1, 0, 2000, 2, "FINAL", "越权终稿：违约金 8%。")
    d = r.json()["data"]
    assert d["verdict"] == "REJECTED" and "勘误" in d["reason"]
    ln = caps(c)["lines"][0]
    assert ln["text"] == "终稿：违约金 5%。" and ln["updates"] == 2


def test_gap_and_late_fill_position(croom):
    """片段缺失 → 时间缺口 + 自动补传请求；迟到片段填坑并按发言时间插入，
    不插到队尾冒充正在说；缺口不用邻句拼新话。"""
    c, room, sp = croom["host"], croom["room"], croom["pa_id"]
    ev(c, room, sp, 1, 0, 2000, 0, "FINAL", "第一句。")
    ev(c, room, sp, 3, 4000, 6000, 0, "FINAL", "第三句。")
    cp = caps(c)
    assert len(cp["gaps"]) == 1 and cp["gaps"][0]["fragmentNo"] == 2
    assert cp["gaps"][0]["retransmitRequested"] >= 1  # 已自动请求补传
    # 迟到补入
    ev(c, room, sp, 2, 2000, 4000, 0, "FINAL", "第二句（迟到）。")
    cp = caps(c)
    assert cp["gaps"] == []  # 缺口已填平
    assert [l["fragmentNo"] for l in cp["lines"]] == [1, 2, 3]  # 按发言时间插入
    assert cp["lines"][1]["late"] is True


def test_retransmit_request(croom):
    c, room, sp = croom["host"], croom["room"], croom["pa_id"]
    ev(c, room, sp, 2, 1000, 2000, 0, "TEMP", "第二段先到。")
    gap = caps(c)["gaps"][0]
    r = c.post(f"/api/captions/gaps/{gap['id']}/retransmit")
    assert r.status_code == 200
    assert caps(c)["gaps"][0]["retransmitRequested"] == 2


# ------------------------------------------------------------------ 更正办理
def _final_fragment(c, room, sp, no=1, text="终稿：延期50天。"):
    ev(c, room, sp, no, 0, 2000, 0, "FINAL", text)
    return caps(c)["lines"][0]


def test_errata_replaces_and_keeps_original(croom):
    """终稿后批准更正 → 勘误（替代关系），原终稿仍可追。"""
    c, room, sp = croom["host"], croom["room"], croom["pa_id"]
    frag = _final_fragment(c, room, sp)
    r = croom["pa"].post("/api/captions/requests", json={
        "fragmentId": frag["id"], "kind": "CONTENT", "detail": "数字报错",
        "proposedText": "勘误：延期15天。", "basis": "发言人当场更口并复核记录"})
    assert r.status_code == 200, r.json()
    rid = r.json()["data"]["id"]
    r = c.post(f"/api/captions/requests/{rid}/resolve", json={"approve": True, "note": "已核"})
    assert r.status_code == 200
    ln = caps(c)["lines"][0]
    assert ln["text"] == "勘误：延期15天。"       # 替代后文本
    assert ln["finalText"] == "终稿：延期50天。"   # 原终稿仍可追
    assert ln["errataId"]
    hist = c.get(f"/api/captions/fragments/{frag['id']}/history").json()["data"]
    assert hist["errata"][0]["oldText"] == "终稿：延期50天。"
    assert hist["errata"][0]["newText"] == "勘误：延期15天。"


def test_misattribution_speaker_errata(croom):
    """说话人被误认：归属甲的话实为乙说 → 乙提补正 → 字幕员勘误改归属。"""
    c, room = croom["host"], croom["room"]
    a, b = croom["pa_id"], croom["pb_id"]
    frag = _final_fragment(c, room, a, text="这笔款我不同意。")
    r = croom["pb"].post("/api/captions/requests", json={
        "fragmentId": frag["id"], "kind": "SPEAKER", "detail": "这句话是我说的，被误认给甲",
        "proposedSpeakerId": b, "basis": "会议录音 12:03 可证"})
    assert r.status_code == 200, r.json()
    rid = r.json()["data"]["id"]
    c.post(f"/api/captions/requests/{rid}/resolve", json={"approve": True})
    ln = caps(c)["lines"][0]
    assert ln["speakerId"] == b and ln["speakerName"] == "乙"
    hist = c.get(f"/api/captions/fragments/{frag['id']}/history").json()["data"]
    assert hist["errata"][0]["oldSpeaker"] == "甲" and hist["errata"][0]["newSpeaker"] == "乙"


def test_request_rules_who_may_file(croom):
    """普通参会者不能代别人确认说了什么。"""
    c, room = croom["host"], croom["room"]
    a, b = croom["pa_id"], croom["pb_id"]
    frag = _final_fragment(c, room, a)
    # 乙替甲的话提内容补正 → 403
    r = croom["pb"].post("/api/captions/requests", json={
        "fragmentId": frag["id"], "kind": "CONTENT", "proposedText": "替别人改口",
        "basis": "道听途说"})
    assert r.status_code == 403
    # 第三方提发言人纠错（既非被归属人也非认领人）→ 403
    r = croom["pb"].post("/api/captions/requests", json={
        "fragmentId": frag["id"], "kind": "SPEAKER", "proposedSpeakerId": a,
        "basis": "我猜的"})
    assert r.status_code == 403
    # 无依据 → 400
    r = croom["pa"].post("/api/captions/requests", json={
        "fragmentId": frag["id"], "kind": "CONTENT", "proposedText": "改口", "basis": ""})
    assert r.status_code == 400


def test_only_captioner_resolves(croom):
    c, room, sp = croom["host"], croom["room"], croom["pa_id"]
    frag = _final_fragment(c, room, sp)
    rid = croom["pa"].post("/api/captions/requests", json={
        "fragmentId": frag["id"], "kind": "CONTENT", "proposedText": "勘误文本",
        "basis": "依据"}).json()["data"]["id"]
    # 普通参会者不能办理
    r = croom["pb"].post(f"/api/captions/requests/{rid}/resolve", json={"approve": True})
    assert r.status_code == 403
    # 授字幕员后可办理
    c.post("/api/captions/captioner", json={"userId": croom["pb_id"], "on": True})
    r = croom["pb"].post(f"/api/captions/requests/{rid}/resolve", json={"approve": True})
    assert r.status_code == 200


def test_pre_final_correction_becomes_revision(croom):
    """终稿前批准补正 → 记为字幕员新修订（不是勘误）。"""
    c, room, sp = croom["host"], croom["room"], croom["pa_id"]
    ev(c, room, sp, 1, 0, 2000, 0, "TEMP", "临时：延期15天。")
    frag = caps(c)["lines"][0]
    rid = croom["pa"].post("/api/captions/requests", json={
        "fragmentId": frag["id"], "kind": "CONTENT", "proposedText": "临时：延期50天。",
        "basis": "发言人更口"}).json()["data"]["id"]
    c.post(f"/api/captions/requests/{rid}/resolve", json={"approve": True})
    ln = caps(c)["lines"][0]
    assert ln["text"] == "临时：延期50天。" and ln["status"] == "TEMP"
    assert ln["errataId"] is None


# --------------------------------------------------------------------- 引用
def test_citation_snapshot_never_changes(croom):
    """引用保存当时文本与状态；后续更正只打「需复核」，不悄悄改已发出的说明。"""
    c, room, sp = croom["host"], croom["room"], croom["pa_id"]
    ev(c, room, sp, 1, 0, 2000, 0, "TEMP", "临时：延期15天。")
    frag = caps(c)["lines"][0]
    ct = c.post("/api/captions/citations", json={"fragmentId": frag["id"]}).json()["data"]
    assert ct["status"] == "TEMP" and "延期15天" in ct["text"]  # 临时引用带显著状态
    # 终稿到达 → 引用文本不变，只标记需复核
    ev(c, room, sp, 1, 0, 2000, 1, "FINAL", "终稿：延期50天。")
    mine = [x for x in caps(c)["citations"] if x["id"] == ct["id"]][0]
    assert mine["text"] == ct["text"] and mine["needsReview"] is True
    # 勘误 → 再次确认仍不改原文
    rid = croom["pa"].post("/api/captions/requests", json={
        "fragmentId": frag["id"], "kind": "CONTENT", "proposedText": "勘误：延期5天。",
        "basis": "复核"}).json()["data"]["id"]
    c.post(f"/api/captions/requests/{rid}/resolve", json={"approve": True})
    mine = [x for x in caps(c)["citations"] if x["id"] == ct["id"]][0]
    assert mine["text"] == ct["text"] and mine["needsReview"] is True


def test_citation_of_final_has_final_status(croom):
    c, room, sp = croom["host"], croom["room"], croom["pa_id"]
    frag = _final_fragment(c, room, sp)
    ct = c.post("/api/captions/citations", json={"fragmentId": frag["id"]}).json()["data"]
    assert ct["status"] == "FINAL"


# ------------------------------------------------------------------ 可见范围
def test_restricted_room_isolation(croom):
    """私房字幕不串会：受限房内容仅授权成员可见。"""
    c, room = croom["host"], croom["room"]
    a, b = croom["pa_id"], croom["pb_id"]
    rid = c.post("/api/captions/rooms", json={"label": "受限房"}).json()["data"]["id"]
    c.post(f"/api/captions/rooms/{rid}/grant", json={"userId": a})
    ev(c, rid, a, 1, 0, 2000, 0, "FINAL", "受限房：内部底价八十万。")
    ev(c, room, a, 1, 0, 2000, 0, "FINAL", "主会场：公开决议。")
    la = caps(croom["pa"])["lines"]
    lb = caps(croom["pb"])["lines"]
    assert any("内部底价" in l["text"] for l in la)          # 授权者可见
    assert all("内部底价" not in l["text"] for l in lb)      # 未授权者不可见
    assert any("公开决议" in l["text"] for l in lb)          # 主会场不受影响
    # 乙的事件流里也没有受限房留痕
    assert all("内部底价" not in e["text"] for e in caps(croom["pb"])["events"])


def test_mid_meeting_revoke(croom):
    """中途撤成员权：撤权后该房字幕立即从对方快照消失。"""
    c = croom["host"]
    a = croom["pa_id"]
    rid = c.post("/api/captions/rooms", json={"label": "受限房"}).json()["data"]["id"]
    c.post(f"/api/captions/rooms/{rid}/grant", json={"userId": a})
    ev(c, rid, a, 1, 0, 2000, 0, "FINAL", "受限房内容一。")
    assert any("受限房内容一" in l["text"] for l in caps(croom["pa"])["lines"])
    c.post(f"/api/captions/rooms/{rid}/revoke", json={"userId": a})
    ev(c, rid, a, 2, 2000, 4000, 0, "FINAL", "受限房内容二。")
    la = caps(croom["pa"])["lines"]
    assert all("受限房" not in l["text"] for l in la)  # 新旧内容都不可见


def test_waiting_member_sees_no_captions(croom, app_client):
    from fastapi.testclient import TestClient

    app, _ = app_client
    pw = TestClient(app)
    pw.post("/api/join", json={"inviteCode": croom["code"], "name": "丙"})
    c, room, sp = croom["host"], croom["room"], croom["pa_id"]
    ev(c, room, sp, 1, 0, 2000, 0, "FINAL", "主会场内容。")
    cp = caps(pw)
    assert cp["lines"] == [] and cp["rooms"] == []


# --------------------------------------------------------------------- 权限
def test_event_source_permissions(croom):
    room = croom["room"]
    # 普通参会者不能录入手字幕
    r = ev(croom["pa"], room, croom["pa_id"], 1, 0, 1000, 0, "TEMP", "x")
    assert r.status_code == 403
    # 普通参会者不能推模拟端事件
    r = ev(croom["pa"], room, croom["pa_id"], 1, 0, 1000, 0, "TEMP", "x", kind="SIMULATOR")
    assert r.status_code == 403
    # 字幕员可以录入手字幕
    croom["host"].post("/api/captions/captioner", json={"userId": croom["pa_id"], "on": True})
    r = ev(croom["pa"], room, croom["pa_id"], 1, 0, 1000, 0, "TEMP", "字幕员手记。")
    assert r.status_code == 200


def test_event_validation(croom):
    c, room, sp = croom["host"], croom["room"], croom["pa_id"]
    assert ev(c, room, sp, 0, 0, 1000, 0, "TEMP", "x").status_code == 400      # 片段号
    assert ev(c, room, sp, 1, 2000, 1000, 0, "TEMP", "x").status_code == 400  # 起止倒置
    assert ev(c, room, sp, 1, 0, 1000, -1, "TEMP", "x").status_code == 400    # 负修订
    assert ev(c, room, sp, 1, 0, 1000, 0, "TEMP", "  ").status_code == 400    # 空文本
    assert ev(c, room, sp, 1, 0, 1000, 0, "BAD", "x").status_code == 400      # 状态
    assert ev(c, room, croom["host_id"], 1, 0, 1000, 0, "TEMP", "主持人发言。").status_code == 200


def test_finals_search_and_visibility(croom):
    c, room, sp = croom["host"], croom["room"], croom["pa_id"]
    ev(c, room, sp, 1, 0, 2000, 0, "FINAL", "终稿：延期50天。")
    ev(c, room, sp, 2, 2000, 4000, 0, "TEMP", "临时：尚未终稿。")
    got = c.get("/api/captions/finals", params={"q": "延期"}).json()["data"]
    assert len(got) == 1 and got[0]["text"] == "终稿：延期50天。"
    # 乙（主会场成员）也能检索主会场终稿
    got = croom["pb"].get("/api/captions/finals", params={"q": "延期"}).json()["data"]
    assert len(got) == 1


def test_cross_meeting_isolation(croom, app_client):
    """字幕不串会：A 会的事件永不出现在 B 会；A 会重置不动 B 会的受限房授权。"""
    from fastapi.testclient import TestClient

    app, _ = app_client
    # B 会：独立主持人 + 成员
    host_b = TestClient(app)
    code_b = host_b.post("/api/meetings", json={"title": "B会"}).json()["data"]["meeting"]["inviteCode"]
    member_b = TestClient(app)
    member_b.post("/api/join", json={"inviteCode": code_b, "name": "B成员"})
    mb_id = member_b.get("/api/me").json()["data"]["me"]["id"]
    host_b.post(f"/api/members/{mb_id}/approve")
    room_b = host_b.post("/api/captions/rooms", json={"label": "B受限房"}).json()["data"]["id"]
    host_b.post(f"/api/captions/rooms/{room_b}/grant", json={"userId": mb_id})
    room_b_main = host_b.get("/api/me").json()["data"]["captions"]["rooms"][0]["id"]

    # A 会发事件；B 会看不到
    c, room_a = croom["host"], croom["room"]
    ev(c, room_a, croom["pa_id"], 1, 0, 2000, 0, "FINAL", "A会机密内容。")
    assert all("A会机密" not in l["text"] for l in caps(host_b)["lines"])
    assert all("A会机密" not in l["text"] for l in caps(member_b)["lines"])
    # B 会自己的内容 A 会也看不到
    ev(host_b, room_b_main, mb_id, 1, 0, 2000, 0, "FINAL", "B会内容。")
    assert all("B会内容" not in l["text"] for l in caps(c)["lines"])

    # A 会重置（含受限房清理）→ B 会授权与内容完好
    rid_a = c.post("/api/captions/rooms", json={"label": "A受限房"}).json()["data"]["id"]
    c.post(f"/api/captions/rooms/{rid_a}/grant", json={"userId": croom["pa_id"]})
    c.post("/api/captions/reset")
    cpb = caps(member_b)
    assert any(r["id"] == room_b for r in cpb["rooms"])
    assert any("B会内容" in l["text"] for l in cpb["lines"])
