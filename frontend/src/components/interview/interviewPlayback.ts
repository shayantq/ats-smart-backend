import type { InterviewAnalyticsReport, PlaybackPart } from "../../types/interview";

export function verifiedParts(report: InterviewAnalyticsReport) {
  if (report.playback_verified !== true || report.synchronization !== "synchronized" ||
      !report.analysis_version || !report.summary?.recording_ref || !Array.isArray(report.playback_parts)) return [];
  const parts = report.playback_parts;
  const duration = report.summary.duration_ms;
  if (!duration || !Number.isFinite(duration)) return [];
  const valid = parts.every((p, index) => {
    if (!p || !Number.isSafeInteger(p.index) || p.index < 0 || !Number.isSafeInteger(p.size) || p.size <= 0 ||
        !/^[a-f0-9]{64}$/.test(p.identity) || !Array.isArray(p.anchors) || p.anchors.length < 2 ||
        !Array.isArray(p.ranges) || !p.ranges.length || !Number.isFinite(p.duration_ms)) return false;
    const anchors = p.anchors;
    if (!anchors.every((pair, i) => Array.isArray(pair) && pair.length === 2 && pair.every(Number.isFinite) &&
        (i === 0 ? pair[0] === 0 && pair[1] >= 0 :
          pair[0] > anchors[i - 1][0] && pair[1] > anchors[i - 1][1]))) return false;
    const last = anchors[anchors.length - 1];
    const previous = parts[index - 1]?.anchors;
    return last[0] === p.duration_ms && last[1] <= duration + 0.5 &&
      (!previous || previous[previous.length - 1][1] <= anchors[0][1]) &&
      p.ranges.every((range, i) => Array.isArray(range) && range.length === 2 && range.every(Number.isFinite) &&
        range[0] >= (i ? p.ranges[i - 1][1] : anchors[0][1]) && range[0] < range[1] && range[1] <= last[1]);
  });
  return valid && new Set(parts.map(p => p.index)).size === parts.length ? parts : [];
}

export function mapTime(part: PlaybackPart, ms: number, from: "analysis" | "playback") {
  const x = from === "analysis" ? 1 : 0;
  const y = 1 - x;
  const i = part.anchors.findIndex(pair => pair[x] > ms);
  if (i <= 0 || !Number.isFinite(ms)) return null;
  const a = part.anchors[i - 1], b = part.anchors[i];
  const target = a[y] + (ms - a[x]) * (b[y] - a[y]) / (b[x] - a[x]);
  const time = x ? ms : target;
  return part.ranges.some(([lo, hi]) => lo <= time && time < hi) ? target : null;
}

export function destination(parts: PlaybackPart[], ms: number) {
  for (const part of parts) {
    const time = mapTime(part, ms, "analysis");
    if (time !== null) return { part, time };
  }
  return null;
}

export function stamp(ms: number, precise = true) {
  const total = Math.floor(ms / 1000);
  const two = (n: number) => String(n).padStart(2, "0");
  const seconds = two(Math.floor(total / 60) % 60) + ":" + two(total % 60);
  const fraction = Math.floor(ms % 1000);
  return ((total >= 3600 ? two(Math.floor(total / 3600)) + ":" : "") + seconds +
    (precise && fraction ? "٫" + String(fraction).padStart(3, "0") : "")).replace(/\d/g, d => "۰۱۲۳۴۵۶۷۸۹"[+d]);
}

type Window = NonNullable<InterviewAnalyticsReport["timeline"]>[number];
export type Point = Partial<Window> & { audio?: number | null; video?: number | null };

export function measurements(windows: Point[], rows: InterviewAnalyticsReport["evidence"]) {
  const evidence = new Map((Array.isArray(rows) ? rows : []).filter(r => Number.isInteger(r?.id)).map(r => [r.id, r]));
  const points: { time: number; audio: number | null; video: number | null }[] = [];
  let end = 0;
  const finite = (n?: number | null) => typeof n === "number" && Number.isFinite(n) ? n : null;
  for (const w of windows) {
    if (!Array.isArray(w.segments)) {
      if (finite(w.start_ms) !== null) points.push({ time: w.start_ms!, audio: finite(w.audio), video: finite(w.video) });
      continue;
    }
    for (const s of w.segments) {
      if (!s || !Number.isSafeInteger(s.start_ms) || !Number.isSafeInteger(s.end_ms) ||
          s.start_ms < end || s.end_ms <= s.start_ms) continue;
      if (s.start_ms > end) points.push({ time: end, audio: null, video: null });
      const read = (kind: "audio" | "video", id: number | null) => {
        const row = id == null ? null : evidence.get(id);
        if (!row || row.kind !== kind || !(row.start_ms <= s.start_ms && s.end_ms <= row.end_ms) ||
            s.gaps?.includes(kind)) return null;
        if (kind === "audio") return row.quality === "ok" ? finite(row.rms_dbfs) : null;
        const value = finite(row.confidence);
        return row.quality === "available" && value !== null && value >= 0 && value <= 100 ? value : null;
      };
      points.push({ time: s.start_ms, audio: read("audio", s.audio_id), video: read("video", s.video_id) });
      end = s.end_ms;
    }
  }
  if (end) points.push({ time: end, audio: null, video: null });
  return points;
}
