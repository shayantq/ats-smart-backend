# بررسی پیش از انتشار ATS

## چرا نتیجهٔ Pyright به محیط وابسته است؟

برای نصب یک‌جای وابستگی‌های بررسی نوع در محیط مجازی توسعه، از ریشهٔ مخزن این دستورها را اجرا کنید. نسخه‌ها از فایل‌های وابستگی هر سرویس خوانده می‌شوند. ایمیج‌های تولید همچنان وابستگی‌های مستقل خودشان را دارند.

```powershell
python -m pip install -r requirements-typecheck.txt
python -m pip check
pyright --pythonpath (Get-Command python).Source app tests
```

بک‌اند، پردازشگر صوت و پردازشگر ویدیو وابستگی‌های جدا دارند. دستور `pyright app tests` هر سه را بررسی می‌کند. محیط بک‌اند به‌تنهایی ماژول‌های `cv2`، `mediapipe`، `faster_whisper`، `librosa` و `parselmouth` را ندارد. این موضوع در اجرای محلی ۱۱ خطای import ایجاد کرد.

برای بازتولید بررسی کامل از ریشهٔ پروژه، با نسخهٔ یکسان پایتون برای هر سه محیط، یک محیط موقت فقط برای تحلیل ایستا بسازید. نمونهٔ زیر مسیرهای ویندوز و PowerShell را به کار می‌برد. محیط بک‌اند باید وابستگی‌های توسعه و آموزش مورد استفاده در تست‌ها را داشته باشد. محیط صوت با `requirements-audio-dev.txt` و پوشهٔ ویدیو با `requirements-video.txt` آماده می‌شود. متغیر `ATS_VIDEO_PACKAGES` مسیر پوشهٔ حاوی `cv2` و `mediapipe` است.

```powershell
$root = Join-Path $env:TEMP ("ats-types-" + [guid]::NewGuid())
$paths = @(
    (Resolve-Path ".venv/Lib/site-packages").Path
    (Resolve-Path -LiteralPath $env:ATS_VIDEO_PACKAGES).Path
    (Resolve-Path ".venv-audio/Lib/site-packages").Path
)
if ($paths.Count -ne 3) { throw "Missing dependency directory" }
& .venv/Scripts/python.exe -m venv --without-pip $root
[IO.File]::WriteAllLines((Join-Path $root "Lib/site-packages/ats.pth"), $paths)
pyright --pythonpath (Join-Path $root "Scripts/python.exe") app tests
```

این محیط را برای اجرای سرویس‌ها به کار نبرید. مسیرهای آن فقط برای دیدن قراردادهای هر سه پردازشگر کنار هم هستند. در بررسی با Pyright نسخهٔ `1.1.407` روی کامیت `4cdc2e6` با همین وابستگی‌ها ۱۵۵۵ خطا و دو هشدار ثبت شد. در نسخهٔ اصلاح‌شده ۳۷۲ فایل بدون خطا یا هشدار بررسی شدند. تنظیمات تشخیص خطا تغییری نکرد.

## تفسیر نتایج محلی

- آزمون‌های صوت و ویدیو را در محیط‌های خودشان اجرا کنید. دو آزمون مدل واقعی ویدیو به `VIDEO_TEST_ASSETS` و فایل‌های `face_landmarker.task`، `pose_landmarker_lite.task`، `portrait-test.jpg` و `pose-test.jpg` نیاز دارند.
- اجرای محلی LiveKit با مرورگر و Egress واقعی و دادهٔ ساختگی انجام شد. ذخیره‌سازی از شبیه‌ساز S3 استفاده کرد. سیاست دسترسی، رمزنگاری و ماندگاری در سرویس واقعی را باید جداگانه تأیید کرد.
- آدرس `localhost:8080` از دیتابیس `ats_workspace_local` استفاده می‌کند. رأس مهاجرت آن `c85410e89b7a` است. پایگاه پیش‌فرض کانتینر PostgreSQL جداست. پیش از ارزیابی نسخه، پایگاه متصل به API را بررسی کنید.
- آزمون بازیابی زمان‌بند با Redis مستقل انجام شد. ثبت دو یادآور، راه‌اندازی مجدد Redis و انتقال هر دو به صف اعلان‌ها بررسی شد. هیچ پیام خارجی در این آزمون ارسال نشد.
- تنظیمات محیط واقعی، گواهی TLS، تحویل ایمیل و دسترسی به مخزن فایل واقعی از روی موفقیت محلی قابل استنتاج نیستند.
