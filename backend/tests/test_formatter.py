"""Tests for clean Telegram HTML formatting and reference stripping."""

from __future__ import annotations

from app.messaging.telegram.formatter import (
    format_contact_message,
    format_help_message,
    format_welcome_message,
    markdown_to_telegram_html,
    strip_markdown_to_plain,
    strip_reference_blocks,
)


def test_markdown_to_telegram_html_strips_markdown_clutter():
    """Ensure headings, bold, bullets, and code fences convert cleanly with zero raw ** or #."""
    raw = (
        "### الملك نعرمر (مينا)\n\n"
        "**أهم إنجازاته:**\n"
        "- توحيد القطرين عام *3200 ق.م*\n"
        "- بناء مدينة `منف`\n"
        "---\n"
        "هل ترغب في توضيح تفاصيل جانب معين؟"
    )
    rendered = markdown_to_telegram_html(raw)

    assert "#" not in rendered
    assert "**" not in rendered
    assert "<b>الملك نعرمر (مينا)</b>" in rendered
    assert "<b>أهم إنجازاته:</b>" in rendered
    assert "• توحيد القطرين عام <i>3200 ق.م</i>" in rendered
    assert "<code>منف</code>" in rendered


def test_strip_reference_blocks_removes_sources_and_filenames():
    """Ensure trailing reference blocks, inline tags, and PDF filenames are stripped."""
    raw = (
        "وحد الملك نعرمر القطرين في أسرة واحدة [مرجع 1] "
        "كما ورد في EgyptianHistory-Ar-EB-part1.pdf.\n\n"
        "📚 المصادر:\n"
        "• سليم حسن - موسوعة مصر القديمة"
    )
    cleaned = strip_reference_blocks(raw)

    assert "المصادر" not in cleaned
    assert "سليم حسن" not in cleaned
    assert "[مرجع 1]" not in cleaned
    assert "EgyptianHistory-Ar-EB-part1.pdf" not in cleaned
    assert "وحد الملك نعرمر القطرين" in cleaned


def test_strip_markdown_to_plain_has_no_tags_or_symbols():
    """Ensure plain text fallback has neither Markdown syntax nor HTML tags."""
    raw = "## عنوان\n**نص مهم** و <مثال> & تفصيل"
    plain = strip_markdown_to_plain(raw)

    assert "#" not in plain
    assert "**" not in plain
    assert "<b>" not in plain
    assert "عنوان" in plain
    assert "<مثال> & تفصيل" in plain


def test_format_welcome_message_escapes_html():
    """Ensure dynamic Telegram user names are HTML-escaped and include General Ahmed Ali persona."""
    msg = format_welcome_message("أحمد <script>&")
    assert "أحمد &lt;script&gt;&amp;" in msg
    assert "<b>كيفية الاستخدام:</b>" in msg
    assert "الجنرال أحمد علي" in msg
    assert "بطل البكالوريا" in msg
    assert "01040854770" in msg
    assert "01118905493" in msg
    assert "مساعد تعليمي ذكي" not in msg
    assert "مساعدك التعليمي" not in msg


def test_format_help_and_contact_messages():
    """Ensure help and contact messages reflect center/online classes and contact numbers."""
    help_msg = format_help_message()
    contact_msg = format_contact_message()

    for msg in (help_msg, contact_msg):
        assert "الجنرال أحمد علي" in msg
        assert "سنتر وأونلاين" in msg
        assert "01040854770" in msg
        assert "01118905493" in msg
        assert "مساعد تعليمي ذكي" not in msg
