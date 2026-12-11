"""Tests for Arabic normalization, tokenization, and primary book BM25 search."""

from __future__ import annotations

from app.rag.book_index import (
    BookChunkRecord,
    BookIndex,
    light_stem_arabic,
    normalize_arabic_search,
    tokenize_arabic,
)


def test_normalize_arabic_search():
    """Verify Arabic letters, diacritics, and Arabic-Indic digits normalize consistently."""
    assert normalize_arabic_search("ثَوْرَةُ ١٩١٩ فِي مِصْرَ") == "ثوره 1919 في مصر"
    assert normalize_arabic_search("أحمد وإبراهيم وآمنة") == "احمد وابراهيم وامنه"


def test_tokenize_arabic_filters_question_fillers():
    """Verify student question filler words are removed while historical terms remain."""
    tokens = tokenize_arabic("بم تفسر قيام ثورة ١٩١٩ في مصر؟")
    assert "1919" in tokens
    assert "مصر" in tokens
    assert "تفسر" not in tokens
    assert light_stem_arabic("والمصريون") == "مصري"


def test_book_index_bm25_primary_and_fallback():
    """Verify primary book returns relevant chunks and falls back cleanly on missing topics."""
    index = BookIndex(pdf_files=[], pdf_dirs=[])
    index.load_records([
        BookChunkRecord(
            chunk_id="b1",
            file_name="EgyptianHistory-Ar-EB-part1.pdf",
            book_title="كتاب التاريخ المصري - الجزء الأول",
            page_number=14,
            chunk_index=0,
            content="نجح الملك نعرمر (مينا) في توحيد مملكتي الشمال والجنوب عام 3200 ق.م وأسس الأسرة الأولى.",
            normalized_content=normalize_arabic_search(
                "نجح الملك نعرمر (مينا) في توحيد مملكتي الشمال والجنوب عام 3200 ق.م وأسس الأسرة الأولى."
            ),
        ),
        BookChunkRecord(
            chunk_id="b2",
            file_name="EgyptianHistory-Ar-EB-part2.pdf",
            book_title="كتاب التاريخ المصري - الجزء الثاني",
            page_number=88,
            chunk_index=1,
            content="اندلعت ثورة 1919 بقيادة سعد زغلول رفضاً للحماية البريطانية على مصر.",
            normalized_content=normalize_arabic_search(
                "اندلعت ثورة 1919 بقيادة سعد زغلول رفضاً للحماية البريطانية على مصر."
            ),
        ),
    ])

    hits = index.search("من هو الملك نعرمر وماذا وحد؟", min_score=0.5)
    assert len(hits) >= 1
    assert hits[0].chunk_id == "b1"
    assert hits[0].metadata.get("source_tier") == "primary_book"

    fallback_hits = index.search("تاريخ الفلسفة اليونانية عند سقراط", min_score=2.5)
    assert fallback_hits == []
