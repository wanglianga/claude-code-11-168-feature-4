"""实时字幕与更正办理 — 状态机与显示协议（唯一一套：TEMP_FIRST 临时稿先行）。

显示协议（TEMP_FIRST）
  - 临时（TEMP）片段到达即显示，带显著「临时」标记；终稿（FINAL）到达替换并记一次更正；
  - 片段身份 = (meeting, room, fragment_no)，与屏幕行号无关；
    显示顺序 = (start_ms, arrival_seq)，同秒片段按服务端到达序稳定排列；
  - 片段缺失：显示时间缺口并自动请求补传，绝不把邻句拼出新话；
  - 迟到片段只填自己的坑、按发言时间插入排序位置，不插到队尾冒充“正在说”；
  - 系统不把模拟识别输出当实际录音证明（界面明示）。

摄入规则
  - 修订单调应用：revision > current_revision 才改显示；
  - 乱序旧修订（更小/同号不同文）记 STALE，只留痕不改显示；
  - 完全相同的事件记 DUPLICATE（幂等，不重显、不计更新）；
  - 终稿确认后，同段更高修订不能越过终稿直接当新终稿：记 REJECTED，后改另走勘误；
  - 丢一个修订：更高修订/终稿到达即恢复本段，留“跳过修订”痕；
  - 每个事件（含被拒绝的）都写入 caption_events，文字、身份、时间均有据。

更正办理
  - 发言人补正请求：CONTENT 只能由当前归属发言人本人提出；SPEAKER 只能由被归属人
    （否认）或拟认领人提出——普通参会者不能代别人确认说了什么；
  - 字幕员（主持人或获授字幕员）核原片段与依据后批准/驳回；
  - 终稿后批准 → 产生有替代关系的勘误，原终稿仍可追；终稿前批准 → 记为字幕员新修订；
  - 引用（citation）保存当时文本与状态快照，之后永不被改；片段后续更正只给已有引用
    打“需复核”标记，不悄悄改掉已发出的说明。

可见范围
  - MAIN 房：全体已入场成员；RESTRICTED 房：主持人 + 被授权成员；
  - 等待区成员看不到任何字幕；中途撤权立即生效（下一次快照即不含该房）。
"""
import json
import threading

from . import db
from .state_helpers import Err, meeting, now, uid, user

PROTOCOL = "TEMP_FIRST"
MAX_TEXT = 500
MAX_SPAN_MS = 24 * 3600 * 1000

# 摄入/办理跨多条 SQL，需要比 db 单语句锁更长的临界区：模拟推进器在定时线程里
# 注入，HTTP 录入在请求线程里，arrival_seq 与片段创建必须串行。
_ingest_lock = threading.RLock()


# ------------------------------------------------------------------ helpers
def _emit(mid: str, type_: str, payload: dict) -> None:
    from .events import publish

    publish(mid, type_, payload)


def _touch(mid: str) -> None:
    db.commit()
    _emit(mid, "caption_changed", {"meetingId": mid})


def _get_meeting(mid: str):
    m = meeting(mid)
    if m is None:
        raise Err(404, "会议不存在")
    if m["ended"]:
        raise Err(409, "会议已结束")
    return m


def _member(mid: str, uid_: str):
    u = user(uid_)
    if u is None or u["meeting_id"] != mid:
        raise Err(404, "成员不属于该会议")
    return u


def is_captioner(u) -> bool:
    """主持人天然是字幕员；被授「字幕员」的已入场成员也是。"""
    return u["role"] == "HOST" or (u["is_captioner"] and u["status"] == "ADMITTED")


def _require_captioner(mid: str, uid_: str):
    u = _member(mid, uid_)
    if not is_captioner(u):
        raise Err(403, "只有字幕员可以执行该操作")
    return u


def set_captioner(mid: str, by_uid: str, user_id: str, on: bool) -> None:
    m = _get_meeting(mid)
    if m["host_id"] != by_uid:
        raise Err(403, "只有主持人可以指定字幕员")
    u = _member(mid, user_id)
    if u["role"] != "PARTICIPANT":
        raise Err(400, "只能给参会者授字幕员")
    if u["status"] != "ADMITTED":
        raise Err(409, "成员尚未入场")
    db.ex("UPDATE users SET is_captioner=? WHERE id=?", (1 if on else 0, user_id))
    _touch(mid)


# --------------------------------------------------------------------- rooms
def ensure_main_room(mid: str) -> str:
    r = db.q1("SELECT * FROM caption_rooms WHERE meeting_id=? AND kind='MAIN'", (mid,))
    if r:
        return r["id"]
    rid = uid("cr")
    db.ex("INSERT INTO caption_rooms (id,meeting_id,kind,label,created_at) VALUES (?,?,?,?,?)",
          (rid, mid, "MAIN", "主会场", now()))
    db.commit()
    return rid


def create_restricted_room(mid: str, by_uid: str, label: str) -> dict:
    m = _get_meeting(mid)
    if m["host_id"] != by_uid:
        raise Err(403, "只有主持人可以创建受限房")
    rid = uid("cr")
    db.ex("INSERT INTO caption_rooms (id,meeting_id,kind,label,created_at) VALUES (?,?,?,?,?)",
          (rid, mid, "RESTRICTED", (label or "").strip()[:40] or "受限房", now()))
    _touch(mid)
    return room_dict(db.q1("SELECT * FROM caption_rooms WHERE id=?", (rid,)), by_uid)


def room_dict(r, viewer_uid: str | None = None) -> dict:
    members = []
    for row in db.q("SELECT * FROM caption_room_members WHERE room_id=? ORDER BY granted_at",
                    (r["id"],)):
        u = user(row["user_id"])
        members.append({"userId": row["user_id"], "name": u["name"] if u else "?",
                        "revoked": row["revoked_at"] is not None})
    return {"id": r["id"], "kind": r["kind"], "label": r["label"], "members": members}


def _room(mid: str, room_id: str):
    r = db.q1("SELECT * FROM caption_rooms WHERE id=? AND meeting_id=?", (room_id, mid))
    if r is None:
        raise Err(404, "字幕房不存在")
    return r


def visible_room_ids(mid: str, u) -> list[str]:
    """主持人见全部；已入场成员见 MAIN + 已授权 RESTRICTED；等待区/被移出见 none。"""
    if u["role"] == "HOST":
        return [r["id"] for r in db.q("SELECT id FROM caption_rooms WHERE meeting_id=?", (mid,))]
    if u["status"] != "ADMITTED":
        return []
    ids = [r["id"] for r in
           db.q("SELECT id FROM caption_rooms WHERE meeting_id=? AND kind='MAIN'", (mid,))]
    ids += [r["room_id"] for r in db.q(
        "SELECT room_id FROM caption_room_members WHERE user_id=? AND revoked_at IS NULL",
        (u["id"],))]
    return ids


def grant_room(mid: str, by_uid: str, room_id: str, user_id: str) -> None:
    m = _get_meeting(mid)
    if m["host_id"] != by_uid:
        raise Err(403, "只有主持人可以授权字幕房")
    r = _room(mid, room_id)
    if r["kind"] != "RESTRICTED":
        raise Err(400, "主会场无需授权")
    u = _member(mid, user_id)
    if u["status"] != "ADMITTED":
        raise Err(409, "成员尚未入场")
    row = db.q1("SELECT * FROM caption_room_members WHERE room_id=? AND user_id=?",
                (room_id, user_id))
    if row and row["revoked_at"] is None:
        return
    if row:
        db.ex("UPDATE caption_room_members SET revoked_at=NULL, granted_at=? "
              "WHERE room_id=? AND user_id=?", (now(), room_id, user_id))
    else:
        db.ex("INSERT INTO caption_room_members (room_id,user_id,granted_at) VALUES (?,?,?)",
              (room_id, user_id, now()))
    _touch(mid)


def revoke_room(mid: str, by_uid: str, room_id: str, user_id: str) -> None:
    """中途撤权：立即生效，该成员下一次快照即不再含该房任何片段。"""
    m = _get_meeting(mid)
    if m["host_id"] != by_uid:
        raise Err(403, "只有主持人可以撤回字幕房权限")
    _room(mid, room_id)
    row = db.q1("SELECT * FROM caption_room_members WHERE room_id=? AND user_id=? "
                "AND revoked_at IS NULL", (room_id, user_id))
    if row is None:
        return
    db.ex("UPDATE caption_room_members SET revoked_at=? WHERE room_id=? AND user_id=?",
          (now(), room_id, user_id))
    _touch(mid)


# ------------------------------------------------------------------ ingestion
def _next_seq(mid: str) -> int:
    row = db.q1("SELECT COALESCE(MAX(arrival_seq),0)+1 AS s FROM caption_events WHERE meeting_id=?",
                (mid,))
    return int(row["s"])


def _validate_event(mid: str, speaker_id, fragment_no, start_ms, end_ms, revision,
                    status, text):
    if status not in ("TEMP", "FINAL"):
        raise Err(400, "状态必须是 TEMP 或 FINAL")
    try:
        fragment_no = int(fragment_no)
        start_ms = int(start_ms)
        end_ms = int(end_ms)
        revision = int(revision)
    except (TypeError, ValueError):
        raise Err(400, "片段号/时间/修订序必须是整数")
    if fragment_no < 1:
        raise Err(400, "片段号必须 ≥ 1")
    if revision < 0:
        raise Err(400, "修订序必须 ≥ 0")
    if not (0 <= start_ms <= end_ms) or end_ms > MAX_SPAN_MS:
        raise Err(400, "发言起止时间无效")
    text = (text or "").strip()
    if not text:
        raise Err(400, "片段文本不能为空")
    if len(text) > MAX_TEXT:
        raise Err(400, f"片段文本超长（>{MAX_TEXT} 字）")
    if speaker_id is not None:
        sp = user(speaker_id)
        if sp is None or sp["meeting_id"] != mid:
            raise Err(400, "发言人不是本会成员")
    return fragment_no, start_ms, end_ms, revision, text


def _note_gap(mid: str, room_id: str, fragment_no: int) -> None:
    """新到片段号跳过了一些号 → 为缺号建缺口并自动请求补传（不拼邻句）。"""
    row = db.q1(
        "SELECT MAX(n) AS top FROM ("
        "  SELECT fragment_no AS n FROM caption_fragments WHERE meeting_id=? AND room_id=?"
        "  UNION SELECT fragment_no AS n FROM caption_gaps WHERE meeting_id=? AND room_id=?)",
        (mid, room_id, mid, room_id))
    top = row["top"] if row and row["top"] is not None else 0
    for missing in range(top + 1, fragment_no):
        db.ex("INSERT OR IGNORE INTO caption_gaps (id,meeting_id,room_id,fragment_no,"
              "detected_at,retransmit_requested) VALUES (?,?,?,?,?,1)",
              (uid("gap"), mid, room_id, missing, now()))


def _fill_gap(mid: str, room_id: str, fragment_no: int) -> bool:
    gap = db.q1("SELECT * FROM caption_gaps WHERE meeting_id=? AND room_id=? AND fragment_no=? "
                "AND filled_at IS NULL", (mid, room_id, fragment_no))
    if gap is None:
        return False
    db.ex("UPDATE caption_gaps SET filled_at=? WHERE id=?", (now(), gap["id"]))
    return True


def _mark_citations_review(fragment_id: str, note: str) -> None:
    """片段在引用后发生更正：只打「需复核」标记，引用快照文本永不被改。"""
    db.ex("UPDATE caption_citations SET needs_review=1, review_note=? "
          "WHERE fragment_id=? AND needs_review=0", (note, fragment_id))


def ingest_event(mid: str, *, room_id: str, source_kind: str, source_label: str,
                 posted_by: str | None, speaker_id, fragment_no, start_ms, end_ms,
                 revision, status, text) -> dict:
    """摄入一条片段事件（本地字幕员或识别模拟端）。所有事件都留痕。"""
    with _ingest_lock:
        return _ingest(mid, room_id=room_id, source_kind=source_kind,
                       source_label=source_label, posted_by=posted_by,
                       speaker_id=speaker_id, fragment_no=fragment_no, start_ms=start_ms,
                       end_ms=end_ms, revision=revision, status=status, text=text)


def _ingest(mid: str, *, room_id: str, source_kind: str, source_label: str,
            posted_by: str | None, speaker_id, fragment_no, start_ms, end_ms,
            revision, status, text) -> dict:
    m = _get_meeting(mid)
    _room(mid, room_id)
    if source_kind not in ("CAPTIONER", "SIMULATOR"):
        raise Err(400, "来源必须是 CAPTIONER 或 SIMULATOR")
    if posted_by is not None:
        poster = _member(mid, posted_by)
        if source_kind == "CAPTIONER" and not is_captioner(poster):
            raise Err(403, "只有字幕员可以录入手字幕片段")
        if source_kind == "SIMULATOR" and poster["role"] != "HOST":
            raise Err(403, "识别模拟端事件只能由主持人推进")
    fragment_no, start_ms, end_ms, revision, text = _validate_event(
        mid, speaker_id, fragment_no, start_ms, end_ms, revision, status, text)

    seq = _next_seq(mid)
    t = now()
    frag = db.q1("SELECT * FROM caption_fragments WHERE meeting_id=? AND room_id=? "
                 "AND fragment_no=?", (mid, room_id, fragment_no))
    verdict, reason = "APPLIED", None
    late = False

    if frag is None:
        _note_gap(mid, room_id, fragment_no)
        late = _fill_gap(mid, room_id, fragment_no)
        if revision > 0:
            reason = f"前置修订 0..{revision - 1} 未到达，由修订 {revision} 直接建立本段"
        fid = uid("cf")
        db.ex(
            "INSERT INTO caption_fragments (id,meeting_id,room_id,fragment_no,speaker_id,"
            "start_ms,end_ms,arrival_seq,current_revision,status,text,base_text,final_text,"
            "finalized_revision,first_status,first_readable_at,updates,late,created_at,updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?)",
            (fid, mid, room_id, fragment_no, speaker_id, start_ms, end_ms, seq, revision,
             status, text, text, text if status == "FINAL" else None,
             revision if status == "FINAL" else None, status, t, 1 if late else 0, t, t))
    else:
        fid = frag["id"]
        cur, finalized = frag["current_revision"], frag["finalized_revision"]
        same_as_current = (revision == cur and status == frag["status"]
                           and text == frag["base_text"])
        if finalized is not None:
            # 终稿已确认：更高修订不能越过终稿直接当新终稿，后改另走勘误。
            if same_as_current:
                verdict, reason = "DUPLICATE", "终稿重复到达，幂等忽略"
            elif revision <= cur:
                verdict, reason = "STALE", "乱序旧修订：终稿前旧版本，仅留痕不改显示"
            else:
                verdict, reason = "REJECTED", "终稿已确认：更高修订不能越过终稿直接生效，须走勘误流程"
        else:
            if same_as_current:
                verdict, reason = "DUPLICATE", "相同修订重复到达，幂等忽略"
            elif revision <= cur:
                verdict, reason = "STALE", "乱序旧修订：保留先到者，仅留痕不改显示"
            else:
                skipped = (f"修订 {cur + 1}..{revision - 1} 未到达，由更高修订恢复本段"
                           if revision > cur + 1 else None)
                db.ex(
                    "UPDATE caption_fragments SET speaker_id=?, current_revision=?, status=?,"
                    " text=?, base_text=?, final_text=?, finalized_revision=?, updates=updates+1,"
                    " updated_at=? WHERE id=?",
                    (speaker_id, revision, status, text, text,
                     text if status == "FINAL" else frag["final_text"],
                     revision if status == "FINAL" else frag["finalized_revision"], t, fid))
                reason = skipped
                _mark_citations_review(fid, "引用后该片段有新修订（临时→终稿或文本变化）")

    eid = uid("ce")
    db.ex(
        "INSERT INTO caption_events (id,meeting_id,room_id,source_kind,source_label,posted_by,"
        "speaker_id,fragment_no,start_ms,end_ms,revision,status,text,arrival_seq,verdict,"
        "verdict_reason,recv_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (eid, mid, room_id, source_kind, source_label, posted_by, speaker_id, fragment_no,
         start_ms, end_ms, revision, status, text, seq, verdict, reason, t))
    _touch(mid)
    return {"eventId": eid, "verdict": verdict, "reason": reason, "fragmentId": fid,
            "arrivalSeq": seq}


# --------------------------------------------------------------- corrections
def _fragment(mid: str, fragment_id: str):
    f = db.q1("SELECT * FROM caption_fragments WHERE id=? AND meeting_id=?",
              (fragment_id, mid))
    if f is None:
        raise Err(404, "字幕片段不存在")
    return f


def _require_room_view(u, room_id: str) -> None:
    if room_id not in visible_room_ids(u["meeting_id"], u):
        raise Err(403, "你没有该字幕房的查看权限")


def file_request(mid: str, uid_: str, fragment_id: str, kind: str, detail: str,
                 proposed_text, proposed_speaker_id, basis: str) -> dict:
    """发言人补正请求。普通参会者不能代别人确认说了什么：
    CONTENT 只能由当前归属发言人本人提出；SPEAKER 只能由被归属人（否认）或
    拟认领人（认领）提出。"""
    _get_meeting(mid)
    u = _member(mid, uid_)
    if u["status"] != "ADMITTED" and u["role"] != "HOST":
        raise Err(403, "尚未入场，不能提出补正")
    f = _fragment(mid, fragment_id)
    _require_room_view(u, f["room_id"])
    if kind not in ("CONTENT", "SPEAKER"):
        raise Err(400, "纠错类型必须是 CONTENT 或 SPEAKER")
    basis = (basis or "").strip()
    if not basis:
        raise Err(400, "必须给出依据（字幕员要核原片段及依据）")
    detail = (detail or "").strip()[:300]
    if kind == "CONTENT":
        proposed_text = (proposed_text or "").strip()
        if not proposed_text or len(proposed_text) > MAX_TEXT:
            raise Err(400, "必须给出拟更正文本")
        if f["speaker_id"] != uid_:
            raise Err(403, "只能对自己被归属的发言提内容补正，不能代别人确认说了什么")
        proposed_speaker_id = None
    else:
        if not proposed_speaker_id or user(proposed_speaker_id) is None or \
                user(proposed_speaker_id)["meeting_id"] != mid:
            raise Err(400, "必须给出拟归属的发言人（本会成员）")
        if uid_ not in (f["speaker_id"], proposed_speaker_id):
            raise Err(403, "只有被归属人（否认）或拟认领人（认领）能提发言人纠错，"
                           "不能代别人确认说了什么")
        proposed_text = None
    dup = db.q1("SELECT id FROM caption_requests WHERE fragment_id=? AND requester_id=? "
                "AND status='PENDING'", (fragment_id, uid_))
    if dup:
        raise Err(409, "你对该片段已有待办理的补正请求")
    rid = uid("crq")
    db.ex("INSERT INTO caption_requests (id,meeting_id,fragment_id,requester_id,kind,detail,"
          "proposed_text,proposed_speaker_id,basis,status,created_at) "
          "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
          (rid, mid, fragment_id, uid_, kind, detail, proposed_text, proposed_speaker_id,
           basis, "PENDING", now()))
    _touch(mid)
    return {"id": rid}


def resolve_request(mid: str, uid_: str, request_id: str, approve: bool, note: str) -> dict:
    """字幕员核原片段及依据后办理。终稿后批准 → 勘误（替代关系，原终稿可追）；
    终稿前批准 → 记为字幕员新修订。"""
    with _ingest_lock:
        return _resolve(mid, uid_, request_id, approve, note)


def _resolve(mid: str, uid_: str, request_id: str, approve: bool, note: str) -> dict:
    _get_meeting(mid)
    cap = _require_captioner(mid, uid_)
    r = db.q1("SELECT * FROM caption_requests WHERE id=? AND meeting_id=?", (request_id, mid))
    if r is None:
        raise Err(404, "补正请求不存在")
    if r["status"] != "PENDING":
        raise Err(409, "该请求已办理")
    f = _fragment(mid, r["fragment_id"])
    t = now()
    result = {"requestId": request_id, "approved": bool(approve)}
    if not approve:
        db.ex("UPDATE caption_requests SET status='REJECTED', resolved_by=?, resolved_at=? "
              "WHERE id=?", (uid_, t, request_id))
        _touch(mid)
        return result

    new_text = r["proposed_text"] if r["kind"] == "CONTENT" else f["text"]
    new_speaker = r["proposed_speaker_id"] if r["kind"] == "SPEAKER" else f["speaker_id"]
    if f["finalized_revision"] is not None:
        # 终稿后更正 → 勘误（替代关系）；原终稿保留在 final_text，仍可追。
        eid = uid("cer")
        db.ex("INSERT INTO caption_errata (id,meeting_id,fragment_id,request_id,kind,old_text,"
              "new_text,old_speaker_id,new_speaker_id,basis,approved_by,created_at) "
              "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
              (eid, mid, f["id"], request_id, r["kind"], f["text"], new_text,
               f["speaker_id"], new_speaker, r["basis"], uid_, t))
        db.ex("UPDATE caption_fragments SET text=?, speaker_id=?, errata_id=?, "
              "updates=updates+1, updated_at=? WHERE id=?",
              (new_text, new_speaker, eid, t, f["id"]))
        _mark_citations_review(f["id"], "引用后该片段有勘误（替代关系，原终稿可追）")
        result["errataId"] = eid
    else:
        # 终稿前更正 → 字幕员新修订（走统一摄入留痕）。
        out = ingest_event(
            mid, room_id=f["room_id"], source_kind="CAPTIONER",
            source_label=cap["name"], posted_by=uid_,
            speaker_id=new_speaker, fragment_no=f["fragment_no"],
            start_ms=f["start_ms"], end_ms=f["end_ms"],
            revision=f["current_revision"] + 1, status=f["status"], text=new_text)
        result["revisionEventId"] = out["eventId"]
    db.ex("UPDATE caption_requests SET status='APPROVED', resolved_by=?, resolved_at=? "
          "WHERE id=?", (uid_, t, request_id))
    _touch(mid)
    return result


# ----------------------------------------------------------------- citations
def cite(mid: str, uid_: str, fragment_id: str) -> dict:
    """引用片段进纪要：保存当时文本与状态快照。临时稿也可引用，但快照显著标
    TEMP；之后片段更正只给本引用打「需复核」，引用文本永不被改。"""
    _get_meeting(mid)
    u = _member(mid, uid_)
    if u["status"] != "ADMITTED" and u["role"] != "HOST":
        raise Err(403, "尚未入场，不能引用")
    f = _fragment(mid, fragment_id)
    _require_room_view(u, f["room_id"])
    status = "ERRATA" if f["errata_id"] else f["status"]
    sp = user(f["speaker_id"]) if f["speaker_id"] else None
    cid = uid("ct")
    db.ex("INSERT INTO caption_citations (id,meeting_id,fragment_id,cited_by,text,status,"
          "speaker_label,start_ms,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
          (cid, mid, fragment_id, uid_, f["text"], status,
           sp["name"] if sp else "未识别", f["start_ms"], now()))
    _touch(mid)
    return citation_dict(db.q1("SELECT * FROM caption_citations WHERE id=?", (cid,)))


def citation_dict(r) -> dict:
    return {"id": r["id"], "fragmentId": r["fragment_id"], "text": r["text"],
            "status": r["status"], "speakerLabel": r["speaker_label"],
            "startMs": r["start_ms"], "needsReview": bool(r["needs_review"]),
            "reviewNote": r["review_note"], "createdAt": r["created_at"]}


def uncite(mid: str, uid_: str, citation_id: str) -> None:
    _get_meeting(mid)
    r = db.q1("SELECT * FROM caption_citations WHERE id=? AND meeting_id=?",
              (citation_id, mid))
    if r is None:
        raise Err(404, "引用不存在")
    if r["cited_by"] != uid_:
        raise Err(403, "只能撤回自己的引用")
    db.ex("DELETE FROM caption_citations WHERE id=?", (citation_id,))
    _touch(mid)


# ------------------------------------------------------------------- queries
def _speaker_name(sid) -> str:
    if not sid:
        return "未识别"
    u = user(sid)
    return u["name"] if u else "已离会成员"


def fragment_dict(f, with_history: bool = False) -> dict:
    d = {
        "id": f["id"], "roomId": f["room_id"], "fragmentNo": f["fragment_no"],
        "speakerId": f["speaker_id"], "speakerName": _speaker_name(f["speaker_id"]),
        "startMs": f["start_ms"], "endMs": f["end_ms"],
        "status": f["status"], "text": f["text"], "baseText": f["base_text"],
        "finalText": f["final_text"], "finalized": f["finalized_revision"] is not None,
        "errataId": f["errata_id"], "firstStatus": f["first_status"],
        "firstReadableAt": f["first_readable_at"], "updates": f["updates"],
        "late": bool(f["late"]), "arrivalSeq": f["arrival_seq"],
    }
    if with_history:
        d["revisions"] = [
            {"revision": e["revision"], "status": e["status"], "text": e["text"],
             "verdict": e["verdict"], "reason": e["verdict_reason"],
             "sourceKind": e["source_kind"], "sourceLabel": e["source_label"],
             "speakerName": _speaker_name(e["speaker_id"]), "recvAt": e["recv_at"]}
            for e in db.q("SELECT * FROM caption_events WHERE meeting_id=? AND room_id=? "
                          "AND fragment_no=? ORDER BY arrival_seq",
                          (f["meeting_id"], f["room_id"], f["fragment_no"]))]
        d["errata"] = [
            {"id": e["id"], "kind": e["kind"], "oldText": e["old_text"],
             "newText": e["new_text"], "oldSpeaker": _speaker_name(e["old_speaker_id"]),
             "newSpeaker": _speaker_name(e["new_speaker_id"]), "basis": e["basis"],
             "approvedBy": _speaker_name(e["approved_by"]), "createdAt": e["created_at"]}
            for e in db.q("SELECT * FROM caption_errata WHERE fragment_id=? "
                          "ORDER BY created_at", (f["id"],))]
    return d


def fragment_history(mid: str, uid_: str, fragment_id: str) -> dict:
    _get_meeting(mid)
    u = _member(mid, uid_)
    f = _fragment(mid, fragment_id)
    _require_room_view(u, f["room_id"])
    return fragment_dict(f, with_history=True)


def search_finals(mid: str, uid_: str, query: str = "", speaker_id: str | None = None) -> list[dict]:
    """终稿检索：只看自己有权房的片段；命中当前文本或原终稿原文。"""
    _get_meeting(mid)
    u = _member(mid, uid_)
    rooms = visible_room_ids(mid, u)
    if not rooms:
        return []
    marks = ",".join("?" * len(rooms))
    rows = db.q(f"SELECT * FROM caption_fragments WHERE meeting_id=? AND finalized_revision "
                f"IS NOT NULL AND room_id IN ({marks}) ORDER BY start_ms, arrival_seq",
                (mid, *rooms))
    q = (query or "").strip()
    out = []
    for f in rows:
        if q and q not in f["text"] and q not in (f["final_text"] or ""):
            continue
        if speaker_id and f["speaker_id"] != speaker_id:
            continue
        d = fragment_dict(f)
        d["errataCount"] = db.q1("SELECT COUNT(*) AS c FROM caption_errata WHERE fragment_id=?",
                                 (f["id"],))["c"]
        out.append(d)
    return out


def request_retransmit(mid: str, uid_: str, gap_id: str) -> None:
    """字幕员/主持人再次请求补传缺失片段（首次缺口已自动请求过一次）。"""
    _get_meeting(mid)
    _require_captioner(mid, uid_)
    gap = db.q1("SELECT * FROM caption_gaps WHERE id=? AND meeting_id=?", (gap_id, mid))
    if gap is None:
        raise Err(404, "缺口不存在")
    if gap["filled_at"] is not None:
        raise Err(409, "该缺口已被补上的片段填平")
    db.ex("UPDATE caption_gaps SET retransmit_requested=retransmit_requested+1 WHERE id=?",
          (gap_id,))
    _touch(mid)
    _emit(mid, "caption_retransmit", {"roomId": gap["room_id"],
                                      "fragmentNo": gap["fragment_no"]})


def event_feed(mid: str, u, limit: int = 60) -> list[dict]:
    """事件留痕流：主持人全量；其余成员仅自己有权房。"""
    rooms = visible_room_ids(mid, u)
    if not rooms:
        return []
    marks = ",".join("?" * len(rooms))
    rows = db.q(f"SELECT * FROM caption_events WHERE meeting_id=? AND room_id IN ({marks}) "
                f"ORDER BY arrival_seq DESC LIMIT ?", (mid, *rooms, limit))
    return [{"id": e["id"], "roomId": e["room_id"], "sourceKind": e["source_kind"],
             "sourceLabel": e["source_label"], "speakerName": _speaker_name(e["speaker_id"]),
             "fragmentNo": e["fragment_no"], "startMs": e["start_ms"], "endMs": e["end_ms"],
             "revision": e["revision"], "status": e["status"], "text": e["text"],
             "arrivalSeq": e["arrival_seq"], "verdict": e["verdict"],
             "reason": e["verdict_reason"], "recvAt": e["recv_at"]}
            for e in reversed(rows)]


def caption_stats(mid: str, rooms: list[str]) -> dict:
    """统计一律从事件与片段状态现算：初显次数=片段数；更正次数=各片段首次之后的
    已应用更新（含勘误）之和。不播放固定终稿，数字随事件流真实增长。"""
    if not rooms:
        return {"fragments": 0, "firstDisplays": 0, "corrections": 0, "events": 0,
                "applied": 0, "duplicates": 0, "stale": 0, "rejected": 0, "gaps": 0}
    marks = ",".join("?" * len(rooms))
    fr = db.q1(f"SELECT COUNT(*) AS c, COALESCE(SUM(updates),0) AS u FROM caption_fragments "
               f"WHERE meeting_id=? AND room_id IN ({marks})", (mid, *rooms))
    ev = db.q(f"SELECT verdict, COUNT(*) AS c FROM caption_events WHERE meeting_id=? "
              f"AND room_id IN ({marks}) GROUP BY verdict", (mid, *rooms))
    by = {r["verdict"]: r["c"] for r in ev}
    gaps = db.q1(f"SELECT COUNT(*) AS c FROM caption_gaps WHERE meeting_id=? AND filled_at IS "
                 f"NULL AND room_id IN ({marks})", (mid, *rooms))["c"]
    fragments = int(fr["c"])
    return {"fragments": fragments, "firstDisplays": fragments,
            "corrections": int(fr["u"]) - fragments,
            "events": sum(by.values()), "applied": by.get("APPLIED", 0),
            "duplicates": by.get("DUPLICATE", 0), "stale": by.get("STALE", 0),
            "rejected": by.get("REJECTED", 0), "gaps": gaps}


def caption_snapshot(mid: str, u) -> dict:
    """按当前可见范围组快照。等待区成员为空；中途撤权后该房整体消失。"""
    rooms = visible_room_ids(mid, u)
    room_rows = [db.q1("SELECT * FROM caption_rooms WHERE id=?", (r,)) for r in rooms]
    marks = ",".join("?" * len(rooms)) if rooms else "''"
    frags, gaps, reqs = [], [], []
    if rooms:
        frags = [fragment_dict(f) for f in db.q(
            f"SELECT * FROM caption_fragments WHERE meeting_id=? AND room_id IN ({marks}) "
            f"ORDER BY start_ms, arrival_seq", (mid, *rooms))]
        gaps = [{"id": g["id"], "roomId": g["room_id"], "fragmentNo": g["fragment_no"],
                 "detectedAt": g["detected_at"],
                 "retransmitRequested": g["retransmit_requested"]}
                for g in db.q(f"SELECT * FROM caption_gaps WHERE meeting_id=? AND filled_at IS "
                              f"NULL AND room_id IN ({marks}) ORDER BY fragment_no",
                              (mid, *rooms))]
        reqs = _visible_requests(mid, u, rooms)
    citations = [citation_dict(r) for r in db.q(
        "SELECT * FROM caption_citations WHERE meeting_id=? AND cited_by=? "
        "ORDER BY created_at", (mid, u["id"]))]
    first = db.q1("SELECT MIN(recv_at) AS t FROM caption_events WHERE meeting_id=?", (mid,))
    return {
        "protocol": PROTOCOL,
        "rooms": [room_dict(r) for r in room_rows if r],
        "lines": frags,
        "gaps": gaps,
        "requests": reqs,
        "citations": citations,
        "events": event_feed(mid, u),
        "stats": caption_stats(mid, rooms),
        "captionStartAt": (first["t"] if first and first["t"] else None),
        "isCaptioner": is_captioner(u),
        "sim": sim_status(mid),
    }


def _visible_requests(mid: str, u, rooms: list[str]) -> list[dict]:
    marks = ",".join("?" * len(rooms))
    rows = db.q(
        f"SELECT r.* FROM caption_requests r JOIN caption_fragments f ON r.fragment_id=f.id "
        f"WHERE r.meeting_id=? AND f.room_id IN ({marks}) ORDER BY r.created_at DESC",
        (mid, *rooms))
    mine_only = not is_captioner(u)
    out = []
    for r in rows:
        if mine_only and r["requester_id"] != u["id"]:
            continue
        f = db.q1("SELECT * FROM caption_fragments WHERE id=?", (r["fragment_id"],))
        out.append({
            "id": r["id"], "fragmentId": r["fragment_id"],
            "fragmentNo": f["fragment_no"] if f else None,
            "fragmentText": f["text"] if f else "", "fragmentFinal": f["final_text"] if f else None,
            "fragmentSpeaker": _speaker_name(f["speaker_id"]) if f else "",
            "finalized": bool(f and f["finalized_revision"] is not None),
            "requesterId": r["requester_id"], "requesterName": _speaker_name(r["requester_id"]),
            "kind": r["kind"], "detail": r["detail"], "proposedText": r["proposed_text"],
            "proposedSpeakerId": r["proposed_speaker_id"],
            "proposedSpeakerName": _speaker_name(r["proposed_speaker_id"]),
            "basis": r["basis"], "status": r["status"],
            "resolvedBy": _speaker_name(r["resolved_by"]) if r["resolved_by"] else None,
            "resolvedAt": r["resolved_at"], "createdAt": r["created_at"]})
    return out


# -------------------------------------------------------------- sim hookup
def sim_status(mid: str) -> dict:
    from . import caption_sim

    return caption_sim.status(mid)


def reset_captions(mid: str, by_uid: str) -> None:
    """清空本会全部字幕数据（演示重置）。同时停掉场景推进器。
    只动本会的行：其他会议的受限房授权不受影响。"""
    m = _get_meeting(mid)
    if m["host_id"] != by_uid:
        raise Err(403, "只有主持人可以重置字幕")
    from . import caption_sim

    caption_sim.stop(mid)
    for table in ("caption_events", "caption_fragments", "caption_errata",
                  "caption_requests", "caption_citations", "caption_gaps"):
        db.ex(f"DELETE FROM {table} WHERE meeting_id=?", (mid,))
    db.ex("DELETE FROM caption_room_members WHERE room_id IN "
          "(SELECT id FROM caption_rooms WHERE meeting_id=? AND kind='RESTRICTED')", (mid,))
    db.ex("DELETE FROM caption_rooms WHERE meeting_id=? AND kind='RESTRICTED'", (mid,))
    ensure_main_room(mid)
    _touch(mid)
