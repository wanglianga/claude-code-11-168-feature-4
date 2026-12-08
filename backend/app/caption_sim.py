"""模拟事件推进器：把场景脚本按真实时钟逐条注入统一摄入规则。

不是“播放一份固定终稿”：每个场景只是一张 (时刻, 片段事件) 表，推进器按墙钟
（可暂停/单步）把事件逐条送进 captions.ingest_event，走与手工录入完全相同的
单调修订/乱序/重复/终稿/缺口规则。初显次数、更正次数、首次可读时间全部由
摄入结果现算（见 captions.caption_stats / fragment.first_readable_at）。
"""
import threading
import time

from . import captions, db
from .state_helpers import Err, meeting

SIM_LABEL = "识别模拟端"

_lock = threading.RLock()
_players: dict[str, dict] = {}


# ------------------------------------------------------------------ scenarios
def _ev(room_key, speaker_key, no, start, end, rev, status, text):
    return {"room": room_key, "speaker": speaker_key, "no": no, "start": start,
            "end": end, "rev": rev, "status": status, "text": text}


def _sample10(ctx):
    """样例：同一片段第 0 秒临时「延期15天」，第 3 秒终稿「延期50天」，连续 10 段。
    临时稿先行协议下应得 10 次初显 + 10 次更正，首次可读时间 ≈ i*4s。"""
    steps = []
    for i in range(10):
        base = i * 4000
        steps.append((base, _ev("MAIN", "sp1", i + 1, base, base + 2600, 0, "TEMP",
                                f"第{i + 1}项议程：供应商建议付款节点延期15天。")))
        steps.append((base + 3000, _ev("MAIN", "sp1", i + 1, base, base + 2600, 1, "FINAL",
                                       f"第{i + 1}项议程：供应商建议付款节点延期50天。")))
    return steps


def _out_of_order(ctx):
    """乱序旧修订 / 丢修订由终稿恢复 / 片段缺失缺口 / 迟到补入不插底。"""
    return [
        (0, _ev("MAIN", "sp1", 1, 0, 2200, 0, "TEMP", "第一句：预算保持不变。")),
        (900, _ev("MAIN", "sp1", 1, 0, 2200, 2, "FINAL", "第一句：预算核减两成。")),
        # 修订 1 丢失，由终稿直接恢复；随后迟到的修订 1 是乱序旧修订，只留痕。
        (1800, _ev("MAIN", "sp1", 1, 0, 2200, 1, "TEMP", "第一句：预算拟减一成。")),
        (2600, _ev("MAIN", "sp1", 3, 4200, 6400, 0, "TEMP", "第三句：评审时间不变。")),
        # 片段 2 缺失 → 时间缺口 + 自动补传请求。
        (3600, _ev("MAIN", "sp1", 3, 4200, 6400, 1, "FINAL", "第三句：评审提前一周。")),
        (4800, _ev("MAIN", "sp1", 2, 2200, 4200, 0, "FINAL", "第二句：迟到补入的旧句。")),
        # 片段 2 迟到填坑：按发言时间插到 1、3 之间，不插到队尾冒充正在说。
    ]


def _same_second(ctx):
    """同秒两说话人：显示按 (发言时间, 到达序) 稳定排列，次序不再变化。"""
    return [
        (0, _ev("MAIN", "sp1", 1, 5000, 7200, 0, "TEMP", "甲：同一秒开口的前半句。")),
        (300, _ev("MAIN", "sp2", 2, 5000, 7200, 0, "TEMP", "乙：同一秒也在发言。")),
        (1400, _ev("MAIN", "sp1", 1, 5000, 7200, 1, "FINAL", "甲：同秒开口，按到达序稳定排列。")),
        (1700, _ev("MAIN", "sp2", 2, 5000, 7200, 1, "FINAL", "乙：同秒发言，次序不再变化。")),
    ]


def _duplicate_final(ctx):
    """终稿重复：同一终稿多次到达，幂等忽略，不重显、不计更新。"""
    final = _ev("MAIN", "sp1", 1, 0, 2400, 1, "FINAL", "终稿：合同金额一百五十万元。")
    return [
        (0, _ev("MAIN", "sp1", 1, 0, 2400, 0, "TEMP", "临时：合同金额一百万元。")),
        (900, final),
        (1800, dict(final)),
        (2700, dict(final)),
    ]


def _post_final(ctx):
    """终稿后跳修订：更高修订不能越过已确认终稿直接当新终稿，后改另走勘误。"""
    return [
        (0, _ev("MAIN", "sp1", 1, 0, 2400, 0, "TEMP", "临时：违约金按 3% 计。")),
        (900, _ev("MAIN", "sp1", 1, 0, 2400, 1, "FINAL", "终稿：违约金按 5% 计。")),
        (1800, _ev("MAIN", "sp1", 1, 0, 2400, 2, "FINAL", "越权终稿：违约金按 8% 计。")),
        (2700, _ev("MAIN", "sp1", 1, 0, 2400, 2, "TEMP", "越权临时：违约金按 8% 计。")),
    ]


def _misattribution(ctx):
    """说话人被误认：模拟端把乙的话归给甲；之后由发言人提补正、字幕员勘误。"""
    return [
        (0, _ev("MAIN", "sp1", 1, 0, 2400, 0, "TEMP", "这笔款我不同意。")),
        (900, _ev("MAIN", "sp1", 1, 0, 2400, 1, "FINAL", "这笔款我不同意，请记录。")),
    ]


def _room_leak(ctx):
    """私房字幕：受限房内容只给被授权成员；主会场与受限房互不串会。"""
    return [
        (0, _ev("MAIN", "sp1", 1, 0, 2200, 0, "FINAL", "主会场：公开决议表决通过。")),
        (700, _ev("RESTRICTED", "sp1", 1, 0, 2200, 0, "TEMP", "受限房：内部底价八十万。")),
        (1600, _ev("RESTRICTED", "sp1", 1, 0, 2200, 1, "FINAL", "受限房：内部底价八十八万。")),
        (2500, _ev("MAIN", "sp1", 2, 3000, 5200, 0, "FINAL", "主会场：继续下一项议程。")),
    ]


SCENARIOS = {
    "sample10": {"label": "样例·十段延期更正", "build": _sample10,
                 "desc": "10 片段 ×（0s 临时「延期15天」→ 3s 终稿「延期50天」）："
                         "临时先行协议下 10 次初显 + 10 次更正"},
    "out-of-order": {"label": "乱序旧修订·缺失补入", "build": _out_of_order,
                     "desc": "丢修订由终稿恢复；乱序旧修订只留痕；片段 2 缺失出缺口，"
                             "迟到补入按发言时间插入"},
    "same-second": {"label": "同秒两说话人", "build": _same_second,
                    "desc": "两条片段发言起点相同，按到达序稳定排列"},
    "duplicate-final": {"label": "终稿重复", "build": _duplicate_final,
                        "desc": "同一终稿重复到达，幂等忽略"},
    "post-final": {"label": "终稿后跳修订", "build": _post_final,
                   "desc": "更高修订不能越过已确认终稿，被拒并提示走勘误"},
    "misattribution": {"label": "说话人被误认", "build": _misattribution,
                       "desc": "模拟端把发言归错人；随后由发言人提补正、字幕员勘误"},
    "room-leak": {"label": "私房字幕不串会", "build": _room_leak,
                  "desc": "受限房字幕仅授权成员可见，主会场与受限房互不串"},
}


# -------------------------------------------------------------------- player
def _ctx(mid: str) -> dict:
    users = db.q("SELECT * FROM users WHERE meeting_id=? AND status='ADMITTED' "
                 "ORDER BY joined_at", (mid,))
    participants = [u for u in users if u["role"] == "PARTICIPANT"]
    host = db.q1("SELECT * FROM users WHERE meeting_id=? AND role='HOST'", (mid,))
    sp1 = participants[0]["id"] if participants else host["id"]
    sp2 = participants[1]["id"] if len(participants) > 1 else (
        host["id"] if sp1 != host["id"] else sp1)
    return {"host": host, "participants": participants, "sp1": sp1, "sp2": sp2,
            "main": captions.ensure_main_room(mid)}


def _resolve(mid: str, ctx: dict, raw: list) -> list:
    steps = []
    restricted_id = None
    for at, e in raw:
        if e["room"] == "RESTRICTED":
            if restricted_id is None:
                room = db.q1("SELECT * FROM caption_rooms WHERE meeting_id=? "
                             "AND kind='RESTRICTED'", (mid,))
                if room is None:
                    room_id = captions.create_restricted_room(
                        mid, ctx["host"]["id"], "受限房·小会议室")["id"]
                else:
                    room_id = room["id"]
                restricted_id = room_id
                # 演示授权：第一位参会者可见受限房，其余成员不可见（验证不串会）。
                if ctx["participants"]:
                    captions.grant_room(mid, ctx["host"]["id"], room_id,
                                        ctx["participants"][0]["id"])
            room_id = restricted_id
        else:
            room_id = ctx["main"]
        steps.append({"at": at, "done": False, "event": {
            "room_id": room_id, "speaker_id": ctx[e["speaker"]],
            "fragment_no": e["no"], "start_ms": e["start"], "end_ms": e["end"],
            "revision": e["rev"], "status": e["status"], "text": e["text"]}})
    steps.sort(key=lambda s: s["at"])
    return steps


def start(mid: str, by_uid: str, name: str) -> dict:
    m = meeting(mid)
    if m is None or m["ended"]:
        raise Err(409, "会议不可用")
    if m["host_id"] != by_uid:
        raise Err(403, "只有主持人可以推进模拟事件")
    if name not in SCENARIOS:
        raise Err(404, "未知场景")
    stop(mid)
    ctx = _ctx(mid)
    steps = _resolve(mid, ctx, SCENARIOS[name]["build"](ctx))
    with _lock:
        _players[mid] = {
            "name": name, "steps": steps, "clock": 0.0, "last": time.time(),
            "paused": False, "running": True, "injected": 0,
            "total_ms": steps[-1]["at"] if steps else 0,
            "by": by_uid,
        }
    db.commit()
    from .events import publish

    publish(mid, "caption_sim", {"scenario": name, "running": True})
    return status(mid)


def _player(mid: str) -> dict:
    with _lock:
        p = _players.get(mid)
    if p is None:
        raise Err(409, "当前没有正在推进的场景")
    return p


def pause(mid: str, by_uid: str, on: bool) -> dict:
    m = meeting(mid)
    if m is None or m["host_id"] != by_uid:
        raise Err(403, "只有主持人可以控制推进")
    p = _player(mid)
    with _lock:
        p["paused"] = on
        p["last"] = time.time()
    db.commit()
    from .events import publish

    publish(mid, "caption_sim", {"scenario": p["name"], "paused": on})
    return status(mid)


def step(mid: str, by_uid: str) -> dict:
    """单步：立即注入下一条待注入事件（不等时钟）。"""
    m = meeting(mid)
    if m is None or m["host_id"] != by_uid:
        raise Err(403, "只有主持人可以控制推进")
    p = _player(mid)
    nxt = None
    with _lock:
        for s in p["steps"]:
            if not s["done"]:
                nxt = s
                break
    if nxt is None:
        return status(mid)
    _inject(mid, p, nxt)
    with _lock:
        p["clock"] = max(p["clock"], nxt["at"])
        p["last"] = time.time()
    return status(mid)


def stop(mid: str) -> None:
    with _lock:
        _players.pop(mid, None)


def _inject(mid: str, p: dict, s: dict) -> None:
    e = s["event"]
    try:
        captions.ingest_event(
            mid, room_id=e["room_id"], source_kind="SIMULATOR", source_label=SIM_LABEL,
            posted_by=p["by"], speaker_id=e["speaker_id"], fragment_no=e["fragment_no"],
            start_ms=e["start_ms"], end_ms=e["end_ms"], revision=e["revision"],
            status=e["status"], text=e["text"])
    except Err:
        pass  # 场景事件本身合法；防御性忽略，留痕在事件流之外不发生
    with _lock:
        s["done"] = True
        p["injected"] += 1
        if all(x["done"] for x in p["steps"]):
            p["running"] = False


def tick_all() -> None:
    now_ = time.time()
    for mid, p in list(_players.items()):
        with _lock:
            if not p["running"] or p["paused"]:
                p["last"] = now_
                continue
            p["clock"] += (now_ - p["last"]) * 1000.0
            p["last"] = now_
            due = [s for s in p["steps"] if not s["done"] and s["at"] <= p["clock"]]
        for s in due:
            _inject(mid, p, s)


def status(mid: str) -> dict:
    with _lock:
        p = _players.get(mid)
        if p is None:
            return {"running": False, "scenario": None}
        return {"running": p["running"], "paused": p["paused"], "scenario": p["name"],
                "scenarioLabel": SCENARIOS[p["name"]]["label"],
                "clockMs": int(p["clock"]), "totalMs": p["total_ms"],
                "injected": p["injected"], "total": len(p["steps"])}


async def ticker():
    import asyncio

    while True:
        await asyncio.sleep(0.25)
        await asyncio.to_thread(tick_all)
