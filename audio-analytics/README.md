# Descriptive audio analytics

> شواهد تاریخی و نتیجهٔ آزمایش واقعی v7 در [ACCEPTANCE.fa.md](ACCEPTANCE.fa.md) آمده‌اند.
> بنچمارک جدید همراه S3 برابر ۳۲۸٫۱۹ ثانیه شد و معیار ۱۸۰ ثانیه را پاس نکرد.
> اعداد ۱۶۰٫۷ ثانیه در متن زیر مربوط به اجرای تاریخی v4 بدون انتقال S3 هستند.

## 1. Architectural design and contracts

This optional service computes speech timing and acoustic measurements. It produces no emotion,
stress, confidence, capability, suitability, or hiring scores. The API does not import the speech
recognizer or acoustic dependencies.

The flow is Redis Stream `interview-recordings` → consumer group `audio-descriptive` →
live database authorization → private S3 manifest and audio → FFmpeg → VAD →
Faster-Whisper → quality-gated acoustic windows → private S3 JSON →
`AUDIO_ANALYTICS_READY` in `audio-analytics-results`.

The existing application remains the authority for tenant membership, recording references, account
status and consent. The consumer checks the interview, application, candidate and user by their
existing primary keys, with an explicit tenant predicate. No migration or additional API database
pool is introduced. The worker has a separate connection pool limited to one connection.
No measured EXPLAIN plan is available from this implementation.

Manifest v1 is the existing candidate-only contract. Its absent timeline offsets remain null.
Manifest v2 additionally accepts explicit track roles, selected channels, shared-timeline offsets,
speaker turns and a timing source. All these fields must match verified metadata in the database
recording state. A message cannot introduce its own file, speaker attribution, consent or timing.
Mixed unidentified recordings are rejected; there is no blind assignment of mixed audio to a candidate.

For synchronized tracks, the engine derives speaker turns from VAD on both tracks and adds each
track's offset. Only candidate tracks reach transcription and acoustic feature extraction.
Reviewed turn metadata takes precedence over computed VAD turns. The current recording producer
does not save interviewer audio or synchronized turn metadata. Its recordings therefore return
`missing_interviewer_track`, `missing_synchronized_turns`, `missing_timeline_offset` and
`interviewer_track_not_persisted` where applicable. This service does not silently expand recording consent
or start capturing additional media.

Results use a strict Pydantic schema in `app/audio_analytics/results.py`. Unknown fields and non-finite
numbers are rejected. Each track includes relative word timestamps without word text, WPM, coverage,
long pauses and five-second acoustic windows. Shared-timeline starts are null without verified offsets.
No transcript, contact details, filenames or exception messages are logged.

The storage namespace retains the existing tenant/interview/room prefix. A job identity hashes
manifest content, downloaded audio content, model-directory content, algorithm version, processing
options and library versions. Each attempt writes a separate immutable result location.

## 2. Implementation and measured quantities

Install the optional worker dependencies separately from the API.

```powershell
.\.venv\Scripts\python.exe -m venv .venv-audio
.\.venv-audio\Scripts\python.exe -m pip install -r requirements-audio-dev.txt
.\.venv-audio\Scripts\python.exe -m pytest tests/unit/test_audio_analytics.py -q
```

FFmpeg must be installed. The approved local ASR model is the multilingual
`Systran/faster-whisper-base`, stored in ignored `models/audio/base/`. It requires
`model.bin`, `config.json`, `tokenizer.json` and `vocabulary.txt`. Runtime inference uses
CPU int8, one thread by default, local files only, beam size one and zero temperature.
There is no automatic model download during processing.

The default ASR path is Faster-Whisper's BatchedInferencePipeline, with batch size four,
15-second maximum VAD chunks, multilingual decoding, word timestamps and timestamp tokens enabled.
Spectrogram extraction is per chunk, avoiding the whole-recording spectrogram peak. The metadata
language is the primary detected language; it does not enumerate every language spoken.
The optional `context_chunks` mode uses 28-second ownership regions with one-second context,
assigns word midpoints to regions and reports multiple region languages as `mixed`.
Version v7 retries with this mode when invalid word timestamps equal or outnumber valid timestamps
in the batched model. The context result is selected if it contains valid words and reduces the
invalid count. The effective mode and initial invalid count accompany the result.
Word boundary errors can still occur and require labeled speech evaluation. Persian support comes
from the multilingual model; a Persian accuracy benchmark is still required.

FFmpeg preserves timing while selecting a channel and resampling to mono, 16 kHz, signed 16-bit PCM.
Network protocols and playlist demuxers are disallowed. Neither trimming nor silence removal changes
the measurement timeline. Optional `afftdn` denoising affects only the ASR input. All acoustic and quality
measurements use the original resampled waveform.

Measured quantities and definitions follow.

| Quantity | Definition and units |
|---|---|
| Recording WPM | 60 × accepted lexical ASR words / recording seconds; null if quality coverage is incomplete |
| Covered WPM | 60 × accepted lexical ASR words / good-quality window seconds; always accompanied by coverage |
| Long pause | Gap of at least two seconds between consecutive words; gaps crossing rejected windows are excluded |
| Turn gap | 1000 × (candidate turn start − preceding interviewer turn end), in ms |
| Overlap | Negative turn gap, preserved without clamping |
| Turn variance | Population variance of measured gaps, in ms² |
| F0 | Praat periodicity estimate, mean and population standard deviation in Hz |
| Jitter | Praat local period-to-period perturbation ratio, dimensionless |
| Shimmer | Praat local amplitude perturbation ratio, dimensionless |
| RMS | 10 log10(mean(sample²)), relative to digital full scale, in dBFS |
| MFCC | Mean and population variance of 13 mel-frequency cepstral coefficients; no physical unit |
| Estimated SNR | 10 log10((median speech-frame power − median nonspeech-frame power) / median nonspeech-frame power) |

Turn gaps describe speaker transitions. They do not identify questions, measure semantic response
time, or evaluate conversational ability. Same-speaker consecutive spans are merged before transitions.
Pitch search is explicitly limited to 60–500 Hz. Jitter and shimmer from connected speech are
descriptive estimates, not clinical measurements. Undefined periodicity measurements remain null.

Quality uses 20 ms frames and the original waveform. Each window needs at least five speech frames
and ten nonspeech frames for the blind SNR estimate. Default rejection conditions are estimated
SNR below 10 dB, clipping above 1%, RMS below −55 dBFS, or an unavailable noise reference.
These configurable operating rules are not validated universal microphone thresholds.
In particular, clean continuous speech without a noise reference can be marked unassessable.
`low_audio_quality` means the window is unsafe for derived summaries; it does not prove a defective device.
Rejected windows contain null acoustics. Partial WPM retains its analyzed-duration denominator.

The feature interface is `FeatureExtractor.measure(samples)`. The shipped implementation uses
Praat/Parselmouth for periodicity and Librosa for MFCCs. Replacements must preserve descriptive units.

The service is default-off. `AudioSettings` loads existing database, Redis and recording S3 settings
plus the worker-only options in `worker.env.example`. Missing settings fail closed when enabled.
The standalone process is started with the following command after its environment is configured.

```powershell
.\.venv-audio\Scripts\python.exe -m app.audio_analytics.worker
```

The optional Dockerfile builds a separate image. The Compose profile is `audio`; it requires
`worker.env`, the existing application, database and Redis Docker networks (`ATS_DOCKER_NETWORK`,
`ATS_DOCKER_DATA_NETWORK` and `ATS_DOCKER_CACHE_NETWORK`), the storage CA file in
`ATS_AUDIO_CA_FILE`, and the local model.
It exposes no ports, uses a non-root user, read-only filesystem, 512 MiB temporary memory filesystem,
one CPU, 1536 MiB RAM, no additional swap, and a PID limit. These limits need an actual container
benchmark before production activation. This implementation has not started Docker or deployed the service.

## 3. Edge cases and failure handling

- The input event must match a completed, currently authorized interview and its exact database recording reference.
- Storage reads stay in the configured private encrypted bucket and exact tenant/interview/room prefix.
  Downloads are size-bounded, ETag-pinned and time-bounded. Raw sample and model artifacts stay out of Git.
- One global lease permits one active audio job. Heartbeats renew it every five seconds.
  A stale owner cannot publish or acknowledge a message using another owner's lease.
- The worker monitors live consent while waiting for inference. Revocation kills the child process
  and its decoding processes. It rechecks consent before upload and under short row locks before publication.
  Object transfers do not hold row locks.
- A permanent authorization/contract rejection is dead-lettered. Other failures remain pending
  for bounded redelivery, with a default ceiling of three attempts and a 600-second job deadline.
- Redis Lua atomically publishes the completion event, records the deduplication reference and acknowledges
  the source entry. This gives idempotent publication, not exactly-once computation or a distributed
  PostgreSQL/S3/Redis transaction. An ambiguous Redis response may require another delivery.
- Rejection at final authorization removes that attempt's result. An unknown publication outcome keeps
  the encrypted object to avoid deleting an already-announced result. Storage lifecycle/retention must
  account for unreferenced attempts and retain deduplication metadata with announced results.
- Every downstream consumer must recheck current consent and tenant access before using a result.
  A completion event is not permanent authorization after consent withdrawal.
- Temporary files are cleaned after success and failure. Cancellation waits for bounded file I/O before cleanup.
  Native-library stderr is suppressed because it can contain file paths or text fragments.
- Pure silence, unvoiced windows, insufficient noise evidence, overlaps, channel selection, absent offsets,
  reconnect track fragments and invalid ASR word timestamps have explicit handling. Multiple fragments
  remain separate without verified alignment. Invalid word timestamps are counted rather than clipped.
- Source role provenance is distinct from acoustic speaker verification. Separate authenticated tracks
  do not prove absence of microphone crosstalk or establish >95% empirical attribution accuracy.

The first consumer-group creation starts at stream ID zero. Enabling the worker can therefore process
existing, still-authorized recording events. Operators should decide whether that backfill is intended.
Redis persistence and stream retention are inherited from deployment operations.

## 4. Verification and acceptance

Tests cover timing units, overlap and variance, quality coverage, real FFmpeg channel isolation,
real Praat/Librosa extraction, tenant and consent binding, stale leases, atomic publication,
dead-lettering, duplicate delivery, revocation and cleanup.

Run the numerical benchmark against an available local file using the following command.

```powershell
.\.venv-audio\Scripts\python.exe -m dev.audio_analytics_benchmark --source audio-analytics/scratch/synthetic-1800.wav --model models/audio/base --threads 1 --fixture-kind synthetic_tts --output audio-analytics/reports/benchmark-1800s-final.json --timeout 600
```

The runner records per-stage times, peak child RSS, minimum host available RAM, model hash,
quality-window counts and accepted words. It enforces a three-GiB available-host-memory floor.
Scratch audio and numeric reports are ignored by Git. The local synthetic fixture uses repeated
offline English speech with known low background noise. It is not representative of a natural
Persian/English interview and is not ground truth for real speaker attribution.

Acceptance still requires a representative 30-minute bilingual recording, duration-weighted
speaker-attribution labels, a container run under its actual resource limits, and before/during
core-API latency measurements under the shared-server workload. No hardware extrapolation or
unit-test count establishes those acceptance criteria.

### Measurements from the local synthetic fixture

The final `audio-descriptive-v4` run used one CPU thread on a Windows machine with 12 logical CPUs.
It processed exactly 1800 seconds in 160.697 seconds, a real-time factor of 0.08928.
Peak child RSS was 866,697,216 bytes, about 827 MiB. All 360 windows passed the configured quality gate,
all 2880 expected synthetic words had retained timestamps, and invalid word timestamps numbered zero.
This is a lexical-count match for repeated TTS, not a measured real-world word error rate.

| Stage | Seconds |
|---|---:|
| Model load | 0.390 |
| Decode/resample | 0.382 |
| VAD | 2.688 |
| Transcription/alignment | 148.275 |
| Acoustic features | 8.295 |
| Engine total | 160.032 |
| Subprocess and monitoring total | 160.697 |

This benchmark excludes Redis waiting, S3 transfer and final result publication. The production worker
separately records download time and logs total processing milliseconds. A network-inclusive 180-second
SLA is not established by this measurement.

The two-track synthetic check used interviewer offset 0 seconds and candidate offset 5 seconds.
It produced one VAD transition with a measured gap of 1176 ms and population variance zero.
Only the candidate track produced acoustic features; the interviewer contributed timing only.
This validates offset application and role routing, not empirical voice attribution accuracy.

The isolated environment passed 55 audio unit tests. The main backend environment passed
735 unit tests with five explicit optional-dependency skips during the regression run.
Black and Flake8 passed on the new code. Docker was unavailable locally, so the real container,
PostgreSQL authorization query, S3 transfer and end-to-end Redis integration remain unverified
against deployed services. Unit tests use in-memory Redis/Lua and mocked database/storage adapters.

Numeric evidence is stored in ignored `audio-analytics/reports/benchmark-1800s-final-v4.json`
and `audio-analytics/reports/two-track-smoke.json`. Earlier numerical trials remain available there:
the whole-file path exceeded the intended memory budget, the context-chunk path missed the runtime
target, and the first batched variant lost aligned words. The chosen default retains timestamp tokens
and uses shorter VAD chunks to address those measured regressions.

The Windows synthetic fixture can be regenerated without a network or microphone.

```powershell
./.venv-audio/Scripts/python.exe -m dev.audio_analytics_fixture --seconds 1800
./.venv-audio/Scripts/python.exe -m dev.audio_analytics_benchmark --source audio-analytics/scratch/synthetic-1800.wav --model models/audio/base --threads 1 --fixture-kind synthetic_tts --expected-words 2880 --storage emulator --output audio-analytics/reports/storage-1800s-current.json --timeout 600 --enforce-180
```
