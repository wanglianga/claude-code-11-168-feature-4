import { useEffect, useMemo, useRef } from "react";
import type { CaptionGap, CaptionLine, CaptionsState } from "../types";
import { fmtMs, fmtOffset } from "../lib/format";

interface Props {
  captions: CaptionsState;
  meId: string;
  onCite: (line: CaptionLine) => void;
  onCopy: (line: CaptionLine) => void;
  onRequestFix: (line: CaptionLine) => void;
  onShowHistory: (line: CaptionLine) => void;
  onOpenSearch: () => void;
  onRetransmit: (gap: CaptionGap) => void;
}

type Item =
  | { kind: "line"; key: string; line: CaptionLine }
  | { kind: "gap"; key: string; gap: CaptionGap };

/** 实时字幕栏：临时稿先行协议。片段身份与屏幕行号无关，按 (发言时间, 到达序)
 * 稳定排列；缺失片段显示时间缺口，不用邻句拼新话。 */
export function CaptionBar({
  captions,
  meId,
  onCite,
  onCopy,
  onRequestFix,
  onShowHistory,
  onOpenSearch,
  onRetransmit,
}: Props) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const items = useMemo<Item[]>(() => {
    const out: Item[] = [];
    for (const room of captions.rooms) {
      const lines = captions.lines.filter((l) => l.roomId === room.id);
      const gaps = captions.gaps.filter((g) => g.roomId === room.id);
      const merged: Item[] = lines.map((line) => ({ kind: "line", key: line.id, line }));
      for (const gap of gaps) {
        // 缺口按片段号落在相邻片段之间（时间缺口），绝不拼邻句冒充内容。
        const idx = merged.findIndex(
          (it) => it.kind === "line" && it.line.fragmentNo > gap.fragmentNo,
        );
        const item: Item = { kind: "gap", key: gap.id, gap };
        if (idx === -1) merged.push(item);
        else merged.splice(idx, 0, item);
      }
      out.push(...merged);
    }
    return out;
  }, [captions.lines, captions.gaps, captions.rooms]);

  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [captions.lines.length, captions.gaps.length]);

  const st = captions.stats;
  const roomLabel = captions.rooms.map((r) => r.label).join(" + ") || "无";

  return (
    <section className="caption-bar" aria-label="实时字幕">
      <div className="caption-head">
        <div className="caption-title">
          <strong>实时字幕</strong>
          <span className="tag proto">临时稿先行</span>
          <span className="caption-rooms">{roomLabel}</span>
        </div>
        <div className="caption-head-actions">
          <span className="caption-stat">
            片段 <b>{st.fragments}</b> · 初显 <b>{st.firstDisplays}</b> · 更正{" "}
            <b>{st.corrections}</b>
            {st.gaps > 0 && (
              <>
                {" "}
                · 缺口 <b className="warn-text">{st.gaps}</b>
              </>
            )}
          </span>
          <button className="ghost tiny" onClick={onOpenSearch}>
            终稿检索与引用
          </button>
        </div>
      </div>
      <div className="caption-disclaimer">
        模拟识别输出，不作为实际录音证明；标「临时」的内容可能随后更正，复制/引用会带状态标记。
      </div>

      <div className="caption-lines" ref={scrollRef}>
        {items.length === 0 && (
          <div className="empty">字幕流已就绪，暂无片段。片段到达即显示；缺失会显示时间缺口。</div>
        )}
        {items.map((it) =>
          it.kind === "gap" ? (
            <div className="caption-gap" key={it.key}>
              <span className="gap-icon">⌇</span>
              片段 #{it.gap.fragmentNo} 缺失 · 时间缺口 · 已请求补传 ×
              {it.gap.retransmitRequested}
              <button
                className="ghost tiny"
                onClick={() => onRetransmit(it.gap)}
                title="字幕员/主持人再次请求补传"
              >
                再次请求补传
              </button>
            </div>
          ) : (
            <CaptionLineRow
              key={it.key}
              line={it.line}
              meId={meId}
              startAt={captions.captionStartAt}
              onCite={onCite}
              onCopy={onCopy}
              onRequestFix={onRequestFix}
              onShowHistory={onShowHistory}
            />
          ),
        )}
      </div>
    </section>
  );
}

function CaptionLineRow({
  line,
  meId,
  startAt,
  onCite,
  onCopy,
  onRequestFix,
  onShowHistory,
}: {
  line: CaptionLine;
  meId: string;
  startAt: number | null;
  onCite: (l: CaptionLine) => void;
  onCopy: (l: CaptionLine) => void;
  onRequestFix: (l: CaptionLine) => void;
  onShowHistory: (l: CaptionLine) => void;
}) {
  const corrected = line.updates > 1;
  return (
    <div
      className={`caption-line st-${line.status.toLowerCase()} ${line.errataId ? "has-errata" : ""}`}
    >
      <span className="cap-time">
        {fmtMs(line.startMs)}–{fmtMs(line.endMs)}
      </span>
      <span className="cap-speaker">{line.speakerName}</span>
      <button className="cap-text" onClick={() => onShowHistory(line)} title="查看修订与勘误追溯">
        {line.text}
      </button>
      <span className="cap-badges">
        {line.status === "TEMP" ? (
          <span className="cap-badge temp">临时·可能更正</span>
        ) : (
          <span className="cap-badge final">终稿</span>
        )}
        {line.errataId && <span className="cap-badge errata">已勘误</span>}
        {corrected && <span className="cap-badge corrected">更正×{line.updates - 1}</span>}
        {line.late && <span className="cap-badge late">补入</span>}
        <span className="cap-first" title="首次可读时间（从事件算）">
          初显 {fmtOffset(line.firstReadableAt, startAt)}
        </span>
      </span>
      <span className="cap-actions">
        <button className="ghost tiny" onClick={() => onCopy(line)}>
          复制
        </button>
        <button className="ghost tiny" onClick={() => onCite(line)}>
          引用
        </button>
        <button className="ghost tiny" onClick={() => onRequestFix(line)}>
          纠错
        </button>
      </span>
    </div>
  );
}
