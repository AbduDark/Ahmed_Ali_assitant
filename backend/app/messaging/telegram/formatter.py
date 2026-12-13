"""Telegram message formatting utilities."""

from __future__ import annotations

import html
import re


_TRAILING_REFS_BLOCK_RE = re.compile(
    r"(?:\n|^)\s*(?:[📚📖📌🔖📝🔍]*\s*)?(?:\*{1,2}|_{1,2}|#{1,6})?\s*"
    r"(?:المصادر والمراجع|المصادر|المراجع|المصدر|المرجع)\s*:[\s\S]*$",
    re.MULTILINE,
)
_INLINE_CITATION_RE = re.compile(r"\s*\[(?:مرجع|فقرة)\s*\d+\]|\s*\[\d+\]")
_PDF_FILENAME_RE = re.compile(r"EgyptianHistory-Ar-EB-part[12]\.pdf", re.IGNORECASE)


def strip_reference_blocks(text: str) -> str:
    """Remove trailing source/reference sections and inline citation markers."""
    if not text:
        return ""
    cleaned = _TRAILING_REFS_BLOCK_RE.sub("", text)
    cleaned = _INLINE_CITATION_RE.sub("", cleaned)
    cleaned = _PDF_FILENAME_RE.sub("", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def markdown_to_telegram_html(text: str) -> str:
    """
    Convert LLM Markdown output into clean Telegram HTML (ParseMode.HTML)
    with zero raw '#', '**', '__', or code-fence clutter.
    """
    if not text:
        return ""

    text = strip_reference_blocks(text)
    text = text.replace("\r\n", "\n")

    # Escape HTML special characters first
    escaped = html.escape(text, quote=False)

    # Remove fenced code block lines (```lang / ```)
    escaped = re.sub(r"(?m)^\s*```[a-zA-Z0-9_-]*\s*$", "", escaped)

    # Strip horizontal rules (---, ***, ___)
    escaped = re.sub(r"(?m)^\s*[-*_]{3,}\s*$", "", escaped)

    # Convert Markdown headings (# Title -> <b>Title</b>)
    def _heading_repl(match: re.Match[str]) -> str:
        inner = match.group(1).strip()
        inner = inner.replace("**", "").replace("__", "").strip()
        return f"<b>{inner}</b>"

    escaped = re.sub(r"(?m)^\s*#{1,6}\s+(.+?)\s*#*\s*$", _heading_repl, escaped)

    # Strip blockquote markers (> )
    escaped = re.sub(r"(?m)^\s*&gt;\s?", "", escaped)

    # Convert Markdown bullet lists (- item / * item / + item) to clean bullet dots
    escaped = re.sub(r"(?m)^\s*[-*+]\s+", "• ", escaped)

    # Convert Markdown links [label](url) to label
    escaped = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r"\1", escaped)

    # Convert **bold** and __bold__
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped)
    escaped = re.sub(r"__(.+?)__", r"<b>\1</b>", escaped)

    # Convert inline `code`
    escaped = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escaped)

    # Convert single-asterisk *italic* (only when not spacing around asterisks)
    escaped = re.sub(r"(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)", r"<i>\1</i>", escaped)

    # Strip any remaining stray/unclosed markdown tokens
    escaped = escaped.replace("**", "").replace("__", "").replace("~~", "").replace("`", "")
    escaped = re.sub(r"(?m)^#{1,6}\s*", "", escaped)

    # Clean excessive blank lines
    escaped = re.sub(r"\n{3,}", "\n\n", escaped)
    return escaped.strip()


def strip_markdown_to_plain(text: str) -> str:
    """Convert text to pure plain text with no Markdown symbols or HTML tags."""
    if not text:
        return ""
    html_text = markdown_to_telegram_html(text)
    plain = re.sub(r"<[^>]+>", "", html_text)
    plain = html.unescape(plain)
    plain = re.sub(r"\n{3,}", "\n\n", plain)
    return plain.strip()


def split_message(text: str, max_length: int = 4000) -> list[str]:
    """
    Split a long message into multiple chunks suitable for Telegram.
    Telegram has a 4096 character limit per message.
    Tries to split cleanly at paragraph breaks, newlines, or sentence boundaries.
    """
    if not text:
        return []
    if len(text) <= max_length:
        return [text]

    chunks: list[str] = []
    remaining = text.strip()

    while remaining:
        if len(remaining) <= max_length:
            chunks.append(remaining)
            break

        segment = remaining[:max_length]

        # 1. Try paragraph break
        split_pos = segment.rfind("\n\n")

        # 2. Try single newline
        if split_pos == -1 or split_pos < max_length // 3:
            split_pos = segment.rfind("\n")

        # 3. Try Arabic/English sentence endings
        if split_pos == -1 or split_pos < max_length // 3:
            for punct in [". ", "؟ ", "! ", "، ", ".\n", "؟\n", "!\n"]:
                pos = segment.rfind(punct)
                if pos > split_pos:
                    split_pos = pos + len(punct) - 1

        # 4. Try whitespace
        if split_pos == -1 or split_pos < max_length // 3:
            split_pos = segment.rfind(" ")

        # 5. Fallback hard cut
        if split_pos <= 0:
            split_pos = max_length

        chunk = remaining[:split_pos].strip()
        if chunk:
            chunks.append(chunk)
        remaining = remaining[split_pos:].lstrip()

    return chunks or [text]


def truncate_message(text: str, max_length: int = 4096) -> str:
    """
    Telegram messages have a 4096 character limit.
    Truncate intelligently at sentence boundaries.
    """
    if len(text) <= max_length:
        return text

    # Try to cut at a sentence boundary
    truncated = text[: max_length - 50]
    last_period = max(
        truncated.rfind("."),
        truncated.rfind("。"),
        truncated.rfind("،"),
        truncated.rfind("\n"),
    )

    if last_period > max_length // 2:
        truncated = truncated[:last_period + 1]

    return truncated + "\n\n... (تم اختصار الإجابة)"


def format_error_message(error_type: str = "general") -> str:
    """Return a user-friendly Arabic error message."""
    messages = {
        "general": "عذراً، حدث خطأ أثناء معالجة طلبك. يرجى المحاولة مرة أخرى. 🔄",
        "rate_limit": "تم الوصول إلى الحد المؤقت للطلبات. حاول مرة أخرى بعد قليل. ⏳",
        "ai_unavailable": "عذراً، خدمة الذكاء الاصطناعي غير متاحة حالياً. يرجى المحاولة لاحقاً. 🔧",
        "file_too_large": "حجم الملف كبير جداً. الحد الأقصى المسموح هو 100 ميجابايت. 📁",
        "unsupported_file": "نوع الملف غير مدعوم. الأنواع المدعومة: PDF, DOCX, TXT, PPTX 📄",
    }
    return messages.get(error_type, messages["general"])


def format_welcome_message(first_name: str = "") -> str:
    """Format the welcome message for /start using Telegram HTML."""
    cleaned_name = (first_name or "").strip()
    if cleaned_name and cleaned_name != "طالب":
        safe_name = html.escape(cleaned_name)
        greeting = f"أهلاً بيك يا <b>{safe_name}</b>، يا بطل البكالوريا! ⚔️"
    else:
        greeting = "أهلاً بيك يا بطل البكالوريا! ⚔️"

    return (
        f"{greeting}\n\n"
        "معاك <b>الجنرال أحمد علي</b> — هنا مش مجرد مكان للأسئلة، هنا <b>غرفة عملياتنا التاريخية</b>! 🏛️\n\n"
        "• 📚 عندك سؤال في التاريخ؟\n"
        "• 🤔 واقف قدام نقطة مش فاهمها؟\n"
        "• 📝 محتاج مساعدة في حل سؤال أو تراجع معلومة قبل الامتحان؟\n\n"
        "ابعتلي سؤالك دلوقتي، وأنا معاك خطوة بخطوة.\n"
        "وخلي بالك: مفيش سؤال تافه، ومفيش نقطة هنسيبها غير لما تفهمها صح! ✅\n\n"
        "🎯 <b>هدفنا:</b> مش تحفظ التاريخ وبس... هدفنا تدخل الامتحان وأنت فاهم وواثق من نفسك.\n\n"
        "📞 <b>نظام العمل والتواصل (سنتر وأونلاين):</b>\n"
        "• 01040854770\n"
        "• 01118905493\n\n"
        "📝 <b>كيفية الاستخدام:</b>\n"
        "• اكتب سؤالك في التاريخ مباشرة وهرد عليك فوراً\n"
        "• /subjects - لعرض المواد المتاحة\n"
        "• /contact - لأرقام التواصل ونظام الحصص\n"
        "• /help - للمساعدة والتعليمات\n\n"
        "💪 <b>مع الجنرال أحمد علي... التاريخ مش صعب، إحنا اللي هنخليه سهل!</b>"
    )


def format_help_message() -> str:
    """Format the help message using Telegram HTML."""
    return (
        "⚔️ <b>غرفة عمليات الجنرال أحمد علي — المساعدة</b>\n\n"
        "أهلاً بيك يا بطل البكالوريا! معاك <b>الجنرال أحمد علي</b> في غرفة عملياتنا التاريخية، "
        "عشان نذاكر التاريخ صح ونخلي كل نقطة في المنهج سهلة ومفهومة خطوة بخطوة.\n\n"
        "<b>الأوامر المتاحة:</b>\n"
        "• /start - رسالة الترحيب والبدء\n"
        "• /subjects - عرض المواد المتاحة\n"
        "• /contact - نظام الحصص (سنتر وأونلاين) وأرقام التواصل\n"
        "• /cancel - بدء محادثة جديدة\n"
        "• /help - عرض هذه الرسالة\n\n"
        "<b>نصائح عشان تستفيد بأقصى شكل:</b>\n"
        "• اكتب سؤالك في التاريخ بوضوح وهجاوبك خطوة بخطوة\n"
        "• حدد الدرس أو الجزئية اللي بتسأل فيها لو أمكن\n"
        "• تقدر تكمل وتستفسر أكتر في نفس المحادثة\n"
        "• استخدم 👍 أو 👎 لتقييم الإجابة\n\n"
        "📞 <b>نظام الشرح والتواصل:</b>\n"
        "شغالين الاتنين: <b>سنتر وأونلاين</b>\n"
        "• 01040854770\n"
        "• 01118905493\n\n"
        "📌 كل الشرح والإجابات مبنية على المنهج الدراسي المعتمد — "
        "<b>مع الجنرال أحمد علي، التاريخ مش صعب... إحنا اللي هنخليه سهل!</b> 💪"
    )


def format_contact_message() -> str:
    """Format the contact and class-mode message using Telegram HTML."""
    return (
        "📞 <b>التواصل ونظام الحصص — الجنرال أحمد علي ⚔️</b>\n\n"
        "أهلاً بيك يا بطل البكالوريا!\n"
        "إحنا شغالين الاتنين: <b>سنتر وأونلاين</b>، عشان تقدر تتابع وتتفوق بالنظام اللي يناسبك.\n\n"
        "<b>أرقام التواصل والحجز والاستفسار:</b>\n"
        "• 01040854770\n"
        "• 01118905493\n\n"
        "ولو عندك أي سؤال في التاريخ ابعته هنا فوراً، وأنا معاك خطوة بخطوة! 💪"
    )


def format_feedback_prompt() -> str:
    """Ask for feedback after an answer."""
    return "\n\nهل كانت الإجابة مفيدة؟ 👍 أو 👎"
