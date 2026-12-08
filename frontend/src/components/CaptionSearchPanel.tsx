import { useCallback, useEffect, useState } from "react";
import type { CaptionLine, CaptionsState, FragmentHistory, Member } from "../types";
import { api } from "../lib/api";
import { captionCopyText, fmtMs } from "../lib/format";
import { FragmentHistoryView } from "./FragmentHistoryView";

interface Props {
  captions: CaptionsState;
  members: Member[];
  onCite: (line: CaptionLine) => void;
  onCopyCitation: (c: CaptionsState["citations"][number]) => void;
  onClose: () => void;
  notify: (kind: "ok" | "err" | "info", text: string) => void;
}

type FinalLine = CaptionLine & { errataCount?: number };

/** 终稿检索引用页：只检索已确认终稿（含已勘误片段）；引用保存当时快照，
 * 之后更正只打「需复核」，不悄悄改已发出的说明。 */
export function CaptionSearchPanel({ captions, members, onCite, onCopyCitation, onClose, notify }: Props) {
  const [q, setQ] = useState("");
  const [speakerId, setSpeakerId] = useState("");
  const [results, setResults] = useState<FinalLine[]>([]);
  const [history, setHistory] = useState<Record<string, FragmentHistory>>({});
  const [loading, setLoading] = useState(false);

  const search = useCallback(async () => {
    setLoading(true);
    try {
      setResults((await api.captionFinals(q, speakerId || undefined)) as FinalLine[]);
    } catch (e: any) {
      notify("err", e?.message || "检索失败");
    } finally {
      setLoading(false);
    }
  }, [q, speakerId, notify]);

  useEffect(() => {
    search();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [captions.stats.fragments, captions.stats.corrections]);

  const toggleHistory = async (id: string) => {
    if (history[id]) {
      setHistory((h) => {
        const n = { ...h };
        delete n[id];
        return n;
      });
      return;
    }
    try {
      const h = (await api.captionHistory(id)) as FragmentHistory;
      setHistory((m) => ({ ...m, [id]: h }));
    } catch (e: any) {
      notify("err", e?.message || "追溯加载失败");
    }
  };

  const uncite = async (id: string) => {
    try {
      await api.captionUncite(id);
      notify("ok", "引用已撤回");
    } catch (e: any) {
      notify("err", e?.message || "撤回失败");
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal search-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h3>终稿检索与引用</h3>
          <button className="ghost tiny" onClick={onClose}>
            ✕ 关闭
          </button>
        </div>
        <p className="hint">
          只检索已确认终稿（含已勘误片段，原终稿可追）。引用保存当时文本与状态快照；
          片段之后更正只在引用上打「需复核」，不会悄悄改掉已发出的说明。模拟识别输出不作为实际录音证明。
        </p>

        <div className="search-row">
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="关键词（命中当前文本或原终稿）…"
            onKeyDown={(e) => e.key === "Enter" && search()}
          />
          <select value={speakerId} onChange={(e) => setSpeakerId(e.target.value)}>
            <option value="">全部发言人</option>
            {members
              .filter((m) => m.status === "ADMITTED")
              .map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
          </select>
          <button className="primary tiny" onClick={search} disabled={loading}>
            检索
          </button>
        </div>

        <div className="search-results">
          {results.length === 0 && <div className="empty">暂无终稿片段</div>}
          {results.map((r) => (
            <div className="result-card" key={r.id}>
              <div className="result-main">
                <span className="cap-time">
                  {fmtMs(r.startMs)}–{fmtMs(r.endMs)}
                </span>
                <span className="cap-speaker">{r.speakerName}</span>
                <span className="result-text">{r.text}</span>
                {r.errataId ? (
                  <span className="cap-badge errata">已勘误</span>
                ) : (
                  <span className="cap-badge final">终稿</span>
                )}
              </div>
              <div className="result-actions">
                <button className="ghost tiny" onClick={() => onCite(r)}>
                  引用
                </button>
                <button className="ghost tiny" onClick={() => toggleHistory(r.id)}>
                  {history[r.id] ? "收起" : "追溯"}
                </button>
              </div>
              {history[r.id] && <FragmentHistoryView history={history[r.id]} />}
            </div>
          ))}
        </div>

        <div className="citation-list">
          <div className="panel-sub">
            <h4>我的引用（{captions.citations.length}）</h4>
          </div>
          {captions.citations.length === 0 && (
            <div className="empty">还没有引用。在字幕行或检索结果上点「引用」。</div>
          )}
          {captions.citations.map((c) => (
            <div className={`citation ${c.needsReview ? "needs-review" : ""}`} key={c.id}>
              <div className="citation-head">
                <span className={`cap-badge ${c.status === "TEMP" ? "temp" : c.status === "ERRATA" ? "errata" : "final"}`}>
                  {c.status === "TEMP" ? "引用时为临时" : c.status === "ERRATA" ? "引用时为勘误后" : "引用时为终稿"}
                </span>
                <span className="small">
                  {c.speakerLabel} · {fmtMs(c.startMs)}
                </span>
                {c.needsReview && <span className="cap-badge review">需复核</span>}
              </div>
              <p className="citation-text">{c.text}</p>
              {c.needsReview && <p className="review-note">⚠ {c.reviewNote || "该片段在引用后有更正"}</p>}
              <div className="row">
                <button className="ghost tiny" onClick={() => onCopyCitation(c)}>
                  复制（带状态标记）
                </button>
                <button className="ghost tiny" onClick={() => uncite(c.id)}>
                  撤回
                </button>
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
