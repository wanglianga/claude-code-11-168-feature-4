import { useEffect, useState } from "react";
import type { CaptionScenario, CaptionsState, Member } from "../types";
import { api } from "../lib/api";
import { fmtMs, fmtOffset } from "../lib/format";

interface Props {
  captions: CaptionsState;
  members: Member[];
  isHost: boolean;
  isCaptioner: boolean;
  mainRoomId: string | null;
  notify: (kind: "ok" | "err" | "info", text: string) => void;
}

const VERDICT_LABEL: Record<string, { label: string; cls: string }> = {
  APPLIED: { label: "应用", cls: "ok" },
  DUPLICATE: { label: "重复", cls: "dim" },
  STALE: { label: "乱序旧修订", cls: "warn" },
  REJECTED: { label: "拒绝", cls: "bad" },
};

/** 模拟事件推进：场景脚本按真实时钟逐条注入统一摄入规则；统计从事件现算。 */
export function CaptionSimPanel({ captions, members, isHost, isCaptioner, mainRoomId, notify }: Props) {
  const [scenarios, setScenarios] = useState<CaptionScenario[]>([]);
  const [picked, setPicked] = useState("");
  const sim = captions.sim;

  useEffect(() => {
    api
      .captionScenarios()
      .then((s) => {
        setScenarios(s as CaptionScenario[]);
        if (s.length && !picked) setPicked(s[0].name);
      })
      .catch(() => undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const wrap = (fn: () => Promise<any>, okText?: string) => async () => {
    try {
      await fn();
      if (okText) notify("ok", okText);
    } catch (e: any) {
      notify("err", e?.message || "操作失败");
    }
  };

  const st = captions.stats;
  const feed = captions.events.slice(-14);
  const pickedDesc = scenarios.find((s) => s.name === picked)?.desc;

  return (
    <section className="panel sim-panel">
      <div className="panel-title">
        <h3>模拟事件推进</h3>
        <span className="count">
          {sim?.running ? (sim.paused ? "已暂停" : "推进中") : "空闲"}
        </span>
      </div>

      {isHost && (
        <div className="sim-controls">
          <select value={picked} onChange={(e) => setPicked(e.target.value)}>
            {scenarios.map((s) => (
              <option key={s.name} value={s.name}>
                {s.label}
              </option>
            ))}
          </select>
          <div className="row">
            <button
              className="primary tiny"
              onClick={wrap(() => api.captionSimStart(picked), "场景已开始：事件按真实时钟注入")}
            >
              ▶ 开始
            </button>
            {sim?.running && !sim.paused && (
              <button className="ghost tiny" onClick={wrap(() => api.captionSimPause(true))}>
                ⏸ 暂停
              </button>
            )}
            {sim?.running && sim.paused && (
              <button className="ghost tiny" onClick={wrap(() => api.captionSimPause(false))}>
                继续
              </button>
            )}
            <button className="ghost tiny" onClick={wrap(() => api.captionSimStep(), "已单步注入一条")}>
              ⏭ 单步
            </button>
            <button
              className="danger tiny"
              onClick={wrap(() => api.captionReset(), "字幕数据已重置")}
            >
              重置字幕
            </button>
          </div>
          {pickedDesc && <p className="hint">{pickedDesc}</p>}
          {sim?.scenario && (
            <div className="sim-progress">
              <div className="transport-bar">
                <div
                  className="fill"
                  style={{
                    width: `${sim.totalMs ? Math.min(100, ((sim.clockMs ?? 0) / sim.totalMs) * 100) : 0}%`,
                  }}
                />
              </div>
              <span className="small">
                {sim.scenarioLabel} · 时钟 {fmtMs(sim.clockMs ?? 0)} / {fmtMs(sim.totalMs ?? 0)} · 已注入{" "}
                {sim.injected}/{sim.total}
              </span>
            </div>
          )}
        </div>
      )}

      <div className="sim-stats">
        <div>
          <span>片段</span>
          <strong>{st.fragments}</strong>
        </div>
        <div>
          <span>初显</span>
          <strong>{st.firstDisplays}</strong>
        </div>
        <div>
          <span>更正</span>
          <strong>{st.corrections}</strong>
        </div>
        <div>
          <span>缺口</span>
          <strong>{st.gaps}</strong>
        </div>
        <div>
          <span>应用</span>
          <strong>{st.applied}</strong>
        </div>
        <div>
          <span>重复/乱序/拒绝</span>
          <strong>
            {st.duplicates}/{st.stale}/{st.rejected}
          </strong>
        </div>
      </div>
      <p className="hint">初显/更正/首次可读时间均由事件流现算，不是播放固定终稿。</p>

      {captions.lines.length > 0 && (
        <div className="first-readable">
          <span className="k">首次可读</span>
          <span className="v">
            {captions.lines.map((l) => (
              <em key={l.id}>
                #{l.fragmentNo} {fmtOffset(l.firstReadableAt, captions.captionStartAt)}
              </em>
            ))}
          </span>
        </div>
      )}

      <div className="event-feed">
        <div className="panel-sub">
          <h4>事件留痕</h4>
          <span className="count">{captions.events.length} 条</span>
        </div>
        {feed.length === 0 && <div className="empty">暂无事件</div>}
        <ul>
          {feed.map((e) => {
            const v = VERDICT_LABEL[e.verdict] || VERDICT_LABEL.APPLIED;
            return (
              <li key={e.id} className={`ev v-${v.cls}`}>
                <span className="ev-seq">#{e.arrivalSeq}</span>
                <span className="ev-src">{e.sourceKind === "SIMULATOR" ? "模拟端" : e.sourceLabel}</span>
                <span className="ev-what">
                  片段{e.fragmentNo} · 修订{e.revision} · {e.status === "TEMP" ? "临时" : "终稿"} ·{" "}
                  {e.speakerName}
                </span>
                <span className={`ev-verdict ${v.cls}`}>{v.label}</span>
                {e.reason && <span className="ev-reason">{e.reason}</span>}
              </li>
            );
          })}
        </ul>
      </div>

      {isCaptioner && mainRoomId && (
        <ManualEntry mainRoomId={mainRoomId} members={members} notify={notify} />
      )}
    </section>
  );
}

/** 本地字幕员手动录入片段事件（与模拟端走同一摄入规则）。 */
function ManualEntry({
  mainRoomId,
  members,
  notify,
}: {
  mainRoomId: string;
  members: Member[];
  notify: (k: "ok" | "err" | "info", t: string) => void;
}) {
  const [speakerId, setSpeakerId] = useState("");
  const [fragmentNo, setFragmentNo] = useState("1");
  const [startMs, setStartMs] = useState("0");
  const [endMs, setEndMs] = useState("2000");
  const [revision, setRevision] = useState("0");
  const [status, setStatus] = useState("TEMP");
  const [text, setText] = useState("");

  const submit = async () => {
    try {
      const r = await api.captionEvent({
        roomId: mainRoomId,
        sourceKind: "CAPTIONER",
        speakerId: speakerId || null,
        fragmentNo: Number(fragmentNo),
        startMs: Number(startMs),
        endMs: Number(endMs),
        revision: Number(revision),
        status,
        text,
      });
      notify("ok", `已录入：${r.verdict}${r.reason ? `（${r.reason}）` : ""}`);
      setText("");
    } catch (e: any) {
      notify("err", e?.message || "录入失败");
    }
  };

  return (
    <details className="manual-entry">
      <summary>字幕员手动录入</summary>
      <div className="manual-grid">
        <label>
          发言人
          <select value={speakerId} onChange={(e) => setSpeakerId(e.target.value)}>
            <option value="">未识别</option>
            {members
              .filter((m) => m.status === "ADMITTED")
              .map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
          </select>
        </label>
        <label>
          片段号
          <input value={fragmentNo} onChange={(e) => setFragmentNo(e.target.value)} />
        </label>
        <label>
          开始 ms
          <input value={startMs} onChange={(e) => setStartMs(e.target.value)} />
        </label>
        <label>
          结束 ms
          <input value={endMs} onChange={(e) => setEndMs(e.target.value)} />
        </label>
        <label>
          修订序
          <input value={revision} onChange={(e) => setRevision(e.target.value)} />
        </label>
        <label>
          标记
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="TEMP">临时</option>
            <option value="FINAL">终稿</option>
          </select>
        </label>
        <label className="span2">
          文本
          <input
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="片段文本（≤500 字）"
          />
        </label>
        <button className="primary tiny" onClick={submit}>
          录入事件
        </button>
      </div>
    </details>
  );
}
