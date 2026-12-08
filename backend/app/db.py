"""SQLite persistence layer.

One stdlib-sqlite connection (WAL) behind a re-entrant lock. The service runs as a
single uvicorn worker, so every state-machine transaction is serialized — this is
what makes "exactly one effective controller" and two-party handover race-free.
"""
import sqlite3
import threading
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "meeting.db"
_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  invite_code TEXT NOT NULL UNIQUE,
  host_id TEXT NOT NULL,
  current_deck_id TEXT,
  shared_page INTEGER NOT NULL DEFAULT 1,
  share_rev INTEGER NOT NULL DEFAULT 0,
  control_kind TEXT NOT NULL DEFAULT 'HOST',
  control_user_id TEXT,
  handover_from TEXT,
  handover_to TEXT,
  host_connected INTEGER NOT NULL DEFAULT 1,
  control_alert INTEGER NOT NULL DEFAULT 0,
  host_paused_until REAL NOT NULL DEFAULT 0,
  pinned_deck_id TEXT,
  pinned_page INTEGER,
  pinned_x REAL,
  pinned_y REAL,
  ended INTEGER NOT NULL DEFAULT 0,
  ended_at REAL,
  created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,
  meeting_id TEXT NOT NULL,
  name TEXT NOT NULL,
  role TEXT NOT NULL,
  status TEXT NOT NULL,
  online INTEGER NOT NULL DEFAULT 0,
  is_captioner INTEGER NOT NULL DEFAULT 0,
  last_seen REAL NOT NULL DEFAULT 0,
  joined_at REAL NOT NULL,
  admitted_at REAL,
  removed_at REAL,
  removed_was TEXT
);
CREATE INDEX IF NOT EXISTS idx_users_meeting ON users(meeting_id);

CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  meeting_id TEXT NOT NULL,
  created_at REAL NOT NULL,
  revoked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_sessions_meeting ON sessions(meeting_id);

CREATE TABLE IF NOT EXISTS decks (
  id TEXT PRIMARY KEY,
  meeting_id TEXT NOT NULL,
  title TEXT NOT NULL,
  status TEXT NOT NULL,
  from_transport INTEGER NOT NULL DEFAULT 0,
  source TEXT NOT NULL,
  uploading_user TEXT,
  created_at REAL NOT NULL,
  activated_at REAL
);

CREATE TABLE IF NOT EXISTS slides (
  id TEXT PRIMARY KEY,
  deck_id TEXT NOT NULL,
  page INTEGER NOT NULL,
  kind TEXT NOT NULL,
  content BLOB NOT NULL,
  mime TEXT NOT NULL,
  width INTEGER NOT NULL,
  height INTEGER NOT NULL,
  title TEXT,
  text TEXT,
  UNIQUE(deck_id, page)
);
CREATE INDEX IF NOT EXISTS idx_slides_deck ON slides(deck_id, page);

CREATE TABLE IF NOT EXISTS markers (
  id TEXT PRIMARY KEY,
  meeting_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  deck_id TEXT NOT NULL,
  page INTEGER NOT NULL,
  note TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_markers_user ON markers(meeting_id, user_id);

CREATE TABLE IF NOT EXISTS handovers (
  id TEXT PRIMARY KEY,
  meeting_id TEXT NOT NULL,
  from_user_id TEXT NOT NULL,
  to_user_id TEXT NOT NULL,
  status TEXT NOT NULL,
  created_at REAL NOT NULL,
  resolved_at REAL
);

CREATE TABLE IF NOT EXISTS transfers (
  meeting_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  deck_id TEXT NOT NULL,
  mode TEXT NOT NULL,
  loaded_pages TEXT NOT NULL,
  ready INTEGER NOT NULL DEFAULT 0,
  queue TEXT NOT NULL DEFAULT '[]',
  cancelled INTEGER NOT NULL DEFAULT 0,
  paused_until REAL NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL,
  PRIMARY KEY (meeting_id, user_id, deck_id)
);

CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- ---------------------------------------------------------------- captions
-- 实时字幕与更正办理。片段身份 = (meeting_id, room_id, fragment_no)，与屏幕行号
-- 无关；显示顺序由 (start_ms, arrival_seq) 决定。所有摄入事件（含被拒绝/重复的）
-- 都留痕，文字、身份、时间与可见范围均有据。
CREATE TABLE IF NOT EXISTS caption_rooms (
  id TEXT PRIMARY KEY,
  meeting_id TEXT NOT NULL,
  kind TEXT NOT NULL,              -- MAIN | RESTRICTED
  label TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_crooms_meeting ON caption_rooms(meeting_id);

CREATE TABLE IF NOT EXISTS caption_room_members (
  room_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  granted_at REAL NOT NULL,
  revoked_at REAL,
  PRIMARY KEY (room_id, user_id)
);

CREATE TABLE IF NOT EXISTS caption_events (
  id TEXT PRIMARY KEY,
  meeting_id TEXT NOT NULL,
  room_id TEXT NOT NULL,
  source_kind TEXT NOT NULL,       -- CAPTIONER | SIMULATOR
  source_label TEXT NOT NULL,      -- 来源人（字幕员姓名或模拟端名）
  posted_by TEXT,                  -- 提交用户（模拟端场景推进时为主持人）
  speaker_id TEXT,                 -- 事件所声称的发言人（可被误认，可经勘误更正）
  fragment_no INTEGER NOT NULL,
  start_ms INTEGER NOT NULL,
  end_ms INTEGER NOT NULL,
  revision INTEGER NOT NULL,
  status TEXT NOT NULL,            -- TEMP | FINAL
  text TEXT NOT NULL,
  arrival_seq INTEGER NOT NULL,    -- 服务端到达序（同秒时的稳定次序）
  verdict TEXT NOT NULL,           -- APPLIED | DUPLICATE | STALE | REJECTED
  verdict_reason TEXT,
  recv_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cevents_meeting ON caption_events(meeting_id, room_id);

CREATE TABLE IF NOT EXISTS caption_fragments (
  id TEXT PRIMARY KEY,
  meeting_id TEXT NOT NULL,
  room_id TEXT NOT NULL,
  fragment_no INTEGER NOT NULL,
  speaker_id TEXT,
  start_ms INTEGER NOT NULL,
  end_ms INTEGER NOT NULL,
  arrival_seq INTEGER NOT NULL,    -- 首次到达序（稳定排序用）
  current_revision INTEGER NOT NULL,
  status TEXT NOT NULL,            -- TEMP | FINAL
  text TEXT NOT NULL,              -- 当前显示文本（勘误后为替代文本）
  base_text TEXT NOT NULL,         -- 当前修订的原始文本（勘误前）
  final_text TEXT,                 -- 已确认终稿原文（勘误后仍可追）
  finalized_revision INTEGER,
  first_status TEXT NOT NULL,      -- 首次发布时的状态（TEMP 或 FINAL）
  first_readable_at REAL NOT NULL, -- 首次可读时刻（服务端时间）
  updates INTEGER NOT NULL DEFAULT 1,  -- 已应用的显示更新次数
  late INTEGER NOT NULL DEFAULT 0, -- 迟到补入（填坑片段，按发言时间插入而非插底）
  errata_id TEXT,                  -- 生效中的勘误
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  UNIQUE(meeting_id, room_id, fragment_no)
);

CREATE TABLE IF NOT EXISTS caption_errata (
  id TEXT PRIMARY KEY,
  meeting_id TEXT NOT NULL,
  fragment_id TEXT NOT NULL,
  request_id TEXT,
  kind TEXT NOT NULL,              -- SPEAKER | CONTENT
  old_text TEXT NOT NULL,
  new_text TEXT NOT NULL,
  old_speaker_id TEXT,
  new_speaker_id TEXT,
  basis TEXT NOT NULL,
  approved_by TEXT NOT NULL,       -- 字幕员
  created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS caption_requests (
  id TEXT PRIMARY KEY,
  meeting_id TEXT NOT NULL,
  fragment_id TEXT NOT NULL,
  requester_id TEXT NOT NULL,
  kind TEXT NOT NULL,              -- SPEAKER | CONTENT
  detail TEXT NOT NULL,
  proposed_text TEXT,
  proposed_speaker_id TEXT,
  basis TEXT NOT NULL,             -- 依据
  status TEXT NOT NULL,            -- PENDING | APPROVED | REJECTED
  resolved_by TEXT,
  resolved_at REAL,
  created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS caption_citations (
  id TEXT PRIMARY KEY,
  meeting_id TEXT NOT NULL,
  fragment_id TEXT NOT NULL,
  cited_by TEXT NOT NULL,
  text TEXT NOT NULL,              -- 引用当时的文本快照，之后永不被改
  status TEXT NOT NULL,            -- 引用当时的状态 TEMP | FINAL | ERRATA
  speaker_label TEXT,
  start_ms INTEGER NOT NULL,
  needs_review INTEGER NOT NULL DEFAULT 0,
  review_note TEXT,
  created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS caption_gaps (
  id TEXT PRIMARY KEY,
  meeting_id TEXT NOT NULL,
  room_id TEXT NOT NULL,
  fragment_no INTEGER NOT NULL,
  detected_at REAL NOT NULL,
  filled_at REAL,
  retransmit_requested INTEGER NOT NULL DEFAULT 1,
  UNIQUE(meeting_id, room_id, fragment_no)
);
"""


def connect(path: Path | None = None, reset: bool = False) -> None:
    global _conn, DB_PATH
    if path is not None:
        DB_PATH = Path(path)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    _conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    _conn.row_factory = sqlite3.Row
    _conn.execute("PRAGMA journal_mode=WAL")
    _conn.executescript(SCHEMA)
    # 旧库迁移：users.is_captioner 是字幕功能后加的列。
    cols = {r[1] for r in _conn.execute("PRAGMA table_info(users)").fetchall()}
    if "is_captioner" not in cols:
        _conn.execute("ALTER TABLE users ADD COLUMN is_captioner INTEGER NOT NULL DEFAULT 0")
    if reset:
        for table in ("markers", "handovers", "transfers", "slides", "decks", "sessions",
                      "users", "meetings", "meta", "caption_rooms", "caption_room_members",
                      "caption_events", "caption_fragments", "caption_errata",
                      "caption_requests", "caption_citations", "caption_gaps"):
            _conn.execute(f"DELETE FROM {table}")
        _conn.commit()


def close() -> None:
    global _conn
    with _lock:
        if _conn is not None:
            _conn.close()
            _conn = None


def q(sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    with _lock:
        cur = _conn.execute(sql, params)  # type: ignore[union-attr]
        rows = cur.fetchall()
        cur.close()
        return rows


def q1(sql: str, params: tuple = ()) -> sqlite3.Row | None:
    rows = q(sql, params)
    return rows[0] if rows else None


def ex(sql: str, params: tuple = ()) -> None:
    with _lock:
        _conn.execute(sql, params)  # type: ignore[union-attr]


def exmany(sql: str, seq: list[tuple]) -> None:
    with _lock:
        _conn.executemany(sql, seq)  # type: ignore[union-attr]


def commit() -> None:
    with _lock:
        _conn.commit()  # type: ignore[union-attr]
