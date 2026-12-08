import { useState } from "react";
import type { CaptionsState, Member } from "../types";
import { api } from "../lib/api";

interface Props {
  captions: CaptionsState;
  members: Member[];
  notify: (kind: "ok" | "err" | "info", text: string) => void;
}

/** 字幕房与字幕员权限（仅主持人）：受限房授权/中途撤权、字幕员指定。
 * 会议成员仅取当前有权来源；撤权立即生效。 */
export function CaptionRoomsPanel({ captions, members, notify }: Props) {
  const [label, setLabel] = useState("");
  const admitted = members.filter((m) => m.role === "PARTICIPANT" && m.status === "ADMITTED");
  const restricted = captions.rooms.filter((r) => r.kind === "RESTRICTED");

  const wrap = (fn: () => Promise<any>, okText?: string) => async () => {
    try {
      await fn();
      if (okText) notify("ok", okText);
    } catch (e: any) {
      notify("err", e?.message || "操作失败");
    }
  };

  const accessOf = (roomId: string, userId: string) =>
    captions.rooms
      .find((r) => r.id === roomId)
      ?.members.find((m) => m.userId === userId && !m.revoked);

  return (
    <section className="panel caption-rooms-panel">
      <div className="panel-title">
        <h3>字幕房与字幕员</h3>
        <span className="count">{captions.rooms.length} 个字幕房</span>
      </div>

      <div className="room-create">
        <input
          value={label}
          onChange={(e) => setLabel(e.target.value)}
          placeholder="新受限房名称（如：小会议室）"
        />
        <button
          className="ghost tiny"
          onClick={wrap(async () => {
            await api.captionRoomCreate(label || "受限房");
            setLabel("");
          }, "受限房已创建")}
        >
          建受限房
        </button>
      </div>

      {restricted.length === 0 && (
        <p className="hint">主会场字幕全体已入场成员可见；受限房仅授权成员可见，互不串会。</p>
      )}

      {restricted.map((room) => (
        <div className="room-card" key={room.id}>
          <div className="room-head">
            <strong>{room.label}</strong>
            <span className="tag">受限</span>
          </div>
          {admitted.length === 0 && <p className="hint">暂无已入场参会者。</p>}
          {admitted.map((m) => {
            const has = !!accessOf(room.id, m.id);
            return (
              <div className="room-member" key={m.id}>
                <span>{m.name}</span>
                <button
                  className={`tiny ${has ? "danger" : "ghost"}`}
                  onClick={wrap(
                    () =>
                      has
                        ? api.captionRoomRevoke(room.id, m.id)
                        : api.captionRoomGrant(room.id, m.id),
                    has ? `已中途撤回 ${m.name} 的「${room.label}」权限` : `已授权 ${m.name} 看「${room.label}」`,
                  )}
                >
                  {has ? "撤权" : "授权"}
                </button>
              </div>
            );
          })}
        </div>
      ))}

      <div className="captioner-section">
        <div className="panel-sub">
          <h4>字幕员</h4>
          <span className="count">主持人天然是字幕员</span>
        </div>
        {admitted.length === 0 && <p className="hint">暂无已入场参会者。</p>}
        {admitted.map((m) => (
          <div className="room-member" key={m.id}>
            <span>
              {m.name}
              {m.isCaptioner && <span className="tag host">字幕员</span>}
            </span>
            <button
              className={`tiny ${m.isCaptioner ? "danger" : "ghost"}`}
              onClick={wrap(
                () => api.captionSetCaptioner(m.id, !m.isCaptioner),
                m.isCaptioner ? `已取消 ${m.name} 的字幕员` : `已指定 ${m.name} 为字幕员`,
              )}
            >
              {m.isCaptioner ? "取消字幕员" : "设为字幕员"}
            </button>
          </div>
        ))}
      </div>
    </section>
  );
}
