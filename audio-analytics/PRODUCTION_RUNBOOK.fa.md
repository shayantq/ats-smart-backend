# راهنمای راستی‌آزمایی پروداکشن

این سند برنامهٔ اجراست. در این تغییر هیچ اتصال به سرور، فعال‌سازی Worker، تغییر
bucket، کامیت، پوش یا استقراری انجام نشده است. `AUDIO_ANALYTICS_ENABLED=false`
و پروفایل اختیاری Compose حفظ می‌شوند.

## شواهد لازم پیش از اجرا

- نسخهٔ کد، نسخهٔ schema، SHA مدل، تصویر کانتینر و تنظیمات int8/یک‌رشته ثبت شوند.
- ورودی ۳۰دقیقه‌ایِ مجاز با نوع دادهٔ مشخص انتخاب شود. نمونهٔ مصنوعی به‌عنوان نتیجهٔ
  واقعی فارسی/انگلیسی معرفی نشود.
- روی سرور مشترک، حافظهٔ قابل استفاده، مصرف سرویس‌های ATS و LogiTrack، swap،
  فشار CPU و شمارنده‌های OOM پیش از آزمون خوانده شوند.
- فضای اجرای آزمون، نام کانتینر، زیرمسیر S3 و فایل‌های گزارش منحصر به همان آزمون باشند.
- بودجه‌های مجاز افزایش p95 و p99 و بار درخواست‌ها پیش از دیدن نتیجه تعیین شوند.
- اگر ظرفیت آزمون هم‌زمان فراهم نیست، نتیجه `UNVERIFIED` بماند؛ سرویس‌های دیگر
  برای عبور از آزمون متوقف نشوند و limit خودکار افزایش پیدا نکند.

مدل، صوت و گزارش‌ها خارج از Git هستند. اطلاعات محرمانه در فایل env داخل ایمیج،
خروجی ترمینال، گزارش یا اسکرین‌شات قرار نمی‌گیرند.

## رمزنگاری واقعی Object Storage

برای endpoint واقعی، گواهی TLS و CA باید اعتبارسنجی شوند. روشن‌بودن TLS تنها
امنیت انتقال را نشان می‌دهد. شبیه‌ساز Moto برای اثبات رمزنگاری دادهٔ روی دیسک
مناسب نیست.

رویهٔ بررسی bucket واقعی به شکل زیر است.

1. اپراتور ذخیره‌سازی، provider و حالت SSE را مشخص کند؛ SSE-S3/AES256،
   SSE-KMS یا سازوکار مدیریت کلید سازگار با S3.
2. تنظیم رمزنگاری پیش‌فرض bucket و سیاست دسترسی خصوصی از خود سرویس خوانده شود.
   فعال‌کردن رمزنگاری پیش‌فرض به‌تنهایی وضع همهٔ فایل‌های قبلی را اثبات نمی‌کند.
   [مرجع تنظیم رمزنگاری S3](https://docs.aws.amazon.com/AmazonS3/latest/userguide/bucket-encryption.html)
3. یک فایل مصنوعی کوچک با SHA معلوم فقط زیر مسیر تصادفی آزمون آپلود شود.
   HEAD باید الگوریتم مورد انتظار و، در صورت KMS، کلید مورد انتظار را تأیید کند.
   شناسهٔ کلید به‌صورت محرمانه مقایسه شود و فقط نتیجهٔ تطبیق در گزارش بیاید.
4. GET با هویت مجاز انجام شود و SHA محتوای بازگشتی با ورودی برابر باشد.
   این مرحله همراه HEAD، رفتار API و بازیابی داده را بررسی می‌کند.
5. برای SSE-KMS، شواهد عملیات واقعی KMS و مجوز decrypt مربوط به همان canary
   در audit ارائه‌دهنده بررسی شود. یک هویت آزمون که مجوز S3 مناسب دارد و
   `kms:Decrypt` ندارد، در bucket و کلید آزمایشی مستقل نباید محتوا را بگیرد.
   کلید مورد استفادهٔ برنامه غیرفعال یا تغییر داده نشود.
   [مجوزهای SSE-KMS](https://docs.aws.amazon.com/AmazonS3/latest/userguide/UsingKMSEncryption.html)،
   [شواهد CloudTrail برای KMS](https://docs.aws.amazon.com/kms/latest/developerguide/logging-using-cloudtrail.html)
6. برای Silo/MinIO با کلید داخلی، متولی ذخیره‌سازی باید اتصال backend به کلید
   معتبر، حفاظت و پشتیبان کلید، تنظیم SSE و شواهد رمزگذاری canary را تأیید کند.
   تنظیمات موجود پروژه نام `MINIO_KMS_SECRET_KEY` را به کار می‌برند؛ مقدار آن
   خوانده، چاپ یا داخل گزارش کپی نمی‌شود. شواهد AWS برای این provider فرض نشوند.
7. اگر تنها HEAD در دسترس است، سطح شاهد `server_asserted_sse_metadata` ثبت شود.
   ادعای بررسی رمزنگاری واقعی، بدون شاهد provider/KMS/backend، تأییدشده محسوب نشود.
8. فقط objectهای canary متعلق به همین اجرا پاک شوند. فایل‌های مصاحبه و تنظیمات
   bucket یا کلیدها دست‌نخورده بمانند.

موفقیت canary جای بازبینی سیاست کلید، نگه‌داری و backup را نمی‌گیرد.
در گزارش، `tls_verified`، `sse_algorithm_matches`، `key_matches`،
`roundtrip_digest_matches` و سطح شاهد رمزنگاری جدا ثبت می‌شوند.

## اجرای محدودشدهٔ کانتینر

`audio-analytics/compose.benchmark.yml` دارای یک CPU، ۱۵۳۶ MiB حافظه،
`memswap_limit` برابر حافظه، PID محدود و filesystem فقط‌خواندنی است.
این تنظیمات پیش از اجرا باید با `docker compose config --quiet` و بعد از
ساخت کانتینر با inspect/cgroup بررسی شوند.
[مرجع منابع Compose](https://docs.docker.com/reference/compose-file/services/)

نمونهٔ اجرای تست محلی با ورودی مصنوعی و S3 شبیه‌سازی‌شده به شکل زیر است.

```powershell
docker compose -f audio-analytics/compose.benchmark.yml --profile audio-benchmark run --name ats-audio-benchmark-check audio-benchmark python -m dev.audio_analytics_benchmark --source /fixtures/synthetic-1800.wav --model /models/base --threads 1 --fixture-kind synthetic_tts --expected-words 2880 --storage emulator --output /srv/ats/audio-analytics/reports/container-1800s.json --enforce-180
docker inspect --format "{{.State.ExitCode}} {{.State.OOMKilled}}" ats-audio-benchmark-check
```

استفاده از bucket واقعی با حالت `--storage s3 --settings-file` انجام می‌شود.
فایل تنظیمات و CA باید فقط‌خواندنی و خارج از ایمیج در محیط آزمون mount شوند.
گزینهٔ `--allow-remote-storage` تنها برای مقصد واقعیِ از قبل مجاز استفاده می‌شود.
آزمون هیچ bucket یا سیاست کلیدی را ایجاد یا تغییر نمی‌دهد.

شواهد منابع باید این موارد را داشته باشند.

- `cpu.max` و quota واقعی حداکثر یک CPU.
- `memory.max` و سقف واقعی حداکثر ۱۵۳۶ MiB.
- `memory.peak`، اختلاف OOM/oom_kill و وضعیت خروج کانتینر.
- اختلاف `cpu.stat.nr_throttled` و `throttled_usec`.
- حافظه و swap کل میزبان همراه وضعیت سرویس‌های اصلی.

نبودن cgroup با `UNVERIFIED` گزارش می‌شود. `memory.peak` قله از زمان ایجاد
cgroup است؛ اختلاف دو مقدار peak، قلهٔ مختص یک درخواست نیست.
قلهٔ RSS فرایندهای ویندوز هم حافظهٔ کامل کانتینر، tmpfs و page cache را پوشش نمی‌دهد.

## آزمون API زنده در بار پس‌زمینه

همان endpointهای GET اصلی، همان حساب مجاز، همان بار و همان تنظیمات باید در
baseline و during استفاده شوند. فقط بررسی health کافی نیست. بدنهٔ پاسخ‌ها
ذخیره نمی‌شود و ابزار redirect را دنبال نمی‌کند.

قبل از اجرای کار صوتی، baseline جمع شود. مقدار توکن در متغیر محیطی
`AUDIO_API_TEST_TOKEN` قرار می‌گیرد.

```powershell
./.venv-audio/Scripts/python.exe -m dev.audio_api_isolation collect --url http://127.0.0.1:8000/api/v1/jobs/ --auth-env AUDIO_API_TEST_TOKEN --samples 100 --output audio-analytics/reports/api-baseline.json
```

در زمان اجرای همان job، جمع‌آوری با همان آرگومان‌ها و خروجی
`audio-analytics/reports/api-during.json` تکرار شود. ابزار زمان هر درخواست را
با شروع و پایان job تطبیق می‌دهد.

```powershell
./.venv-audio/Scripts/python.exe -m dev.audio_api_isolation compare --baseline audio-analytics/reports/api-baseline.json --during audio-analytics/reports/api-during.json --job-report audio-analytics/reports/container-1800s.json --max-increase-ms 20 --max-ratio 1.10 --max-p99-increase-ms 40 --max-p99-ratio 1.15 --output audio-analytics/reports/api-comparison.json
```

بودجه‌های این فرمان نمونه‌اند و باید طبق SLO تیم، پیش از مشاهدهٔ نتیجه، تعیین شوند.
خروجی p95 و p99، تعداد نمونه، خطاهای HTTP، افزایش مطلق و نسبت را جدا نگه می‌دارد.
با نبودن بودجهٔ p99، قبولی کلی p95/p99 اعلام نمی‌شود.
برای برآورد پایدارتر p99، نمونه‌های بیشتر و تکرار آزمون لازم‌اند؛ ۱۰۰ نمونهٔ smoke
دقت آماری صدک‌های انتهایی را تضمین نمی‌کند.

چرخهٔ آزمون حداقل وضعیت بدون job، اجرای job و بازگشت پس از پایان job را پوشش دهد.
اگر تحت بار معمول LogiTrack هم آزمون لازم است، همان بار در baseline و during
حفظ و ثبت شود. تغییر هم‌زمان مدل، تعداد رشته‌ها، batch، limit یا دامنهٔ API
نتیجهٔ مقایسه را مبهم می‌کند.

## قرارداد مصرف و صف

در آزمون قرارداد، هویت tenant/interview، schema v6، مقدار صریح null برای دادهٔ
ناموجود و صحت فایل خصوصی بررسی شوند. مصرف‌کننده باید پیش از استفاده از فایل،
دسترسی و رضایت فعلی را دوباره بررسی کند.

فعال‌کردن Consumer واقعی در این راهنما انجام نمی‌شود. برای تست کامل Redis/DB،
از محیط کنترل‌شده با دیتابیس و Redis مجزا و مصاحبهٔ مصنوعی مجاز استفاده شود.
در آن محیط، یک رویداد آماده‌شدن ضبط، تحویل دوبارهٔ همان رویداد و لغو رضایت
آزموده شوند. group فعلی هنگام ساخت از ID صفر شروع می‌کند؛ اتصال آزمایشی به
صف واقعی می‌تواند داده‌های تاریخی را هم پردازش کند.

## پایان و معیار انتشار

پس از آزمون، فقط کانتینر آزمون با نام مشخص متوقف شود و canaryهای همان اجرا
پاک شوند. کانتینر تا بررسی OOM/exit code حذف نشود. گزارش‌ها خصوصی و خارج از
Git نگه‌داری شوند.

انتشار نیازمند شواهد جدا برای زمان ۳۰دقیقه‌ایِ شامل انتقال، رمزنگاری واقعی،
کیفیت/انتساب و زبان‌های واقعی، منابع کانتینر و p95/p99 برنامه است.
تا وقتی هر بخش شاهد کافی ندارد، همان بخش `UNVERIFIED` می‌ماند.
هیچ تغییر این تسک مجوز فعال‌سازی یا دیپلوی آینده را جایگزین نمی‌کند.
