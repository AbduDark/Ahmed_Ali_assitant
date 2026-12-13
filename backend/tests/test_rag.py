"""Tests for RAG prompt builder, validator, and citation formatting."""

from __future__ import annotations

import pytest
from app.rag.citation import format_citations
from app.rag.prompt_builder import PromptBuilder, is_meta_query_text
from app.rag.retriever import RetrievedChunk
from app.rag.validator import AnswerValidator, LOW_CONFIDENCE_MSG_AR


def test_prompt_builder():
    """Verify prompt builder prioritizes primary book chunks without leaking reference labels."""
    builder = PromptBuilder()

    chunks = [
        RetrievedChunk(
            chunk_id="c1",
            content="بنى الملك خوفو الهرم الأكبر في الجيزة.",
            score=0.92,
            reference_id="book:EgyptianHistory-Ar-EB-part1.pdf",
            reference_title="كتاب التاريخ المصري - الجزء الأول",
            page_number=45,
            metadata={"source_tier": "primary_book"},
        )
    ]

    messages = builder.build(
        question="من بنى الهرم الأكبر؟",
        retrieved_chunks=chunks,
        teacher_instructions=["اشرح بأسلوب مبسط وشجع الطالب دائماً."],
    )

    assert len(messages) == 2
    assert messages[0].role == "system"
    assert "الجنرال أحمد علي" in messages[0].content
    assert "01040854770" in messages[0].content
    assert "01118905493" in messages[0].content
    assert "سنتر وأونلاين" in messages[0].content
    assert "ممنوع تماماً ذكر أسماء المراجع" in messages[0].content
    assert "اشرح بأسلوب مبسط" in messages[0].content
    assert messages[1].role == "user"
    assert "محتوى الكتاب الأساسي" in messages[1].content
    assert "بنى الملك خوفو الهرم الأكبر" in messages[1].content
    assert "EgyptianHistory-Ar-EB-part1.pdf" not in messages[1].content
    assert "[مرجع" not in messages[1].content
    assert "سؤال الطالب: من بنى الهرم الأكبر؟" in messages[1].content


def test_prompt_builder_fallback_when_no_book_chunks():
    """Verify prompt builder switches to supporting references note when book has no matches."""
    builder = PromptBuilder()

    messages = builder.build(
        question="من هو سقراط؟",
        retrieved_chunks=[],
    )

    assert len(messages) == 2
    assert "لم يتم العثور على فقرة مباشرة لهذا السؤال في الكتاب الأساسي" in messages[1].content
    assert "المراجع التاريخية المساندة" in messages[1].content


def test_is_meta_query_text_and_prompt_builder():
    """Verify identity/logistics queries are detected without catching historical questions."""
    assert is_meta_query_text("أنت مين؟") is True
    assert is_meta_query_text("مين أنت؟") is True
    assert is_meta_query_text("المستر شغال سنتر أو أونلاين؟") is True
    assert is_meta_query_text("أرقام التواصل إيه؟") is True
    assert is_meta_query_text("السلام عليكم") is True

    # Historical questions must NOT be flagged as meta queries
    assert is_meta_query_text("من هو محمد علي؟") is False
    assert is_meta_query_text("من هو أحمد عرابي؟") is False
    assert is_meta_query_text("بم تفسر قيام ثورة 1919؟") is False

    builder = PromptBuilder()
    messages = builder.build(
        question="المستر شغال سنتر أو أونلاين؟",
        retrieved_chunks=[],
        is_meta_query=True,
    )
    assert len(messages) == 2
    assert "رسالة الطالب تفاعلية" in messages[1].content
    assert "بصياغة متجددة غير مكررة" in messages[1].content

    welcome_msgs = builder.build_welcome_prompt("عمر")
    assert len(welcome_msgs) == 2
    assert "الجنرال أحمد علي" in welcome_msgs[0].content
    assert "01040854770" in welcome_msgs[0].content
    assert "01118905493" in welcome_msgs[0].content
    assert "سنتر وأونلاين" in welcome_msgs[0].content
    assert "عمر" in welcome_msgs[1].content


def test_answer_validator_no_chunks():
    """Verify fallback to supporting references returns the generated answer cleanly."""
    validator = AnswerValidator(confidence_threshold=0.5)
    answer, confidence, is_grounded = validator.validate(
        answer="إجابة تاريخية من المراجع المساندة",
        retrieved_chunks=[],
        question="سؤال مساند",
    )

    assert is_grounded is False
    assert confidence == 0.70
    assert answer == "إجابة تاريخية من المراجع المساندة"


def test_citation_formatting():
    """Verify clean Arabic citation generation without duplicate references."""
    chunks = [
        RetrievedChunk(
            chunk_id="c1",
            content="نص 1",
            score=0.88,
            reference_id="r1",
            reference_title="كتاب الجغرافيا العامة",
            page_number=12,
        ),
        RetrievedChunk(
            chunk_id="c2",
            content="نص 2",
            score=0.82,
            reference_id="r1",  # Duplicate ref id, should deduplicate
            reference_title="كتاب الجغرافيا العامة",
            page_number=12,
        ),
    ]

    formatted = format_citations(chunks)
    assert "📚 المصدر:" in formatted
    assert "كتاب الجغرافيا العامة" in formatted
    assert "صفحة 12" in formatted
    assert formatted.count("كتاب الجغرافيا العامة") == 1
