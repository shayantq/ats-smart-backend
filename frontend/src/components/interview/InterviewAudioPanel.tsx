import { useId } from "react";
import { useQuery } from "@tanstack/react-query";
import { fetchInterviewAudioAnalysis } from "../../services/interviewsApi";
import type { AudioAnalysis, AudioTrack, AudioWindow } from "../../types/interview";

const number = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 2 });
const missing = "اندازه‌گیری نشده";
const statusMessage = {
  no_recording: "برای این مصاحبه ضبط آماده‌ای وجود ندارد.",
  finalizing: "ضبط جلسه در حال نهایی‌شدن است.",
  consent_required: "نمایش تحلیل به رضایت معتبر کارجو نیاز دارد.",
  not_processed: "ضبط آماده است و نتیجهٔ تحلیل هنوز ثبت نشده است.",
};
const qualityReasons: Record<string, string> = {
  rms_below_floor: "سکوت یا صدای بسیار ضعیف",
  clipping_above_limit: "اعوجاج ناشی از اشباع صدا",
  snr_below_threshold: "نسبت سیگنال به نویز پایین",
  insufficient_speech_or_noise_reference: "گفتار یا مرجع نویز ناکافی",
  insufficient_nonsilent_noise_reference: "مرجع نویزِ قابل اندازه‌گیری ناکافی",
  snr_unavailable: "نویز قابل اندازه‌گیری نیست",
  window_too_short: "بازهٔ بسیار کوتاه",
};
const timingMessages = {
  available: "فاصلهٔ نوبت‌های گفتار اندازه‌گیری شده است.",
  missing_interviewer_track: "فاصلهٔ نوبت‌های گفتار برای ضبط تک‌ترک کارجو ناموجود است.",
  no_interviewer_speech: "گفتاری از ترک مصاحبه‌کننده شناسایی نشد.",
  missing_synchronized_turns: "برای اندازه‌گیری فاصلهٔ نوبت‌ها به ترک‌های همگام نیاز است.",
  no_speaker_transition: "گذار قابل اندازه‌گیری میان دو گوینده ثبت نشد.",
};

function value(amount: number | null, unit = ""): string {
  return amount === null ? missing : `${number.format(amount)}${unit ? ` ${unit}` : ""}`;
}

function WindowDetails({ window }: { window: AudioWindow }) {
  const acoustics = window.acoustics;
  if (!acoustics || window.quality !== "ok") return null;
  return (
    <details className="mt-1">
      <summary className="cursor-pointer text-caption underline">جزئیات سیگنال</summary>
      <dl className="mt-2 grid gap-2 text-caption">
        <div><dt>پراکندگی فرکانس پایه</dt><dd>{value(acoustics.f0_std_hz, "هرتز")}</dd></div>
        <div><dt>سهم فریم‌های صدادار</dt><dd>{value(100 * acoustics.voiced_frame_fraction, "٪")}</dd></div>
        <div><dt>تغییر دورهٔ صدا · Jitter</dt><dd>{value(acoustics.jitter_local_ratio === null ? null : 100 * acoustics.jitter_local_ratio, "٪")}</dd></div>
        <div><dt>تغییر دامنهٔ صدا · Shimmer</dt><dd>{value(acoustics.shimmer_local_ratio === null ? null : 100 * acoustics.shimmer_local_ratio, "٪")}</dd></div>
        <div><dt>فریم‌های مرجع نویز</dt><dd>{number.format(window.noise_reference_frames)}</dd></div>
        <div><dt>میانگین ۱۳ ضریب MFCC</dt><dd className="max-w-xs break-words"><bdi>{acoustics.mfcc_mean.map(x => number.format(x)).join("، ")}</bdi></dd></div>
        <div><dt>واریانس ۱۳ ضریب MFCC</dt><dd className="max-w-xs break-words"><bdi>{acoustics.mfcc_variance.map(x => number.format(x)).join("، ")}</bdi></dd></div>
      </dl>
    </details>
  );
}

function AudioTrackView({ track }: { track: AudioTrack }) {
  const { speech, windows } = track;
  const accepted = windows.filter(window => window.quality === "ok").length;
  const summary = [
    ["مدت ضبط", value(track.duration_sec, "ثانیه")],
    ["مدت قابل تحلیل", value(speech.analyzed_duration_sec, "ثانیه")],
    ["پوشش تحلیل", value(100 * speech.coverage_fraction, "٪")],
    ["نرخ بیان در بازه‌های معتبر", value(speech.wpm_good_quality_windows, "واژه در دقیقه")],
    ["نرخ بیان کل ضبط", value(speech.recording_wpm, "واژه در دقیقه")],
    ["واژه‌های پذیرفته‌شده", value(speech.analyzed_duration_sec > 0 ? speech.word_count : null)],
  ];
  return (
    <div className="min-w-0 border-t border-rule py-3">
      <p className="text-sm font-semibold">{number.format(accepted)} از {number.format(windows.length)} بازه قابل تحلیل</p>
      <dl className="my-3 grid grid-cols-2 gap-3 sm:grid-cols-3">
        {summary.map(([label, amount]) => (
          <div key={label} className="min-w-0">
            <dt className="text-caption text-muted">{label}</dt>
            <dd className="text-sm font-semibold tabular-nums">{amount}</dd>
          </div>
        ))}
      </dl>
      {speech.long_pauses.length > 0 && (
        <details className="mb-3 text-caption">
          <summary className="cursor-pointer font-semibold">مکث‌های بلند در بازه‌های معتبر ({number.format(speech.long_pauses.length)})</summary>
          <ul className="mt-2 grid gap-1">
            {speech.long_pauses.map(pause => (
              <li key={pause.start_sec}>از {value(pause.start_sec)} تا {value(pause.end_sec)} ثانیه، مدت {value(pause.pause_sec, "ثانیه")}</li>
            ))}
          </ul>
        </details>
      )}
      <details className="border-t border-rule pt-3">
        <summary className="cursor-pointer text-sm font-semibold">بازه‌های صوت و کیفیت ضبط</summary>
        <div className="mt-2 max-w-full overflow-x-auto" role="region" aria-label="جدول بازه‌های صوت" tabIndex={0}>
          <table className="min-w-[30rem] w-full border-collapse text-start text-caption tabular-nums">
            <caption className="sr-only">کیفیت و اندازه‌گیری بازه‌های ضبط کارجو</caption>
            <thead className="border-b border-rule text-muted">
              <tr>
                <th scope="col" className="px-2 py-2 text-start">بازهٔ ضبط</th>
                <th scope="col" className="px-2 py-2 text-start">وضعیت</th>
                <th scope="col" className="px-2 py-2 text-start">SNR تخمینی</th>
                <th scope="col" className="px-2 py-2 text-start">شدت سیگنال</th>
                <th scope="col" className="px-2 py-2 text-start">فرکانس پایه</th>
              </tr>
            </thead>
            <tbody>
              {windows.map(window => (
                <tr key={window.start_sec} className="border-b border-rule align-top">
                  <th scope="row" className="whitespace-nowrap px-2 py-2 text-start font-medium">{value(window.start_sec)} تا {value(window.end_sec, "ثانیه")}</th>
                  <td className="px-2 py-2">
                    {window.quality === "ok" ? "قابل تحلیل" : "کیفیت پایین"}
                    {window.quality_reasons.length > 0 && <p className="mt-1 text-muted">{window.quality_reasons.map(reason => qualityReasons[reason] ?? "مرجع کیفیت ناکافی").join("، ")}</p>}
                  </td>
                  <td className="px-2 py-2"><bdi>{value(window.snr_db, "dB")}</bdi></td>
                  <td className="px-2 py-2"><bdi>{value(window.rms_dbfs, "dBFS")}</bdi></td>
                  <td className="px-2 py-2">
                    {value(window.quality === "ok" ? window.acoustics?.f0_mean_hz ?? null : null, "هرتز")}
                    <WindowDetails window={window} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}

function TurnTaking({ analysis }: { analysis: Extract<AudioAnalysis, { status: "ready" }> }) {
  const latency = analysis.turn_taking_latency;
  if (latency === null) return <p className="border-t border-rule pt-3 text-caption text-muted">{timingMessages[analysis.turn_taking.status]}</p>;
  return (
    <details className="border-t border-rule pt-3 text-caption">
      <summary className="cursor-pointer font-semibold">فاصلهٔ نوبت‌های گفتار</summary>
      <p className="mt-2">میانگین {value(latency.mean_ms, "میلی‌ثانیه")}، واریانس {value(latency.variance_ms2, "میلی‌ثانیهٔ مربع")}، {value(latency.n_turns, "گذار")}</p>
      <ul className="mt-2 grid gap-1">
        {analysis.turn_taking.intervals.map((gap, index) => (
          <li key={`${gap.start_sec}-${index}`}>زمان {value(gap.start_sec, "ثانیه")}، فاصله {value(gap.gap_ms, "میلی‌ثانیه")}{gap.overlap && " (هم‌پوشانی گفتار)"}</li>
        ))}
      </ul>
    </details>
  );
}

export default function InterviewAudioPanel({ interviewId, panelId }: { interviewId: string; panelId: string }) {
  const title = useId();
  const analysis = useQuery({
    queryKey: ["interview-audio-analysis", interviewId],
    queryFn: ({ signal }) => fetchInterviewAudioAnalysis(interviewId, signal),
    gcTime: 0,
    retry: false,
    refetchInterval: query => {
      if (query.state.error || query.state.dataUpdateCount >= 60) return false;
      const state = query.state.data?.status;
      return state === "finalizing" || state === "not_processed" ? 10000 : false;
    },
    refetchIntervalInBackground: false,
  });

  return (
    <section id={panelId} aria-labelledby={title} className="mt-4 min-w-0 border-t border-rule pt-3">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h4 id={title} className="text-sm font-bold">تحلیل صوت مصاحبه</h4>
        <button type="button" disabled={analysis.isFetching} onClick={() => void analysis.refetch()} className="rounded border border-rule px-2 py-1 text-caption hover:bg-wash disabled:opacity-50">به‌روزرسانی</button>
      </div>
      {analysis.isPending ? <p role="status" className="text-caption text-muted">در حال دریافت تحلیل صوت…</p> : analysis.isError ? (
        <p role="alert" className="text-caption text-red-700 dark:text-red-300">دریافت تحلیل صوت ممکن نشد. دسترسی و اتصال را بررسی کنید.</p>
      ) : analysis.data?.status === "ready" ? (
        <>
          {analysis.data.tracks.map(track => <AudioTrackView key={track.track_index} track={track} />)}
          <TurnTaking analysis={analysis.data} />
        </>
      ) : analysis.data ? <p role="status" className="text-caption text-muted">{statusMessage[analysis.data.status]}</p> : null}
    </section>
  );
}
