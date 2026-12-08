"""HTTP API: cookie sessions, JSON state, raw page blobs, SSE live events."""
import json

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from .. import captions, caption_sim, events, state, db, sim
from ..state import Err
from ..state_helpers import now

COOKIE = "ms_session"
router = APIRouter(prefix="/api")


def ok(data=None):
    return {"ok": True, "data": data}


def run(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except Err as e:
        raise HTTPException(status_code=e.status, detail=e.message)


def auth(request: Request):
    sid = request.cookies.get(COOKIE)
    got = state.session_valid(sid) if sid else None
    if got is None:
        raise HTTPException(status_code=401, detail="会话无效：请重新加入，或该成员已被移出/会议已结束")
    return got


def set_cookie(resp: Response, sid: str):
    resp.set_cookie(COOKIE, sid, httponly=True, samesite="lax", max_age=12 * 3600, path="/")


def _deck(mid: str, deck_id: str, u, host_ok: bool = False):
    if u["status"] != "ADMITTED":
        raise HTTPException(status_code=403, detail="你仍在等待区，尚未获准入场")
    d = db.q1("SELECT * FROM decks WHERE id=? AND meeting_id=?", (deck_id, mid))
    if d is None:
        raise HTTPException(status_code=404, detail="资料套不存在")
    if d["status"] == "CANDIDATE" and not host_ok:
        raise HTTPException(status_code=403, detail="候选资料尚未正式切换，不可下载")
    return d


class CreateIn(BaseModel):
    title: str = Field(default="", max_length=120)


class JoinIn(BaseModel):
    inviteCode: str = Field(min_length=1, max_length=12)
    name: str = Field(default="", max_length=40)


class ShareIn(BaseModel):
    page: int
    x: float | None = None
    y: float | None = None


class TargetIn(BaseModel):
    userId: str


class AcceptIn(BaseModel):
    accept: bool


class ViewIn(BaseModel):
    deckId: str
    mode: str
    page: int | None = None


class FetchIn(BaseModel):
    deckId: str
    pages: list[int] = Field(default_factory=list)


class MarkerIn(BaseModel):
    deckId: str
    page: int
    note: str = ""


# ------------------------------------------------------------------ lifecycle
@router.post("/meetings")
def create(body: CreateIn):
    res = run(state.create_meeting, body.title)
    resp = JSONResponse(ok(res))
    set_cookie(resp, res["session"])
    return resp


@router.post("/join")
def join(body: JoinIn):
    res = run(state.join, body.inviteCode, body.name)
    resp = JSONResponse(ok(res))
    set_cookie(resp, res["session"])
    return resp


@router.get("/me")
def me(request: Request):
    s, u, m = auth(request)
    state.touch_user(u["id"])
    snap = run(state.snapshot, m["id"], u["id"])
    snap["me"] = {"id": u["id"], "name": u["name"], "role": u["role"], "status": u["status"],
                  "isCaptioner": captions.is_captioner(u)}
    snap["inviteCode"] = m["invite_code"]
    return ok(snap)


@router.post("/members/{user_id}/approve")
def approve(user_id: str, request: Request):
    s, u, m = auth(request)
    if u["role"] != "HOST":
        raise HTTPException(403, "只有主持人可以批准入场")
    run(state.approve, m["id"], u["id"], user_id)
    return ok()


@router.post("/members/{user_id}/revoke")
def revoke(user_id: str, request: Request):
    s, u, m = auth(request)
    if u["role"] != "HOST":
        raise HTTPException(403, "只有主持人可以撤回/移出成员")
    run(state.revoke, m["id"], u["id"], user_id)
    return ok()


@router.post("/meeting/end")
def end_meeting(request: Request):
    s, u, m = auth(request)
    if u["role"] != "HOST":
        raise HTTPException(403, "只有主持人可以结束会议")
    run(state.end_meeting, m["id"], u["id"])
    return ok()


@router.post("/leave")
def leave(request: Request):
    s, u, m = auth(request)
    state.mark_sse_closed(u["id"]) if u["role"] == "HOST" else state.touch_user(u["id"], online=False)
    return ok({"left": True})


# ----------------------------------------------------------------- materials
@router.get("/decks/{deck_id}")
def deck_meta(deck_id: str, request: Request):
    s, u, m = auth(request)
    _deck(m["id"], deck_id, u, host_ok=u["role"] == "HOST")
    return ok(run(state.deck_meta, deck_id))


@router.get("/decks/{deck_id}/pages/{page}")
def page_blob(deck_id: str, page: int, request: Request):
    s, u, m = auth(request)
    _deck(m["id"], deck_id, u, host_ok=u["role"] == "HOST")
    content, meta = run(state.slide_blob, deck_id, page)
    return Response(content=content, media_type=meta["mime"], headers={
        "Cache-Control": "no-store", "X-Page-Sha": meta["sha"],
        "X-Page-Size": str(meta["size"]), "X-Deck-Id": deck_id,
    })


@router.post("/decks/simulated")
def simulated(request: Request):
    s, u, m = auth(request)
    if u["role"] != "HOST":
        raise HTTPException(403, "只有主持人可以导入资料")
    return ok(run(state.ensure_simulated_deck, m["id"]))


@router.post("/decks/upload")
async def upload(request: Request, file: UploadFile = File(...)):
    s, u, m = auth(request)
    if u["role"] != "HOST":
        raise HTTPException(403, "只有主持人可以导入资料")
    raw = await file.read()
    return ok(run(state.upload_deck, m["id"], u["id"], file.filename or "资料", raw))


class ActivateIn(BaseModel):
    deckId: str


@router.post("/decks/activate")
def activate(body: ActivateIn, request: Request):
    s, u, m = auth(request)
    if u["role"] != "HOST":
        raise HTTPException(403, "只有主持人可以切换资料")
    run(state.activate_deck, m["id"], u["id"], body.deckId)
    return ok()


@router.post("/decks/{deck_id}/discard")
def discard(deck_id: str, request: Request):
    s, u, m = auth(request)
    if u["role"] != "HOST":
        raise HTTPException(403, "只有主持人可以丢弃候选资料")
    run(state.discard_candidate, m["id"], u["id"], deck_id)
    return ok()


# ----------------------------------------------------------------- sharing
@router.post("/share")
def share(body: ShareIn, request: Request):
    s, u, m = auth(request)
    return ok(run(state.share, m["id"], u["id"], body.page, body.x, body.y))


@router.post("/share/pointer/clear")
def clear_pointer(request: Request):
    s, u, m = auth(request)
    run(state.clear_pointer, m["id"], u["id"])
    return ok()


# --------------------------------------------------------------- handover
@router.post("/control/request")
def control_request(body: TargetIn, request: Request):
    s, u, m = auth(request)
    return ok(run(state.request_handover, m["id"], u["id"], body.userId))


@router.post("/control/respond")
def control_respond(body: AcceptIn, request: Request):
    s, u, m = auth(request)
    return ok(run(state.respond_handover, m["id"], u["id"], body.accept))


@router.post("/control/cancel")
def control_cancel(request: Request):
    s, u, m = auth(request)
    run(state.cancel_handover, m["id"], u["id"])
    return ok()


@router.post("/control/return")
def control_return(request: Request):
    s, u, m = auth(request)
    run(state.hand_back_control, m["id"], u["id"])
    return ok()


# -------------------------------------------------------------- personal state
@router.post("/view")
def view(body: ViewIn, request: Request):
    s, u, m = auth(request)
    return ok(run(state.set_page, m["id"], u["id"], body.deckId, body.page, body.mode))


@router.post("/prep/fetch")
def prep_fetch(body: FetchIn, request: Request):
    s, u, m = auth(request)
    return ok(run(state.prep_fetch, m["id"], u["id"], body.deckId, body.pages))


@router.post("/prep/cancel")
def prep_cancel(body: FetchIn, request: Request):
    s, u, m = auth(request)
    return ok(run(state.prep_cancel, m["id"], u["id"], body.deckId))


@router.post("/markers")
def marker(body: MarkerIn, request: Request):
    s, u, m = auth(request)
    return ok(run(state.add_marker, m["id"], u["id"], body.deckId, body.page, body.note))


@router.get("/markers")
def markers(request: Request):
    s, u, m = auth(request)
    return ok(run(state.list_markers, m["id"], u["id"]))


# ----------------------------------------------------------------- simulation
@router.get("/transport/plan")
def transport_plan():
    return ok(sim.compare())


@router.get("/transport/pause-scenario")
def pause_scenario():
    return ok(sim.pause())


# ------------------------------------------------------------------- captions
class CaptionEventIn(BaseModel):
    roomId: str
    sourceKind: str = "CAPTIONER"
    speakerId: str | None = None
    fragmentNo: int
    startMs: int
    endMs: int
    revision: int
    status: str
    text: str = Field(max_length=500)


@router.post("/captions/events")
def caption_event(body: CaptionEventIn, request: Request):
    """录入一条片段事件。CAPTIONER 来源要求字幕员；SIMULATOR 来源要求主持人。"""
    s, u, m = auth(request)
    return ok(run(captions.ingest_event, m["id"], room_id=body.roomId,
                  source_kind=body.sourceKind, source_label=u["name"], posted_by=u["id"],
                  speaker_id=body.speakerId, fragment_no=body.fragmentNo,
                  start_ms=body.startMs, end_ms=body.endMs, revision=body.revision,
                  status=body.status, text=body.text))


@router.get("/captions/scenarios")
def caption_scenarios(request: Request):
    auth(request)
    return ok([{"name": k, "label": v["label"], "desc": v["desc"]}
               for k, v in caption_sim.SCENARIOS.items()])


class SimStartIn(BaseModel):
    scenario: str


@router.post("/captions/sim/start")
def caption_sim_start(body: SimStartIn, request: Request):
    s, u, m = auth(request)
    return ok(run(caption_sim.start, m["id"], u["id"], body.scenario))


class SimPauseIn(BaseModel):
    paused: bool


@router.post("/captions/sim/pause")
def caption_sim_pause(body: SimPauseIn, request: Request):
    s, u, m = auth(request)
    return ok(run(caption_sim.pause, m["id"], u["id"], body.paused))


@router.post("/captions/sim/step")
def caption_sim_step(request: Request):
    s, u, m = auth(request)
    return ok(run(caption_sim.step, m["id"], u["id"]))


@router.post("/captions/reset")
def caption_reset(request: Request):
    s, u, m = auth(request)
    run(captions.reset_captions, m["id"], u["id"])
    return ok()


class RoomIn(BaseModel):
    label: str = Field(default="", max_length=40)


@router.post("/captions/rooms")
def caption_room_create(body: RoomIn, request: Request):
    s, u, m = auth(request)
    return ok(run(captions.create_restricted_room, m["id"], u["id"], body.label))


class RoomMemberIn(BaseModel):
    userId: str


@router.post("/captions/rooms/{room_id}/grant")
def caption_room_grant(room_id: str, body: RoomMemberIn, request: Request):
    s, u, m = auth(request)
    run(captions.grant_room, m["id"], u["id"], room_id, body.userId)
    return ok()


@router.post("/captions/rooms/{room_id}/revoke")
def caption_room_revoke(room_id: str, body: RoomMemberIn, request: Request):
    s, u, m = auth(request)
    run(captions.revoke_room, m["id"], u["id"], room_id, body.userId)
    return ok()


class CaptionerIn(BaseModel):
    userId: str
    on: bool


@router.post("/captions/captioner")
def caption_captioner(body: CaptionerIn, request: Request):
    s, u, m = auth(request)
    run(captions.set_captioner, m["id"], u["id"], body.userId, body.on)
    return ok()


class CaptionRequestIn(BaseModel):
    fragmentId: str
    kind: str
    detail: str = Field(default="", max_length=300)
    proposedText: str | None = Field(default=None, max_length=500)
    proposedSpeakerId: str | None = None
    basis: str = Field(max_length=300)


@router.post("/captions/requests")
def caption_request_create(body: CaptionRequestIn, request: Request):
    s, u, m = auth(request)
    return ok(run(captions.file_request, m["id"], u["id"], body.fragmentId, body.kind,
                  body.detail, body.proposedText, body.proposedSpeakerId, body.basis))


class ResolveIn(BaseModel):
    approve: bool
    note: str = Field(default="", max_length=300)


@router.post("/captions/requests/{request_id}/resolve")
def caption_request_resolve(request_id: str, body: ResolveIn, request: Request):
    s, u, m = auth(request)
    return ok(run(captions.resolve_request, m["id"], u["id"], request_id,
                  body.approve, body.note))


class CiteIn(BaseModel):
    fragmentId: str


@router.post("/captions/citations")
def caption_cite(body: CiteIn, request: Request):
    s, u, m = auth(request)
    return ok(run(captions.cite, m["id"], u["id"], body.fragmentId))


@router.post("/captions/citations/{citation_id}/remove")
def caption_uncite(citation_id: str, request: Request):
    s, u, m = auth(request)
    run(captions.uncite, m["id"], u["id"], citation_id)
    return ok()


@router.get("/captions/finals")
def caption_finals(request: Request, q: str = "", speakerId: str | None = None):
    s, u, m = auth(request)
    return ok(run(captions.search_finals, m["id"], u["id"], q, speakerId or None))


@router.get("/captions/fragments/{fragment_id}/history")
def caption_fragment_history(fragment_id: str, request: Request):
    s, u, m = auth(request)
    return ok(run(captions.fragment_history, m["id"], u["id"], fragment_id))


@router.post("/captions/gaps/{gap_id}/retransmit")
def caption_retransmit(gap_id: str, request: Request):
    s, u, m = auth(request)
    run(captions.request_retransmit, m["id"], u["id"], gap_id)
    return ok()


# ----------------------------------------------------------------------- SSE
@router.get("/events")
async def sse(request: Request):
    import asyncio

    s, u, m = auth(request)
    mid = m["id"]
    uid_ = u["id"]
    state.touch_user(uid_)
    sub = events.subscribe(mid)

    async def gen():
        try:
            snap = await asyncio.to_thread(state.snapshot, mid, uid_)
            snap["me"] = {"id": u["id"], "name": u["name"], "role": u["role"],
                          "status": u["status"], "isCaptioner": captions.is_captioner(u)}
            snap["inviteCode"] = m["invite_code"]
            yield "event: snapshot\ndata: " + json.dumps(
                {"type": "snapshot", "payload": snap, "id": 0}) + "\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(sub["queue"].get(), timeout=15)
                    yield "event: message\ndata: " + ev + "\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    await asyncio.to_thread(state.touch_user, uid_)
        finally:
            events.unsubscribe(mid, sub)
            await asyncio.to_thread(state.mark_sse_closed, uid_)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
    })


@router.get("/health")
def health():
    return {"ok": True}


__all__ = ["router", "COOKIE", "now"]
