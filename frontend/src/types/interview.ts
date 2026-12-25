/** ستون‌های وضعیت فرم ارزیابی — دقیقاً منطبق بر بک‌اند (app/models/process.py) */
export type InterviewStatus = "Pending" | "Completed";

/**
 * معیارهای مجاز نمره‌دهی — دقیقاً همان مجموعه‌ی ثابتی که بک‌اند می‌پذیرد
 * (app/schemas/interviews.py: ALLOWED_EVALUATION_CRITERIA)
 */
export const EVALUATION_CRITERIA: { key: string; label: string }[] = [
  { key: "technical_skill", label: "مهارت فنی" },
  { key: "problem_solving", label: "حل مسئله" },
  { key: "communication", label: "مهارت ارتباطی" },
  { key: "culture_fit", label: "تناسب فرهنگی" },
];

/** ساختار یک مصاحبه — خروجی GET/POST/PUT مسیرهای /api/v1/interviews */
export interface Interview {
  interview_id: string;
  application_id: string;
  interviewer_id: string;
  interviewer_name: string;
  candidate_name: string;
  job_title: string;
  scheduled_at: string | null;
  meeting_link: string | null;
  room_link?: string | null;
  room_id?: string | null;
  media_status?: string;
  status: InterviewStatus;
  evaluation_scores: Record<string, number> | null;
  overall_score: number | null;
  feedback_text: string | null;
  evaluated_at: string | null;
}

/** خروجی GET /api/v1/interviews/ — صفحه‌بندی مبتنی بر نشانگر (Cursor Pagination) */
export interface InterviewListResponse {
  items: Interview[];
  next_cursor: string | null;
  previous_cursor: string | null;
  has_next: boolean;
  has_previous: boolean;
}

/** بدنه‌ی درخواست PUT /interviews/{id}/evaluation */
export interface InterviewEvaluationPayload {
  evaluation_scores: Record<string, number>;
  feedback_text: string;
}

export interface AudioAcoustics {
  f0_mean_hz: number | null;
  f0_std_hz: number | null;
  voiced_frame_fraction: number;
  jitter_local_ratio: number | null;
  shimmer_local_ratio: number | null;
  mfcc_mean: number[];
  mfcc_variance: number[];
}

export interface AudioWindow {
  start_sec: number;
  end_sec: number;
  quality: "ok" | "low_audio_quality";
  quality_reasons: string[];
  snr_db: number | null;
  snr_method: "speech_nonspeech_power_estimate" | "nonzero_nonspeech_power_estimate";
  noise_reference_frames: number;
  rms_dbfs: number | null;
  acoustics: AudioAcoustics | null;
}

export interface AudioTrack {
  track_index: number;
  duration_sec: number;
  speech: {
    word_count: number;
    recording_wpm: number | null;
    wpm_good_quality_windows: number | null;
    coverage_fraction: number;
    analyzed_duration_sec: number;
    long_pauses: { start_sec: number; end_sec: number; pause_sec: number }[];
  };
  windows: AudioWindow[];
}

export type AudioAnalysis = {
  status: "no_recording" | "finalizing" | "consent_required" | "not_processed";
} | {
  status: "ready";
  tracks: AudioTrack[];
  turn_taking: {
    status: "available" | "missing_interviewer_track" | "no_interviewer_speech" | "missing_synchronized_turns" | "no_speaker_transition";
    intervals: { start_sec: number; gap_ms: number; overlap: boolean }[];
  };
  turn_taking_latency: { mean_ms: number; variance_ms2: number; n_turns: number } | null;
};

export interface InterviewAnalyticsReport {
  interview_id: string;
  status: "pending" | "processing" | "completed" | "failed" | "unavailable";
  analysis_version?: string;
  summary?: { text?: string; synchronization?: string; limitations?: string[]; confidence?: number | null };
  tags?: { code: string; label: string; modality: string; start_ms: number; end_ms: number }[];
  quality_confidence?: { overall?: number | null };
  timeline?: { start_ms?: number; end_ms?: number; audio?: number | null; video?: number | null }[];
  playback_verified?: boolean;
  playback_url?: string | null;
}
