import { useEffect, useState } from "react";
import type { CaptionLine, CaptionRequest, CaptionsState, Member } from "../types";
import { api } from "../lib/api";
import { fmtMs } from "../lib/format";

interface Props {
  captions: CaptionsState;
  meId: string;
  members: Member[];
  requestFor: CaptionLine | null;
  onClearRequestFor: () => void;
  notify: (kind: "ok" | "err" | "info", text: string) => void;
}

/** 纠错办理：发言人补正请求 + 字幕员核原片段及依据后批准/驳回。
 * 终稿后批准产生有替代关系的勘误；普通参会者不能代别人确认说了什么。 */
export function CaptionRequestsPanel({
  captions,
  meId,
  members,
  requestFor,
  onClearRequestFor,
  notify,
}: Props) {
  const reqs = captions.requests;
  const pending = reqs.filter((r) => r.status === "PENDING");
  const mine = reqs.filter((r) => r.requesterId === meId);

  const wrap = (fn: () => Promise<any>, okText?: string) => async () => {
    try {
      await fn();
      if (okText) notify("ok", okText);
    } catch (e: any) {
      notify("err", e?.message || "操作失败");
    }
  };

  return (
    <section className="panel requests-panel">
      <div className="panel-title">
        <h3>纠错办理</h3>
        <span className="count">{pending.length} 待办</span>
      </div>

      {requestFor && (
        <RequestForm
          line={requestFor}
          meId={meId}
          members={members}
          onDone={(msg) => {
            onClearRequestFor();
            if (msg) notify("ok", msg);
          }}
          onError={(m) => notify("err", m)}
        />
      )}

      {captions.isCaptioner && pending.length > 0 && (
        <div className="req-list">
          <div className="panel-sub">
            <h4>待办理（核原片段及依据）</h4>
          </div>
          {pending.map((r) => (
            <div className="req-card" key={r.id}>
              <div className="req-head">
                <strong>{r.requesterName}</strong>
                <span className="tag">{r.kind === "CONTENT" ? "内容更正" : "发言人归属"}</span>
                <span className="small">
                  片段 #{r.fragmentNo} · {r.finalized ? "已终稿→勘误" : "未终稿→新修订"}
                </span>
              </div>
              <div className="req-compare">
                <div className="req-old">
                  <span className="k">原片段（{r.fragmentSpeaker}）</span>
                  <p>{r.fragmentText}</p>
                </div>
                <div className="req-new">
                  <span className="k">拟更正</span>
                  <p>
                    {r.kind === "CONTENT"
                      ? r.proposedText
                      : `发言人改为：${r.proposedSpeakerName}`}
                  </p>
                </div>
              </div>
              {r.detail && <p className="req-detail">说明：{r.detail}</p>}
              <p className="req-basis">依据：{r.basis}</p>
              <div className="row">
                <button
                  className="primary tiny"
                  onClick={wrap(
                    () => api.captionResolve(r.id, true),
                    r.finalized ? "已批准：产生勘误（替代关系，原终稿可追）" : "已批准：记为字幕员新修订",
                  )}
                >
                  批准
                </button>
                <button
                  className="ghost tiny"
                  onClick={wrap(() => api.captionResolve(r.id, false), "已驳回")}
                >
                  驳回
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      {mine.length > 0 && (
        <div className="req-list">
          <div className="panel-sub">
            <h4>我的补正请求</h4>
          </div>
          {mine.map((r) => (
            <div className="req-mine" key={r.id}>
              <span className={`badge ${r.status.toLowerCase()}`}>
                {r.status === "PENDING" ? "待办理" : r.status === "APPROVED" ? "已批准" : "已驳回"}
              </span>
              <span className="small">
                片段 #{r.fragmentNo} · {r.kind === "CONTENT" ? "内容" : "发言人"}
                {r.resolvedBy ? ` · 由 ${r.resolvedBy} 办理` : ""}
              </span>
            </div>
          ))}
        </div>
      )}

      {!captions.isCaptioner && pending.length === 0 && mine.length === 0 && !requestFor && (
        <p className="hint">
          在字幕行点「纠错」可提出补正请求；只有字幕员能核原片段及依据后办理，
          普通参会者不能代别人确认说了什么。
        </p>
      )}
    </section>
  );
}

function RequestForm({
  line,
  meId,
  members,
  onDone,
  onError,
}: {
  line: CaptionLine;
  meId: string;
  members: Member[];
  onDone: (msg?: string) => void;
  onError: (msg: string) => void;
}) {
  const mineSpeech = line.speakerId === meId;
  const [kind, setKind] = useState<"CONTENT" | "SPEAKER">(mineSpeech ? "CONTENT" : "SPEAKER");
  const [proposedText, setProposedText] = useState(line.text);
  const [proposedSpeakerId, setProposedSpeakerId] = useState("");
  const [basis, setBasis] = useState("");
  const [detail, setDetail] = useState("");

  useEffect(() => {
    setKind(mineSpeech ? "CONTENT" : "SPEAKER");
    setProposedText(line.text);
    setProposedSpeakerId("");
    setBasis("");
    setDetail("");
  }, [line.id, mineSpeech, line.text]);

  const submit = async () => {
    try {
      await api.captionRequest({
        fragmentId: line.id,
        kind,
        detail,
        proposedText: kind === "CONTENT" ? proposedText : null,
        proposedSpeakerId: kind === "SPEAKER" ? proposedSpeakerId || null : null,
        basis,
      });
      onDone("补正请求已提交，待字幕员核原片段及依据后办理");
    } catch (e: any) {
      onError(e?.message || "提交失败");
    }
  };

  return (
    <div className="req-form">
      <div className="panel-sub">
        <h4>
          对片段 #{line.fragmentNo} 提补正（{fmtMs(line.startMs)} · {line.speakerName}）
        </h4>
        <button className="ghost tiny" onClick={() => onDone()}>
          取消
        </button>
      </div>
      <p className="req-orig">原文：{line.text}</p>
      <div className="row">
        <label className="radio">
          <input
            type="radio"
            checked={kind === "CONTENT"}
            onChange={() => setKind("CONTENT")}
            disabled={!mineSpeech}
          />
          内容更正{!mineSpeech && "（只能对自己被归属的发言提）"}
        </label>
        <label className="radio">
          <input type="radio" checked={kind === "SPEAKER"} onChange={() => setKind("SPEAKER")} />
          发言人归属
        </label>
      </div>
      {kind === "CONTENT" ? (
        <input
          value={proposedText}
          onChange={(e) => setProposedText(e.target.value)}
          placeholder="拟更正文本"
        />
      ) : (
        <select value={proposedSpeakerId} onChange={(e) => setProposedSpeakerId(e.target.value)}>
          <option value="">选择真实发言人…</option>
          {members
            .filter((m) => m.status === "ADMITTED")
            .map((m) => (
              <option key={m.id} value={m.id}>
                {m.name}
                {m.id === meId ? "（我认领）" : ""}
              </option>
            ))}
        </select>
      )}
      <input
        value={basis}
        onChange={(e) => setBasis(e.target.value)}
        placeholder="依据（必填，字幕员要核）：如记录时间点、当事人确认"
      />
      <input
        value={detail}
        onChange={(e) => setDetail(e.target.value)}
        placeholder="补充说明（可选）"
      />
      <button className="primary tiny" onClick={submit}>
        提交补正请求
      </button>
    </div>
  );
}
