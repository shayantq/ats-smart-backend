import { useId } from "react";
import type { AnalyticsTag, InterviewAnalyticsReport, VideoModule } from "../../types/interview";

const unavailable = "در دسترس نیست";
const format = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 6 });
const valid = (value: unknown, max = Infinity): value is number =>
  typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= max;

function Metric({ title, value, unit, description }: {
  title: string; value?: number | null; unit: string; description: string;
}) {
  const id = useId();
  return <article aria-labelledby={id} aria-describedby={id + "-note"}
    className="min-w-0 rounded-xl border border-rule bg-[var(--surface)] p-4">
    <h5 id={id} className="text-sm font-medium">{title}</h5>
    <p className="my-1 flex flex-wrap items-baseline gap-x-1.5">
      {valid(value) ? <><bdi className="text-2xl font-semibold tabular-nums">{format.format(value)}</bdi>
        <span className="text-caption text-muted">{unit}</span></> : <span className="text-sm text-muted">{unavailable}</span>}
    </p>
    <p id={id + "-note"} className="text-caption text-muted">{description}</p>
  </article>;
}

function Quality({ label, score }: { label: string; score?: number | null }) {
  return <div className="grid gap-1">
    <div className="flex flex-wrap justify-between gap-x-2 text-sm"><span>{label}</span>
      <strong className="tabular-nums">{valid(score, 100) ? format.format(score) + " از ۱۰۰" : unavailable}</strong>
    </div>
    {valid(score, 100) && <div role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={100}
      aria-valuenow={score} aria-valuetext={format.format(score) + " از ۱۰۰"} className="h-2 overflow-hidden rounded-full bg-rule">
      <div className="h-full rounded-full bg-teal-700 dark:bg-teal-300" style={{ width: score + "%" }} />
    </div>}
  </div>;
}

const moduleNames: Record<VideoModule, string> = {
  facial_movement: "کیفیت دادهٔ حرکت چهره", upper_body: "کیفیت دادهٔ بالاتنه",
  head_pose: "کیفیت دادهٔ وضعیت سر", gaze_proxy: "کیفیت دادهٔ جهت تقریبی نگاه",
};

const limitations = new Map(Object.entries({
  audio_unavailable: "دادهٔ صوتی زمان‌دار موجود نیست.",
  video_unavailable: "دادهٔ تصویری زمان‌دار موجود نیست.",
  video_incomplete: "پردازش تصویر کامل نشده است.",
  video_unverified_sample_count: "تعداد نمونه‌های تصویر تأیید نشده است.",
  missing_media_clock: "مبنای زمانی مشترک در دسترس نیست.",
  inconsistent_analytics_clock: "زمان تحلیل با زمان ضبط سازگار نیست.",
  invalid_media_span: "بازهٔ زمانی رسانه معتبر نیست.",
  invalid_audio_interval: "بخشی از بازه‌های صوتی معتبر نیست.",
  invalid_audio_measurement: "برخی اندازه‌گیری‌های صوتی معتبر نیستند.",
  invalid_acoustic_feature: "بخشی از ویژگی‌های صوتی معتبر نیست.",
  invalid_video_timestamp: "زمان برخی نمونه‌های تصویر معتبر نیست.",
  duplicate_measurements: "اندازه‌گیری تکراری وجود دارد.",
  outside_timeline: "برخی داده‌ها بیرون از بازهٔ ضبط قرار دارند.",
  pause_without_continuous_audio: "برخی مکث‌ها پوشش صوتی پیوسته ندارند.",
  ambiguous_audio: "بازه‌های صوتی هم‌پوشانی دارند.",
  ambiguous_video: "بازه‌های تصویری هم‌پوشانی دارند.",
  audio_duration_mismatch: "مدت صوت با ضبط هم‌خوان نیست.",
  video_duration_mismatch: "مدت تصویر با ضبط هم‌خوان نیست.",
}));

const grid = "grid min-w-0 grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4";
export default function InterviewReportMetrics({ report, tags }: { report: InterviewAnalyticsReport; tags: AnalyticsTag[] }) {
  const { summary, module_quality: modules, quality_confidence: scores } = report;
  const duration = summary?.duration_ms;
  const seconds = (value: unknown) => valid(value, valid(duration) ? duration : Infinity) ? value / 1000 : null;
  const audio = seconds(summary?.usable_ms?.audio);
  const video = seconds(summary?.usable_ms?.video);
  const tracks = Array.isArray(modules?.audio_tracks) ? modules.audio_tracks.filter(t => valid(t?.track_index)) : [];
  const text = typeof summary?.text === "string" ? summary.text.trim() : "";
  const synchronized = report.synchronization === "synchronized";
  const evidence = Array.isArray(report.evidence) ? report.evidence : [];
  const visualGap = evidence.some(e => e?.kind === "video" && e.quality === "insufficient_visual_data") ||
    tags.some(tag => tag.code === "INSUFFICIENT_VISUAL_DATA");
  const notes = new Set<string>();
  if (Array.isArray(report.limitations)) {
    for (const code of report.limitations) {
      if (typeof code !== "string") continue;
      notes.add(limitations.get(code) ?? (/clock|offset/.test(code) ?
        "زمان‌بندی بخشی از رسانه قابل تأیید نیست." : "سرور محدودیت دیگری برای این تحلیل ثبت کرده است."));
    }
  }
  if (visualGap) notes.add("در بخشی از ضبط، دادهٔ تصویری ناکافی است.");
  if (!synchronized) notes.add("همگام‌سازی صدا و تصویر تأیید نشده است. رخدادهای مشترک قابل گزارش نیستند.");
  if (!valid(scores?.audio, 100) || audio === null) notes.add("اطلاعات کیفیت یا پوشش صوت کامل نیست.");
  if (!valid(scores?.video, 100) || video === null) notes.add("اطلاعات کیفیت یا پوشش تصویر کامل نیست.");
  if (valid(duration) && [audio, video].some(v => v !== null && v < duration / 1000)) {
    notes.add("پوشش ضبط ناقص است. نبود مشاهده به معنی نبود رخداد نیست.");
  }
  const count = (code: string) => tags.filter(t => t.code === code).length;
  const completeTags = Array.isArray(report.tags) && report.tags.length === tags.length;
  const audioEvents = completeTags && audio !== null && audio > 0;
  const hasData = !!(text || tracks.length || tags.length || valid(duration) || video !== null || audio !== null ||
    [scores?.audio, scores?.video, scores?.overall, scores?.source_video].some(v => valid(v, 100)));
  return <>
    <section aria-label="خلاصهٔ تحلیل" className="space-y-2">
      <h4 className="font-semibold">خلاصهٔ تحلیل</h4>
      {!hasData && <p role="status">گزارش تکمیل شده، اما داده‌ای برای نمایش ندارد.</p>}
      {hasData && notes.size > 0 && <p role="status" className="text-sm text-amber-800 dark:text-amber-300">گزارش با محدودیت داده همراه است. جزئیات را در بخش محدودیت‌های تحلیل ببینید.</p>}
      {text ? <p className="reading-copy" dir="auto" lang={summary?.language === "en" ? "en" : "fa"}>{text}</p> :
        <p className="text-sm text-muted">خلاصه‌ای ثبت نشده است.</p>}
      <p className="text-sm font-medium">همگام‌سازی صدا و تصویر · {synchronized ? "تأیید شده" : "تأیید نشده"}</p>
      {synchronized && tags.some(t => t.modality === "multimodal") &&
        <p className="text-sm">رخدادهای مشترک ثبت‌شده · {format.format(tags.filter(t => t.modality === "multimodal").length)} مورد</p>}
    </section>
    <section aria-label="شاخص‌های توصیفی" className="space-y-3">
      <h4 className="font-semibold">شاخص‌های توصیفی</h4>
      <div className="grid min-w-0 grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
        <Metric title="مدت ضبط" value={seconds(duration)} unit="ثانیه" description="طول بازهٔ گزارش، مستقل از مدت پاسخ‌ها." />
        <Metric title="صوت معتبر" value={audio} unit="ثانیه" description="بازه‌های صوتی پذیرفته‌شده در کنترل کیفیت." />
        <Metric title="تصویر قابل استفاده" value={video} unit="ثانیه" description="بازه‌های دارای دادهٔ تصویری قابل اندازه‌گیری." />
        <Metric title="مکث‌های گفتار" value={audioEvents ? count("EXTENDED_SPEECH_PAUSE") : null}
          unit="مورد" description="مکث‌های ثبت‌شده در صوت معتبر بر اساس قواعد گزارش." />
        <Metric title="تغییر سطح صدا" value={audioEvents ? count("AUDIO_LEVEL_VARIATION") : null}
          unit="مورد" description="تعداد تغییرات ثبت‌شده بین دو پنجرهٔ صوتی معتبر و متوالی." />
        <Metric title="وقفه در تشخیص چهره" value={completeTags && (count("FACE_VISIBILITY_INTERRUPTION") > 0 || (video !== null && video > 0))
          ? count("FACE_VISIBILITY_INTERRUPTION") : null} unit="مورد" description="بازه‌های ثبت‌شده بدون تشخیص چهره در تصویر." />
      </div>
      {tracks.length === 0 && <p className="text-sm text-muted">نرخ گفتار در دسترس نیست.</p>}
      {tracks.map((track, i) => <div key={track.track_index + "-" + i} className="space-y-2">
        <h5 className="text-sm font-semibold">مسیر صوتی {format.format(i + 1)}</h5>
        <div className={grid}>
          <Metric title="نرخ گفتار کل مسیر" value={track.recording_wpm} unit="واژه در دقیقه" description="نرخ گزارش‌شده برای کل مسیر صوتی." />
          <Metric title="نرخ گفتار در صوت معتبر" value={track.wpm_good_quality_windows} unit="واژه در دقیقه" description="فقط بر اساس پنجره‌های دارای کیفیت کافی." />
          <Metric title="پوشش تحلیل صوت" value={valid(track.coverage_fraction, 1) ? track.coverage_fraction * 100 : null}
            unit="درصد" description="سهم مدت تحلیل‌شده از این مسیر صوتی." />
          <Metric title="مدت مسیر صوتی" value={track.duration_sec} unit="ثانیه" description="طول این مسیر صوتی در گزارش." />
        </div>
      </div>)}
    </section>
    <section aria-label="کیفیت داده" className="space-y-4 rounded-xl border border-rule bg-wash p-4">
      <h4 className="font-semibold">اطمینان به کیفیت داده</h4>
      <p className="text-sm text-muted">این مقادیر کیفیت و دسترس‌پذیری داده‌ها را نشان می‌دهند و امتیاز کارجو نیستند.</p>
      <div className={grid}>
        <Quality label="کیفیت کلی داده" score={scores?.overall} />
        <Quality label="کیفیت صوت" score={scores?.audio} />
        <Quality label="کیفیت تصویر" score={scores?.video} />
        <Quality label="کیفیت ویدیوی منبع" score={scores?.source_video} />
      </div>
      <details>
        <summary className="cursor-pointer rounded py-2 text-sm font-medium">کیفیت داده‌های تصویری به تفکیک ماژول</summary>
        <div className={grid}>{(Object.keys(moduleNames) as VideoModule[]).map(key =>
          <Quality key={key} label={moduleNames[key]} score={modules?.video_modules?.[key]} />)}</div>
      </details>
    </section>
    <section aria-label="محدودیت‌های تحلیل" className="space-y-2 text-sm">
      <h4 className="font-semibold">محدودیت‌های تحلیل</h4>
      {notes.size > 0 && <ul className="list-disc space-y-1 ps-5">{Array.from(notes, note => <li key={note}>{note}</li>)}</ul>}
      <p>سرعت پاسخ، ثبات لحن، میزان استرس و دامنهٔ حرکت چهره و بدن در این گزارش در دسترس نیستند.</p>
    </section>
  </>;
}
