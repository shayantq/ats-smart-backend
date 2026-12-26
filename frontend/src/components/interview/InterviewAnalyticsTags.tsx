import { useId, useState } from "react";
import type { AnalyticsTag, InterviewAnalyticsReport } from "../../types/interview";

type Evidence = NonNullable<InterviewAnalyticsReport["evidence"]>[number];
type Filter = "all" | AnalyticsTag["modality"];
const filters: Filter[] = ["all", "audio", "video", "multimodal"];
const names = { all: "همه", audio: "صوتی", video: "تصویری", multimodal: "صوت و تصویر" };
const labels = new Map([
  ["EXTENDED_SPEECH_PAUSE", "مکث گفتار"],
  ["AUDIO_LEVEL_VARIATION", "تغییر سطح صدا"],
  ["LOW_AUDIO_QUALITY", "کیفیت پایین صدا"],
  ["FACE_VISIBILITY_INTERRUPTION", "چهره تشخیص داده نشد"],
  ["INSUFFICIENT_VISUAL_DATA", "دادهٔ تصویری ناکافی"],
  ["CONCURRENT_LOW_AUDIO_AND_VISUAL_QUALITY", "افت هم‌زمان کیفیت صدا و تصویر"],
]);
const observations = new Map([
  ["ok", "کیفیت مناسب"], ["available", "داده در دسترس است"],
  ["low_audio_quality", "کیفیت پایین صدا"], ["insufficient_visual_data", "دادهٔ تصویری ناکافی"],
  ["invalid", "دادهٔ نامعتبر"], ["single_face", "یک چهره تشخیص داده شد"],
  ["no_face", "چهره تشخیص داده نشد"], ["multiple_faces", "چند چهره تشخیص داده شد"],
  ["face_out_of_frame", "چهره خارج از قاب"], ["possible_occlusion", "احتمال پوشیدگی تصویر"],
  ["backlighting", "نور از پشت"], ["underexposure", "نوردهی کم"], ["overexposure", "نوردهی زیاد"],
  ["blur", "تاری تصویر"], ["insufficient_resolution", "وضوح ناکافی"], ["poor_lighting", "نور نامناسب"],
  ["camera_interruption", "وقفه در تصویر دوربین"], ["extreme_view_angle", "زاویهٔ دید نامناسب"],
  ["multiple_poses", "چند وضعیت بدنی در قاب"], ["missing_measurements", "اندازه‌گیری ناقص"],
]);

const number = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 6 });
const digits = (n: number, width = 2) => String(n).padStart(width, "0").replace(/\d/g, d => "۰۱۲۳۴۵۶۷۸۹"[+d]);
const valid = (ms: number) => Number.isSafeInteger(ms) && ms >= 0;
const interval = (item: Pick<AnalyticsTag, "start_ms" | "end_ms">) =>
  valid(item.start_ms) && valid(item.end_ms) && item.end_ms > item.start_ms;

function clock(ms: number) {
  const hours = Math.floor(ms / 3600000);
  return (hours ? digits(hours) + ":" : "") + digits(Math.floor(ms / 60000) % 60) + ":" +
    digits(Math.floor(ms / 1000) % 60) + (ms % 1000 ? "٫" + digits(ms % 1000, 3) : "");
}

function Times({ start_ms: start, end_ms: end }: Pick<AnalyticsTag, "start_ms" | "end_ms">) {
  if (!valid(start) && !(valid(end) && end > 0)) return <span>زمان ناموجود</span>;
  return <span className="flex flex-wrap gap-x-2 tabular-nums">
    {valid(start) && <span>از <bdi dir="ltr">{clock(start)}</bdi></span>}
    {valid(end) && end > 0 && (!valid(start) || end > start) && <span>تا <bdi dir="ltr">{clock(end)}</bdi></span>}
    {valid(start) && valid(end) && end > start
      ? <span>مدت <bdi dir="ltr">{clock(end - start)}</bdi></span>
      : <span>بازه ناقص یا نامعتبر است</span>}
  </span>;
}

function RecordDetails({ item }: { item: Evidence }) {
  const { kind, quality, face_status, supported, snr_db, rms_dbfs, confidence, issues } = item;
  const notes = new Set([quality, face_status, ...(Array.isArray(issues) ? issues : [])]
    .filter((key): key is string => Boolean(key))
    .map(key => observations.get(key) ?? "جزئیات کیفیت نامشخص است"));
  return <>
    <strong>{kind === "audio" ? "صدا" : kind === "video" ? "تصویر" : kind === "pause" ? "مکث" : "نوع نامشخص"}</strong>
    <Times {...item} />
    {kind === "audio" && <>
      <p>نسبت سیگنال به نویز · {Number.isFinite(snr_db) ? <bdi>{number.format(snr_db!)} دسی‌بل</bdi> : "ناموجود"}</p>
      <p>سطح مؤثر صدا · {Number.isFinite(rms_dbfs) ? <bdi dir="ltr">{number.format(rms_dbfs!)} dBFS</bdi> : "ناموجود"}</p>
    </>}
    {kind === "pause" && <p>پوشش پیوستهٔ صوت · {supported === true ? "تأیید شده" : supported === false ? "ناکافی" : "نامشخص"}</p>}
    {kind === "video" && <p>اطمینان به کیفیت داده · {typeof confidence === "number" && confidence >= 0 && confidence <= 100
      ? number.format(confidence) + " از ۱۰۰" : "ناموجود"}</p>}
    {notes.size > 0 && <p>{[...notes].join("، ")}</p>}
  </>;
}

// فقط رابط پخشِ مجاز می‌تواند نگاشت تأییدشدهٔ همین ضبط را ارائه کند.
type Playback = {
  sourceAuthorized: () => boolean;
  mapToPlaybackMs: (analysisMs: number, recordingRef: string) => number | null;
  onSeek: (playbackMs: number) => void | Promise<void>;
};
type Props = {
  report: Omit<InterviewAnalyticsReport, "playback_verified"> & { playback_verified?: boolean };
  onSelect: (tag: AnalyticsTag | null) => void;
  selection: AnalyticsTag | null;
  playback?: Playback;
};

function Navigation({ tag, playback }: { tag: AnalyticsTag; playback?: Playback }) {
  const [failed, setFailed] = useState(false);
  function target() {
    try {
      if (!interval(tag) || !tag.recording_ref || !playback?.sourceAuthorized()) return null;
      const ms = playback.mapToPlaybackMs(tag.start_ms, tag.recording_ref);
      return ms !== null && Number.isFinite(ms) && ms >= 0 ? ms : null;
    } catch { return null; }
  }
  async function seek() {
    const ms = target();
    if (ms === null || !playback) return setFailed(true);
    try { await playback.onSeek(ms); } catch { setFailed(true); }
  }
  if (failed || target() === null) return <p role="status">رفتن به ویدیو در دسترس نیست. دسترسی به ضبط یا نگاشت زمان این رخداد معتبر نیست.</p>;
  return <button type="button" className={control} onClick={seek}>رفتن به زمان رخداد در ویدیو</button>;
}

const control = "min-h-11 rounded-xl border border-rule px-3 py-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-teal-600 dark:focus-visible:outline-teal-300";
const active = "border-teal-700 bg-teal-50 text-teal-950 dark:border-teal-300 dark:bg-teal-950 dark:text-teal-100";

export default function InterviewAnalyticsTags({ report, onSelect: select, selection, playback }: Props) {
  const id = useId();
  const [filter, setFilter] = useState<Filter>("all");
  const tags = Array.isArray(report.tags) ? report.tags : [];
  const events = tags.filter(tag => typeof tag?.code === "string" && tag.code.trim() &&
    (tag.modality !== "multimodal" || report.synchronization === "synchronized"));
  const visible = events.filter(tag => filter === "all" || tag.modality === filter)
    .sort((a, b) => (valid(a.start_ms) ? a.start_ms : Infinity) - (valid(b.start_ms) ? b.start_ms : Infinity));
  const records = new Map<number, Evidence>();
  if (selection && Array.isArray(report.evidence)) {
    for (const row of report.evidence) if (Number.isSafeInteger(row?.id)) records.set(row.id, row);
  }
  const unavailable = !Array.isArray(report.tags) || (tags.length > 0 && !events.length);

  return <section dir="rtl" aria-labelledby={id} className="min-w-0 space-y-3 text-sm [overflow-wrap:anywhere]">
    <h5 id={id} className="font-bold">برچسب‌های تحلیلی{!unavailable && " · " + number.format(events.length)}</h5>
    {unavailable ? <p>برچسب‌های تحلیلی در دسترس نیستند.</p> : !events.length ?
      <p>رخداد قابل نمایشی در گزارش ثبت نشده است.</p> : <>
      <p className="text-muted">زمان‌ها از آغاز تحلیل هستند. برای دیدن شواهد، یک رخداد را انتخاب کنید.</p>
      {!report.playback_verified && <p className="text-caption">تطبیق زمان تحلیل با ضبط تأیید نشده است. رفتن به ویدیو در دسترس نیست.</p>}
      {tags.length > events.length && <p>برخی رخدادها به دلیل نقص داده یا نبود همگام‌سازی در دسترس نیستند.</p>}
      <div className="flex flex-wrap gap-2" role="group" aria-label="فیلتر نوع رخداد">
        {filters.map(key => <button key={key} type="button" aria-label={names[key]} aria-pressed={key === filter}
          aria-describedby={id + key} className={control + (key === filter ? " " + active : " hover:bg-wash")}
          onClick={() => { if (key !== filter) { setFilter(key); select(null); } }}>
          {names[key]} <span id={id + key}>{number.format(key === "all" ? events.length : events.filter(t => t.modality === key).length)}</span>
        </button>)}
      </div>
      {!visible.length && <p role="status">در این دسته رخدادی ثبت نشده است.</p>}
      <ul className="flex flex-wrap gap-2">
        {visible.map((tag, index) => {
          const open = tag === selection;
          const refs = Array.isArray(tag.evidence_ids) ? tag.evidence_ids : [];
          const modality = ["audio", "video", "multimodal"].includes(tag.modality) ? names[tag.modality] : "نوع نامشخص";
          const title = labels.get(tag.code) || (typeof tag.label === "string" && tag.label.trim()) || "رخداد ناشناخته";
          return <li key={index} className={open ? "w-full" : "max-w-full"}>
            <button type="button" aria-expanded={open} aria-controls={open ? id + "-details" : undefined}
              onClick={() => select(open ? null : tag)}
              className={control + " grid max-w-full gap-1 text-start text-caption " + (open ? active : "hover:bg-wash")}>
              <span className="flex flex-wrap gap-x-2"><strong className="text-sm">{title}</strong>{modality}</span>
              <Times {...tag} />
              {tag.code === "AUDIO_LEVEL_VARIATION" && <span>تغییر سطح · {Number.isFinite(tag.delta_db)
                ? number.format(tag.delta_db!) + " دسی‌بل" : "ناموجود"}</span>}
              <span>{open ? "بستن شواهد" : "مشاهدهٔ شواهد"}</span>
            </button>
            {open && <section id={id + "-details"} aria-label="شواهد رخداد" className="mt-2 space-y-2 rounded-xl bg-wash p-3">
              <h6 className="font-semibold">{modality} · <bdi dir="ltr">{tag.code}</bdi></h6>
              <Times {...tag} />
              {tag.code === "AUDIO_LEVEL_VARIATION" && <p>زمان تغییر سطح مؤثر صدا بین دو بازهٔ متوالی · {
                tag.change_at_ms != null && valid(tag.change_at_ms) ? <bdi dir="ltr">{clock(tag.change_at_ms)}</bdi> : "ناموجود"}</p>}
              <p>کیفیت پایین یا پوشش ناقص می‌تواند دقت اندازه‌گیری را محدود کند. تعداد رخدادها معیار ارزیابی کارجو نیست.</p>
              {!refs.length ? <p>ارجاعی به شواهد موجود نیست.</p> : <ul className="grid gap-2">
                {refs.map((ref, i) => {
                  const row = records.get(ref);
                  return <li key={i} className="border-t border-rule pt-2">
                    شاهد {Number.isSafeInteger(ref) && number.format(ref)} · {row ? <RecordDetails item={row} /> : "در دسترس نیست"}
                  </li>;
                })}
              </ul>}
              {report.playback_verified === true && <Navigation playback={playback} tag={tag} />}
            </section>}
          </li>;
        })}
      </ul>
    </>}
  </section>;
}
