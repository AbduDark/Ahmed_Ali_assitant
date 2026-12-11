"""Local BM25 + phrase-boost search index for the primary curriculum PDF book."""

from __future__ import annotations

import json
import math
import os
import re
import threading
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from app.config import PROJECT_ROOT, settings
from app.core.logging import get_logger
from app.document.pdf_extractor import PDFExtractor
from app.rag.chunker import TextChunker

if TYPE_CHECKING:
    from app.rag.retriever import RetrievedChunk

logger = get_logger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[2]

BOOK_METADATA_MAP: dict[str, str] = {
    "EgyptianHistory-Ar-EB-part1.pdf": "كتاب التاريخ المصري - الجزء الأول",
    "EgyptianHistory-Ar-EB-part2.pdf": "كتاب التاريخ المصري - الجزء الثاني",
}

_ARABIC_DIACRITICS_RE = re.compile(r"[\u0617-\u061A\u064B-\u0652\u0670]")
_PDF_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_MULTI_SPACES_RE = re.compile(r"[ \t]+")
_MULTI_NEWLINES_RE = re.compile(r"\n{3,}")
_TOKEN_RE = re.compile(r"[\u0621-\u064Aa-zA-Z0-9]+")

_ARABIC_DIGIT_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

ARABIC_STOPWORDS: frozenset[str] = frozenset({
    # Standard Arabic stopwords (normalized forms)
    "من", "في", "علي", "الي", "عن", "مع", "هذا", "هذه", "هؤلاء", "التي", "الذي",
    "اللذان", "اللتان", "الذين", "اللاتي", "هو", "هي", "هم", "هن", "انت", "انتم",
    "انا", "نحن", "كان", "كانت", "كانوا", "يكون", "تكون", "ما", "ماذا", "متي",
    "اين", "كيف", "لماذا", "هل", "ان", "او", "ثم", "قد", "لقد", "بعد", "قبل",
    "بين", "حتي", "عند", "كل", "بعض", "غير", "نحو", "كما", "ايضا", "ذلك",
    "تلك", "اولئك", "فيه", "فيها", "فيهم", "منه", "منها", "منهم", "له", "لها",
    "لهم", "به", "بها", "بهم", "عليه", "عليها", "عليهم", "اليه", "اليها",
    "عنه", "عنها", "الا", "اما", "حيث", "اذا", "اذ", "كي", "لكي", "لن", "لم",
    "لا", "ليس", "ليست", "صار", "اصبح", "ظل", "بات", "فقط", "جدا", "هنا",
    "هناك", "دون", "سوي", "مثل", "فوق", "تحت", "امام", "خلف", "و", "ف", "ب",
    # Student question filler words
    "بم", "تفسر", "اشرح", "اشرحلي", "اذكر", "وضح", "عرف", "مين", "ايه", "ازاي",
    "ليه", "فين", "امتي", "يا", "مستر", "استاذ", "لو", "سمحت", "عايز", "اعرف",
    "معلومات", "تكلم", "تحدث", "بالتفصيل", "دلل", "تاريخيا", "سؤال", "اجابه", "اجب",
    "الكتاب", "المنهج", "الموضوع", "درس", "يعني", "المقصود", "قارن", "اكمل",
})


def clean_display_text(text: str) -> str:
    """Clean PDF text for readable display & LLM prompts without altering Arabic orthography."""
    if not text:
        return ""
    text = _PDF_CONTROL_CHARS_RE.sub("", text)
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\u0640", "")  # Remove tatweel
    text = _MULTI_SPACES_RE.sub(" ", text)
    text = _MULTI_NEWLINES_RE.sub("\n\n", text)
    lines = [line.strip() for line in text.split("\n")]
    return "\n".join(lines).strip()


def normalize_arabic_search(text: str) -> str:
    """Normalize Arabic and Latin text for search indexing and matching."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = _ARABIC_DIACRITICS_RE.sub("", text)
    text = text.replace("\u0640", "")
    text = text.translate(_ARABIC_DIGIT_TRANS)
    text = re.sub(r"[أإآٱ]", "ا", text)
    text = text.replace("ى", "ي")
    text = text.replace("ة", "ه")
    text = text.replace("ؤ", "و")
    text = text.replace("ئ", "ي")
    return text.lower()


def light_stem_arabic(token: str) -> str:
    """Apply conservative Arabic prefix/suffix stripping for search recall."""
    if not token or token.isdigit() or len(token) < 4:
        return token

    # Multi-character prefixes
    for prefix in ("وال", "بال", "كال", "فال", "لل", "ال"):
        if token.startswith(prefix) and len(token) - len(prefix) >= 3:
            token = token[len(prefix):]
            break
    else:
        if len(token) >= 5 and token[0] in ("و", "ب", "ف", "ل"):
            token = token[1:]

    # Common suffixes
    for suffix in ("ات", "ون", "ين", "ان", "ها", "هم", "هن", "كم", "نا", "ه"):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            # Keep stems >= 4 except single-char "ه" when stem >= 3
            if len(suffix) == 1 or len(token) - len(suffix) >= 3:
                candidate = token[:-len(suffix)]
                if len(candidate) >= 3:
                    token = candidate
                    break

    return token


def tokenize_arabic(text: str, *, remove_stopwords: bool = True) -> list[str]:
    """Normalize, filter, and light-stem tokens from Arabic/English/numeric text."""
    normalized = normalize_arabic_search(text)
    raw_tokens = _TOKEN_RE.findall(normalized)
    tokens: list[str] = []

    for tok in raw_tokens:
        if len(tok) == 1 and not tok.isdigit():
            continue
        stemmed = light_stem_arabic(tok)
        if remove_stopwords and (tok in ARABIC_STOPWORDS or stemmed in ARABIC_STOPWORDS):
            continue
        tokens.append(stemmed)

    return tokens


@dataclass
class BookChunkRecord:
    """In-memory representation of an indexed primary book chunk."""
    chunk_id: str
    file_name: str
    book_title: str
    page_number: int | None
    chunk_index: int
    content: str
    normalized_content: str


class BookIndex:
    """
    Thread-safe local Okapi BM25 + phrase-boost search index over primary book PDFs.
    Persists extracted & chunked text to JSON on disk keyed by file fingerprints.
    """

    CACHE_VERSION = 1
    BM25_K1 = 1.5
    BM25_B = 0.75

    def __init__(
        self,
        *,
        pdf_files: list[str] | None = None,
        pdf_dirs: list[Path] | None = None,
        cache_path: Path | None = None,
    ):
        self.pdf_files = pdf_files or settings.book_pdf_files_list
        if pdf_dirs is not None:
            self.pdf_dirs = pdf_dirs
        else:
            dirs: list[Path] = []
            if settings.book_pdf_dir:
                dirs.append(Path(settings.book_pdf_dir))
            dirs.extend([PROJECT_ROOT, BACKEND_DIR, Path.cwd()])
            self.pdf_dirs = dirs

        if cache_path is not None:
            self.cache_path = cache_path
        elif settings.book_index_cache_path:
            self.cache_path = Path(settings.book_index_cache_path)
        else:
            self.cache_path = PROJECT_ROOT / "data" / "book_index_cache.json"

        self._lock = threading.Lock()
        self._loaded = False
        self._chunks: list[BookChunkRecord] = []
        self._term_freqs: list[Counter[str]] = []
        self._doc_lens: list[int] = []
        self._avg_doc_len: float = 1.0
        self._doc_freqs: dict[str, int] = {}
        self._inverted: dict[str, list[int]] = {}
        self._stats: dict = {"files": [], "total_pages": 0, "total_chunks": 0, "from_cache": False}

    def _resolve_pdf_paths(self) -> list[Path]:
        """Locate configured PDF files across candidate directories."""
        found: list[Path] = []
        for filename in self.pdf_files:
            resolved: Path | None = None
            candidate = Path(filename)
            if candidate.is_absolute() and candidate.exists():
                resolved = candidate
            else:
                for directory in self.pdf_dirs:
                    p = directory / filename
                    if p.exists() and p.is_file():
                        resolved = p
                        break
            if resolved is not None:
                found.append(resolved)
            else:
                logger.warning(f"Primary book PDF not found: {filename}")
        return found

    @staticmethod
    def _compute_fingerprints(pdf_paths: list[Path]) -> dict[str, dict[str, int]]:
        fingerprints: dict[str, dict[str, int]] = {}
        for path in pdf_paths:
            stat = path.stat()
            fingerprints[path.name] = {
                "size": int(stat.st_size),
                "mtime": int(stat.st_mtime),
            }
        return fingerprints

    def ensure_loaded(self, force_rebuild: bool = False) -> dict:
        """Load the book index from disk cache or build it from the PDF files."""
        with self._lock:
            if self._loaded and not force_rebuild:
                return dict(self._stats)

            pdf_paths = self._resolve_pdf_paths()
            if not pdf_paths:
                self._chunks = []
                self._build_bm25_structures()
                self._loaded = True
                self._stats = {"files": [], "total_pages": 0, "total_chunks": 0, "from_cache": False}
                return dict(self._stats)

            fingerprints = self._compute_fingerprints(pdf_paths)

            if not force_rebuild and self._try_load_cache(fingerprints):
                self._loaded = True
                logger.info(
                    f"Loaded primary book index from cache: {self._stats['total_chunks']} chunks "
                    f"across {len(self._stats['files'])} files"
                )
                return dict(self._stats)

            # Build from PDFs
            extractor = PDFExtractor()
            chunker = TextChunker(
                chunk_size=min(settings.rag_chunk_size, 500),
                chunk_overlap=settings.rag_chunk_overlap,
            )

            records: list[BookChunkRecord] = []
            total_pages = 0

            for pdf_path in pdf_paths:
                extracted = extractor.extract(pdf_path)
                cleaned_pages: list[tuple[int, str]] = []
                for page in extracted.pages:
                    cleaned = clean_display_text(page.text)
                    if cleaned:
                        cleaned_pages.append((page.page_number, cleaned))

                total_pages += len(cleaned_pages)
                page_chunks = chunker.chunk_pages(cleaned_pages)
                title = BOOK_METADATA_MAP.get(pdf_path.name, pdf_path.stem)

                for ch in page_chunks:
                    content = ch["content"]
                    idx = ch["chunk_index"]
                    records.append(BookChunkRecord(
                        chunk_id=f"book:{pdf_path.name}:{idx}",
                        file_name=pdf_path.name,
                        book_title=title,
                        page_number=ch.get("page_number"),
                        chunk_index=idx,
                        content=content,
                        normalized_content=normalize_arabic_search(content),
                    ))

            self._chunks = records
            self._build_bm25_structures()
            self._stats = {
                "files": [p.name for p in pdf_paths],
                "total_pages": total_pages,
                "total_chunks": len(records),
                "from_cache": False,
                "cache_path": str(self.cache_path),
            }
            self._save_cache(fingerprints, total_pages)
            self._loaded = True

            logger.info(
                f"Built primary book index: {len(records)} chunks from {total_pages} pages "
                f"({', '.join(self._stats['files'])})"
            )
            return dict(self._stats)

    def load_records(self, records: list[BookChunkRecord]) -> None:
        """Load pre-constructed chunk records directly into memory (useful for testing)."""
        with self._lock:
            self._chunks = list(records)
            self._build_bm25_structures()
            self._stats = {
                "files": sorted({r.file_name for r in records}),
                "total_pages": len({(r.file_name, r.page_number) for r in records if r.page_number}),
                "total_chunks": len(records),
                "from_cache": False,
            }
            self._loaded = True

    def _try_load_cache(self, expected_fingerprints: dict[str, dict[str, int]]) -> bool:
        if not self.cache_path.exists():
            return False
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if data.get("version") != self.CACHE_VERSION:
                return False
            if data.get("files") != expected_fingerprints:
                return False

            raw_chunks = data.get("chunks", [])
            records = [
                BookChunkRecord(
                    chunk_id=item["chunk_id"],
                    file_name=item["file_name"],
                    book_title=item["book_title"],
                    page_number=item.get("page_number"),
                    chunk_index=item["chunk_index"],
                    content=item["content"],
                    normalized_content=item.get("normalized_content")
                    or normalize_arabic_search(item["content"]),
                )
                for item in raw_chunks
            ]
            self._chunks = records
            self._build_bm25_structures()
            self._stats = {
                "files": list(expected_fingerprints.keys()),
                "total_pages": data.get("total_pages", 0),
                "total_chunks": len(records),
                "from_cache": True,
                "cache_path": str(self.cache_path),
            }
            return True
        except Exception as e:
            logger.warning(f"Failed to read book index cache ({self.cache_path}): {e}")
            return False

    def _save_cache(self, fingerprints: dict[str, dict[str, int]], total_pages: int) -> None:
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": self.CACHE_VERSION,
                "files": fingerprints,
                "total_pages": total_pages,
                "chunks": [
                    {
                        "chunk_id": r.chunk_id,
                        "file_name": r.file_name,
                        "book_title": r.book_title,
                        "page_number": r.page_number,
                        "chunk_index": r.chunk_index,
                        "content": r.content,
                        "normalized_content": r.normalized_content,
                    }
                    for r in self._chunks
                ],
            }
            tmp_path = self.cache_path.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_path, self.cache_path)
        except Exception as e:
            logger.warning(f"Failed to persist book index cache: {e}")

    def _build_bm25_structures(self) -> None:
        self._term_freqs = []
        self._doc_lens = []
        doc_freqs: dict[str, int] = defaultdict(int)
        inverted: dict[str, list[int]] = defaultdict(list)

        for idx, record in enumerate(self._chunks):
            tokens = tokenize_arabic(record.content, remove_stopwords=True)
            tf = Counter(tokens)
            self._term_freqs.append(tf)
            self._doc_lens.append(len(tokens))
            for term in tf:
                doc_freqs[term] += 1
                inverted[term].append(idx)

        self._doc_freqs = dict(doc_freqs)
        self._inverted = dict(inverted)
        if self._doc_lens:
            total_len = sum(self._doc_lens)
            self._avg_doc_len = max(1.0, total_len / len(self._doc_lens))
        else:
            self._avg_doc_len = 1.0

    def search(
        self,
        query: str,
        *,
        top_k: int | None = None,
        min_score: float | None = None,
    ) -> list[RetrievedChunk]:
        """Search the primary book using Okapi BM25 with bigram phrase boost."""
        from app.rag.retriever import RetrievedChunk

        if not self._loaded:
            self.ensure_loaded()

        if not self._chunks:
            return []

        top_k = top_k or settings.book_top_k
        min_bm25 = settings.book_min_bm25_score if min_score is None else min_score

        query_terms = tokenize_arabic(query, remove_stopwords=True)
        if not query_terms:
            query_terms = tokenize_arabic(query, remove_stopwords=False)
        if not query_terms:
            return []

        unique_terms = list(dict.fromkeys(query_terms))
        num_docs = len(self._chunks)

        # Gather candidate documents containing at least one query term
        candidate_indices: set[int] = set()
        term_idf: dict[str, float] = {}
        for term in unique_terms:
            df = self._doc_freqs.get(term, 0)
            if df > 0:
                term_idf[term] = math.log((num_docs - df + 0.5) / (df + 0.5) + 1.0)
                candidate_indices.update(self._inverted.get(term, []))

        if not candidate_indices:
            return []

        # Precompute normalized query bigrams for phrase boosting
        norm_words = _TOKEN_RE.findall(normalize_arabic_search(query))
        content_words = [
            w for w in norm_words
            if len(w) > 1 and w not in ARABIC_STOPWORDS and light_stem_arabic(w) not in ARABIC_STOPWORDS
        ]
        query_bigrams = [
            f"{content_words[i]} {content_words[i + 1]}"
            for i in range(len(content_words) - 1)
        ]

        scored: list[tuple[float, int]] = []
        for doc_idx in candidate_indices:
            tf_map = self._term_freqs[doc_idx]
            dl = self._doc_lens[doc_idx] or 1
            bm25 = 0.0
            matched_terms = 0
            max_matched_idf = 0.0

            for term in unique_terms:
                tf = tf_map.get(term, 0)
                if tf <= 0:
                    continue
                matched_terms += 1
                idf = term_idf[term]
                if idf > max_matched_idf:
                    max_matched_idf = idf
                denom = tf + self.BM25_K1 * (1.0 - self.BM25_B + self.BM25_B * (dl / self._avg_doc_len))
                bm25 += idf * ((tf * (self.BM25_K1 + 1.0)) / denom)

            # Phrase boost when consecutive query words appear adjacent in text
            if query_bigrams:
                norm_text = self._chunks[doc_idx].normalized_content
                if any(bg in norm_text for bg in query_bigrams):
                    bm25 *= 1.35

            if bm25 < min_bm25:
                continue

            # Relevance gate for multi-term queries: prevent single generic word matches
            if len(unique_terms) >= 2 and matched_terms < 2 and max_matched_idf < 3.0:
                continue

            scored.append((bm25, doc_idx))

        if not scored:
            return []

        scored.sort(key=lambda item: item[0], reverse=True)
        results: list[RetrievedChunk] = []

        for bm25_score, doc_idx in scored[:top_k]:
            rec = self._chunks[doc_idx]
            norm_score = round(min(1.0, bm25_score / (bm25_score + 6.0)), 4)
            results.append(RetrievedChunk(
                chunk_id=rec.chunk_id,
                content=rec.content,
                score=norm_score,
                reference_id=f"book:{rec.file_name}",
                reference_title=rec.book_title,
                page_number=rec.page_number,
                section=None,
                metadata={
                    "source_tier": "primary_book",
                    "file_name": rec.file_name,
                    "bm25_score": round(bm25_score, 3),
                },
            ))

        return results


_book_index_instance: BookIndex | None = None
_book_index_lock = threading.Lock()


def get_book_index() -> BookIndex:
    """Return the singleton primary book index instance."""
    global _book_index_instance
    if _book_index_instance is None:
        with _book_index_lock:
            if _book_index_instance is None:
                _book_index_instance = BookIndex()
    return _book_index_instance
