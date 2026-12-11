# تشغيل البوت على Windows Server كـ BackgroundService

يعمل البوت كخدمة ويندوز أصلية (`Windows Service`) عبر **WinSW (Windows Service Wrapper)** بدون الحاجة إلى Docker أو تغيير بنية المشروع، مع تحميل تلقائي لملفي الكتاب الأساسي (`EgyptianHistory-Ar-EB-part1.pdf` و `EgyptianHistory-Ar-EB-part2.pdf`) والعمل في وضع **Polling** مباشرة.

---

## المتطلبات على السيرفر
1. **Windows Server 2016 / 2019 / 2022** (أو Windows 10/11).
2. **Python 3.12 أو أحدث** (تأكد من تفعيل خيار **Add Python to PATH** أثناء التثبيت).
3. ملف `.env` في المجلد الرئيسي للمشروع يحتوي على:
   - `TELEGRAM_BOT_TOKEN` (توكن البوت من `@BotFather`)
   - مفتاح AI صالح مثل `GROQ_API_KEY` أو `OPENROUTER_API_KEY` أو `GEMINI_API_KEY`
4. وجود ملفي الكتاب في المجلد الرئيسي للمشروع:
   - `EgyptianHistory-Ar-EB-part1.pdf`
   - `EgyptianHistory-Ar-EB-part2.pdf`

---

## خطوات التثبيت والتشغيل (مرة واحدة)

افتح **PowerShell كمسؤول (Run as Administrator)** داخل مجلد المشروع ثم نفّذ:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\windows\install_service.ps1
```

سيقوم السكربت تلقائياً بما يلي:
1. إنشاء البيئة الافتراضية `backend\.venv` وتثبيت حزم المشروع.
2. فهرسة ملفي الكتاب الأساسي (`data\book_index_cache.json`) لضمان البحث السريع والدقيق.
3. تحميل `WinSW-x64.exe` (v2.12.0) داخل `windows\BotAssistantService.exe`.
4. تسجيل خدمة ويندوز باسم **`BotAssistantBot`** (تبدأ تلقائياً مع تشغيل السيرفر وتعيد التشغيل تلقائياً عند أي عطل) وتشغيلها فوراً.

### خيارات التثبيت المتقدمة
- **تشغيل البوت فقط (الافتراضي — بدون الحاجة إلى PostgreSQL أو Redis):**
  ```powershell
  .\windows\install_service.ps1 -Mode bot
  ```
- **تشغيل FastAPI + البوت معاً (في حال وجود PostgreSQL محلي):**
  ```powershell
  .\windows\install_service.ps1 -Mode full
  ```
- **تحديد مسار Python يدوياً:**
  ```powershell
  .\windows\install_service.ps1 -PythonExe "C:\Python312\python.exe"
  ```
- **في حال كان السيرفر معزولاً بدون إنترنت (Offline WinSW):**
  قم بتنزيل `WinSW-x64.exe` (v2.12.0) من جهاز آخر وضعه باسم:
  `windows\BotAssistantService.exe`
  ثم شغّل:
  ```powershell
  .\windows\install_service.ps1 -SkipDownload
  ```

---

## إدارة الخدمة اليومية

```powershell
# عرض حالة الخدمة
.\windows\manage_service.ps1 status

# عرض آخر السجلات
.\windows\manage_service.ps1 logs

# إعادة تشغيل / إيقاف / تشغيل
.\windows\manage_service.ps1 restart
.\windows\manage_service.ps1 stop
.\windows\manage_service.ps1 start

# إعادة فهرسة الكتاب بعد تحديث ملفات PDF
.\windows\manage_service.ps1 reindex
```

يمكنك أيضاً التحكم في الخدمة من واجهة ويندوز: اضغط `Win + R` واكتب `services.msc` وابحث عن **`BotAssistant Telegram Bot`**.

---

## إزالة الخدمة

```powershell
.\windows\uninstall_service.ps1
```

---

## استكشاف الأخطاء
- **ملفات السجلات (Logs):** تجدها في مجلد `logs\`:
  - `logs\bot.log` (سجل البوت وفهرسة الكتاب وأي أخطاء اتصال)
  - `logs\BotAssistantService.out.log` و `BotAssistantService.err.log`
- **تأكد من عدم تشغيل نسخة أخرى بنفس التوكن:** لأن وضع Polling يسمح بعملية واحدة فقط لنفس `TELEGRAM_BOT_TOKEN` (إذا كان التوكن يعمل على Docker قديم أو سيرفر آخر، أوقفه أولاً لتجنب خطأ Telegram `409 Conflict`).
