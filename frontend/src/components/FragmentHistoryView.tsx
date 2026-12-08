import type { FragmentHistory } from "../types";
import { fmtClock, fmtMs } from "../lib/format";

const VERDICT: Record<string, string> = {
  APPLIED: "应用",
  DUPLICATE: "重复",
  STALE: "乱序旧修订",
  REJECTED: "拒绝",
};

/** 片段追溯：全部修订事件（含未生效的）与勘误链。原终稿永远可追。 */
export function FragmentHistoryView({ history }: { history: FragmentHistory }) {
  return (
    <div className="frag-history">
      <div className="hist-section">
        <h4>修订留痕</h4>
        <ul>
          {history.revisions.map((r, i) => (
            <li key={i} className={`hist-rev v-${r.verdict.toLowerCase()}`}>
              <span className="tag">{VERDICT[r.verdict] || r.verdict}</span>
              <span className="small">
                修订{r.revision} · {r.status === "TEMP" ? "临时" : "终稿"} ·{" "}
                {r.sourceKind === "SIMULATOR" ? "模拟端" : r.sourceLabel} · 归属{" "}
                {r.speakerName} · {fmtClock(r.recvAt)}
              </span>
              <p>{r.text}</p>
              {r.reason && <span className="hist-reason">{r.reason}</span>}
            </li>
          ))}
        </ul>
      </div>
      {history.finalText !== null && (
        <div className="hist-section">
          <h4>已确认终稿（可追）</h4>
          <p className="hist-final">{history.finalText}</p>
        </div>
      )}
      {history.errata.length > 0 && (
        <div className="hist-section">
          <h4>勘误（替代关系）</h4>
          <ul>
            {history.errata.map((e) => (
              <li key={e.id} className="hist-errata">
                <span className="tag errata">{e.kind === "CONTENT" ? "内容" : "发言人"}</span>
                <span className="small">
                  {e.approvedBy} 批准 · {fmtClock(e.createdAt)}
                </span>
                {e.kind === "CONTENT" ? (
                  <p>
                    <s>{e.oldText}</s> → <b>{e.newText}</b>
                  </p>
                ) : (
                  <p>
                    发言人：<s>{e.oldSpeaker}</s> → <b>{e.newSpeaker}</b>
                  </p>
                )}
                <span className="hist-reason">依据：{e.basis}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      <p className="hint">
        片段 #{history.fragmentNo} · {fmtMs(history.startMs)}–{fmtMs(history.endMs)} · 首次可读{" "}
        {fmtClock(history.firstReadableAt)} · 显示更新 {history.updates} 次
      </p>
    </div>
  );
}
