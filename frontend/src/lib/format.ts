export function fmtSeconds(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "—";
  if (seconds < 1) return `${Math.round(seconds * 1000)} 毫秒`;
  const s = Math.round(seconds * 100) / 100;
  if (s < 60) return `${s} 秒`;
  return `${(s / 60).toFixed(1)} 分钟`;
}

export function fmtClock(ts: number | null | undefined): string {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  return d.toLocaleTimeString("zh-CN", { hour12: false });
}

export function fmtBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`;
}

/** 发言时间轴 mm:ss（字幕片段起止用）。 */
export function fmtMs(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000));
  const m = Math.floor(s / 60);
  return `${String(m).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

/** 相对首次字幕事件的秒偏移（首次可读时间从事件算）。 */
export function fmtOffset(at: number, startAt: number | null): string {
  if (!startAt) return "—";
  const d = at - startAt;
  return `${d < 0 ? "-" : "+"}${d.toFixed(1)}s`;
}

/** 复制/引用文本：永远带状态标记，绝不输出不带状态的假定稿。 */
export function captionCopyText(c: {
  status: "TEMP" | "FINAL" | "ERRATA";
  speakerLabel: string;
  startMs: number;
  text: string;
}): string {
  const head =
    c.status === "TEMP"
      ? "【临时字幕·尚未终稿，内容可能更正】"
      : c.status === "ERRATA"
        ? "【勘误后文本·原终稿可追】"
        : "【终稿】";
  return `${head}${c.speakerLabel} ${fmtMs(c.startMs)}：${c.text}`;
}

