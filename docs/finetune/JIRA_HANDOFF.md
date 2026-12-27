# متن جیرا و راهنمای شواهد تسک‌های ۳ و ۴

وضعیت ثبت‌شده در ۲۰۲۶-۱۱-۱۰: کامیت `3548b2e` روی main منتشر شد و [گردش CI/CD](https://github.com/shayantq/ats-smart-backend/actions/runs/42812509524) موفق بود. کد بک‌اند روی سرور به‌روز شد؛ سرویس مدل هنوز فعال نیست. انتقال و فعال‌سازی خودکار طبق درخواست کاربر متوقف شدند. برای این راهنما آموزش، تست مدل یا انتقال تازه‌ای اجرا نشده است.

## تسک ۳ — متن قابل کپی در جیرا

**عنوان: آموزش تکمیلی مدل ATS با QLoRA و صادرات آداپتر**

مدل Qwen2.5-3B-Instruct با روش QLoRA روی دیتاست ساختگی ATS آموزش داده شد. بارگذاری پایه با NF4 چهار بیتی، double quantization و bf16 انجام شد؛ وزن‌های پایه منجمد ماندند و فقط پارامترهای LoRA با r=16، alpha=32 و dropout=0.05 روی هفت ماژول attention/MLP آموزش دیدند. prompt و padding از loss حذف شدند و جداسازی train/validation/test حفظ شد.

آموزش طبق تصمیم کاربر در گام ۹۰۰، حدود ۱٫۷۴۴ epoch، پایان یافت؛ برنامهٔ دو epoch کامل نشد. منحنی‌های train/validation ثبت شدند و هر چهار بررسی تعریف‌شدهٔ همگرایی/بیش‌برازش پاس شدند: کاهش loss آموزش حدود ۹۲٫۹۹٪، بدون افزایش متوالی validation و فاصلهٔ نهایی train/validation حدود ۰٫۰۰۰۱. این نتیجه مربوط به همان اجرای محدود است و اثبات نبود بیش‌برازش در همهٔ داده‌ها نیست.

فایل‌های `adapter_config.json` و `adapter_model.bin` با اندازه‌های ۱٬۲۲۳ و ۱۱۹٬۹۱۶٬۱۶۳ بایت تولید شدند؛ آداپتر حدود ۱۱۴٫۳۶ MiB و ۱٫۹۴٪ اندازهٔ وزن پایه است. هر ۵۰۴ tensor خروجی با checkpoint منتخب برابر بود. آداپتر در پردازهٔ مستقل بارگذاری و روی ۱۰۰ نمونهٔ ثابت test ارزیابی شد: JSON و نمرهٔ معتبر ۱۰۰٪، MAE برابر ۶٫۳۸ در برابر ۱۵٫۷۴ برای پیش‌بینی ثابت.

کد در کامیت `3548b2e` منتشر و CI/CD موفق شد. داده‌ها ساختگی‌اند؛ نتایج اثبات کیفیت واقعی استخدام نیستند. خروجی تولیدی مدل به‌عنوان تصمیم واقعی HR استفاده نمی‌شود.

**وضعیت پیشنهادی: Done، با ثبت تصمیم پایان آموزش در گام ۹۰۰.**

## تسک ۴ — متن قابل کپی در جیرا

**عنوان: کانتینرسازی سرویس استنتاج مدل ATS و اتصال async بک‌اند**

آداپتر گام ۹۰۰ با همان مدل پایه به روش FP32 ادغام و برابری عددی روی سه ورودی ثابت تأیید شد؛ توافق top-1 برابر ۱۰۰٪ بود. مدل به GGUF و Q4_K_M با اندازهٔ ۱٬۹۲۹٬۹۰۲٬۵۹۲ بایت تبدیل شد. سرویس مستقل Docker با موتور llama.cpp موجود در ایمیج ثابت Ollama، API داخلی، احراز هویت ES256، اعتبارسنجی JSON کامل، deadline، لغو درخواست و کنترل ظرفیت پیاده‌سازی شد. کلاینت async و مسیر اختیاری `RESUME_PIPELINE=model` به بک‌اند افزوده شدند.

پروفایل منتخب محلی روی RTX 4050 از پیش‌نویس آماری ساخته‌شده فقط از train استفاده می‌کند؛ مدل اصلی همهٔ پیشنهادها را تأیید می‌کند. روی ۱۲ ورودی validation ساختگی، همهٔ ۳۶ پاسخ ترتیبی/هم‌زمان معتبر بودند:

- ترتیبی: p50=1.618s و حداکثر 2.051s؛ همه زیر ۳ ثانیه.
- هم‌زمانی دو: p50=2.857s و حداکثر 3.540s.
- هم‌زمانی چهار: p50=5.097s و حداکثر 5.752s.
- فشار ۱۶تایی: چهار پاسخ معتبر و ۱۲ پاسخ کنترل‌شدهٔ 429.
- هنگام تولید، ۶۹ درخواست health بدون خطا؛ p95 برابر 0.00680s.
- آزمون محدود VRAM با baseline=3113، بیشینهٔ سری نمونه‌برداری=3150 و post-drain=3163 MiB در تلورانس 128 MiB پاس شد. این آزمون تضمین اجرای نامحدود نیست.

هدف اولیهٔ زیر ۳ ثانیه در هم‌زمانی پاس نشد؛ کاربر زمان‌های فعلی GPU را پذیرفت و بهینه‌سازی بیشتر متوقف شد. مقایسهٔ صدتایی جدید این تسک به درخواست کاربر کنار گذاشته شد. ارزیابی صدتایی تکمیل‌شدهٔ تسک ۳، ارزیابی جداگانه‌ای است.

۴۷۵ تست واحد محلی، Black، Flake8 و بررسی پیکربندی‌ها پاس شدند. کامیت `3548b2e` و CI/CD موفق‌اند و کد بک‌اند روی سرور منتشر شد. سرور تولید دو CPU/چهار GB و بدون GPU است؛ مدل روی آن اجرا و زمان‌سنجی نشده است. انتقال وزن ناقص ماند و ادامهٔ انتقال و فعال‌سازی خودکار به درخواست کاربر متوقف شدند؛ Worker همچنان مسیر قبلی را دارد.

**وضعیت پیشنهادی: In Progress / متوقف به درخواست کاربر.** فعال‌سازی و آزمون واقعی CPU سرور باقی است؛ تسک ۴ Done محسوب نشود. CI موفق، شاهد انتشار کد است و اجرای مدل روی سرور را ثابت نمی‌کند.

## اسکرین‌شات‌ها

از ریشهٔ پروژه در PowerShell اجرا کنید. برای فایل‌ها در VS Code از Ctrl+P و برای عکس از Win+Shift+S استفاده کنید. فایل `.env`، کلیدها و متن رزومه در عکس نباشند. نیازی به روشن‌کردن مدل، اجرای آموزش یا اتصال به سرور نیست.

### تسک ۳ — سه عکس اصلی

**۱. همگرایی loss:** فایل `training/reports/ats-20261108-fast-01/loss_curves.png` را باز کنید. هر دو منحنی، محور گام، checkpoint 900 و نتیجهٔ بررسی در عکس دیده شوند. شاهد عددی تکمیلی: `convergence.json` در همان پوشه، با `passed=true` و چهار بررسی موفق.

**۲. فایل‌ها، اندازه و تطبیق آداپتر:**

```powershell
$lora = 'training/reports/ats-20261108-fast-01'
$adapter = 'training/outputs/ats-20261108-fast-01/adapter'
Get-Item "$adapter/adapter_config.json", "$adapter/adapter_model.bin" | Select-Object Name, Length
Get-Content "$lora/artifact_verification.json" -Raw | ConvertFrom-Json | Select-Object selected_checkpoint_step, export_matches_checkpoint, tensor_count, adapter_base_size_ratio | Format-List
```

نام هر دو فایل، اندازه‌ها، `export_matches_checkpoint=True` و نسبت `0.019429…` در عکس باشند.

**۳. بارگذاری مجدد و ارزیابی واقعی آموزش:**

```powershell
Get-Content training/reports/ats-20261108-fast-01/evaluation.json -Raw | ConvertFrom-Json | Select-Object records, split, valid_json_rate, valid_score_rate, mae, baseline_constant_mae, adapter_reloaded | Format-List
```

اعداد ۱۰۰، ۱، ۱، ۶٫۳۸، ۱۵٫۷۴ و `adapter_reloaded=True` دیده شوند. این عکس مربوط به ارزیابی تکمیل‌شدهٔ تسک ۳ است.

### تسک ۴ — چهار عکس اصلی

**۴. زمان پاسخ و VRAM:** فایل `training/reports/inference/gpu_selected_evidence.png` را باز کنید. هر دو نمودار و خط هدف اولیهٔ ۳ ثانیه در عکس باشند؛ نقاط هم‌زمانی بالای ۳ ثانیه حذف نشوند. این شاهد GPU لپ‌تاپ است.

**۵. پاسخ‌گویی حین فشار و کنترل حافظه:**

```powershell
$gpu = Get-Content training/reports/inference/lookup_matched_hybrid_4slots.json -Raw | ConvertFrom-Json
$gpu.health_during_generation | ConvertTo-Json -Depth 4
$gpu.vram | Select-Object gpu_container_acceptance_eligible, warm_baseline_mib, peak_mib, post_drain_mib, bounded_soak_passed | Format-List
$gpu.summaries.overload | Select-Object attempts, failures | Format-List
```

۶۹ درخواست health، صفر خطا، `bounded_soak_passed=True`، اعداد VRAM و فشار ۱۶تایی دیده شوند. ۱۲ failure در بخش overload همان پاسخ‌های مورد انتظار 429 هستند.

**۶. برابری مدل ادغام‌شده:** فایل `training/reports/inference/merge_fp32_verification.json` را باز کنید؛ `passed=true`، تعداد سه ورودی و `top1_agreement=1.0` در عکس باشند. خطای RMSE هر سه کمتر از 0.000013 است. این تست روی دادهٔ ساختگی و ۳۲ توکن teacher-forced هر پاسخ انجام شده است.

**۷. انتشار کد در GitHub:** [اجرای موفق CI/CD](https://github.com/shayantq/ats-smart-backend/actions/runs/42812509524) را باز کنید و از commit `3548b2e` و مراحل سبز Tests، E2E، Build & push images و Deploy to production عکس بگیرید. مرحلهٔ self-hosted به‌دلیل مسیر استقرار انتخاب‌شده skipped است؛ مرحلهٔ معمول Deploy موفق شده است.

### دو شاهد تکمیلی

**۸. توقف فعال‌سازی مدل:** فایل `training/reports/inference/server_activation_state.json` با `status=stopped_by_user`، `activated=false` و `automatic_activation_cancelled=true`. این شاهد وضعیت باقی‌ماندهٔ تسک ۴ است، نه شاهد استقرار مدل.

**۹. تست و lint محلی بدون اجرای دوباره:** فایل `training/reports/inference/final_checks.json` با `passed=475` و exit code صفر بررسی‌ها. نتیجهٔ تست‌های CI نیز در عکس شمارهٔ ۷ قابل مشاهده است.
