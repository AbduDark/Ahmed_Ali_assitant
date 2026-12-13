"""Telegram bot command and message handlers with real-time typing and interactive UX."""

from __future__ import annotations

import asyncio
import html
import time
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from app.config import settings
from app.core.logging import get_logger
from app.core.rate_limiter import RateLimiter
from app.database import async_session_factory
from app.messaging.telegram.formatter import (
    format_contact_message,
    format_error_message,
    format_help_message,
    format_welcome_message,
    markdown_to_telegram_html,
    split_message,
    strip_markdown_to_plain,
    strip_reference_blocks,
)
from app.models.conversation import Conversation, Message, MessageRole
from app.models.student import Student
from app.models.subject import Subject
from app.rag.pipeline import RAGPipeline

logger = get_logger(__name__)

# Shared RAG pipeline instance
_rag_pipeline: RAGPipeline | None = None

# Standalone mode fallback state (used when PostgreSQL/Redis are not running)
_standalone_mode: bool = settings.standalone_mode
_memory_conversations: dict[int, list[dict]] = {}
_memory_rate_limits: dict[int, list[float]] = {}
_MAX_MEMORY_USERS = 5000


def set_standalone_mode(enabled: bool) -> None:
    """Enable or disable standalone (no-DB/no-Redis) mode."""
    global _standalone_mode
    _standalone_mode = enabled


def is_standalone_mode() -> bool:
    """Return whether standalone mode is active."""
    return _standalone_mode


def _check_memory_rate_limit(user_id: int) -> bool:
    """Return True if within per-student sliding-window limit, False if exceeded."""
    now = time.monotonic()
    window_start = now - 60.0
    timestamps = [t for t in _memory_rate_limits.get(user_id, []) if t > window_start]
    if len(timestamps) >= settings.rate_limit_student_per_minute:
        _memory_rate_limits[user_id] = timestamps
        return False
    timestamps.append(now)
    _memory_rate_limits[user_id] = timestamps
    if len(_memory_rate_limits) > _MAX_MEMORY_USERS:
        oldest_key = next(iter(_memory_rate_limits))
        _memory_rate_limits.pop(oldest_key, None)
    return True


def _append_memory_history(user_id: int, question: str, answer: str) -> None:
    """Store recent conversation turns in memory for standalone follow-up context."""
    history = _memory_conversations.setdefault(user_id, [])
    history.append({"role": "user", "content": question})
    history.append({"role": "assistant", "content": answer})
    if len(history) > 6:
        _memory_conversations[user_id] = history[-6:]
    if len(_memory_conversations) > _MAX_MEMORY_USERS:
        oldest_key = next(iter(_memory_conversations))
        _memory_conversations.pop(oldest_key, None)


def get_rag_pipeline() -> RAGPipeline:
    global _rag_pipeline
    if _rag_pipeline is None:
        _rag_pipeline = RAGPipeline()
    return _rag_pipeline


# Persistent Quick Reply Keyboard
QUICK_MENU_KEYBOARD = ReplyKeyboardMarkup(
    [
        [KeyboardButton("📚 المواد المتاحة"), KeyboardButton("❓ مساعدة")],
        [KeyboardButton("📞 الحجز والتواصل"), KeyboardButton("🔄 محادثة جديدة")],
    ],
    resize_keyboard=True,
    is_persistent=True,
)


def get_answer_inline_keyboard() -> InlineKeyboardMarkup:
    """Create interactive feedback and action buttons for AI answers."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("👍 إجابة ممتازة", callback_data="feedback_good"),
            InlineKeyboardButton("👎 تحتاج توضيح", callback_data="feedback_bad"),
        ],
        [
            InlineKeyboardButton("📚 المواد الدراسية", callback_data="btn_subjects"),
            InlineKeyboardButton("❓ مساعدة", callback_data="btn_help"),
        ],
    ])


async def _keep_typing(chat, stop_event: asyncio.Event) -> None:
    """Continuously send typing action every 3.5 seconds until stop_event is set."""
    while not stop_event.is_set():
        try:
            await chat.send_action(ChatAction.TYPING)
        except Exception:
            pass
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=3.5)
        except asyncio.TimeoutError:
            pass


# ── Command Handlers ─────────────────────────────────────────


async def start_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /start command — register student and send welcome."""
    if not update.effective_user or not update.message:
        return

    user = update.effective_user
    if not is_standalone_mode():
        try:
            async with async_session_factory() as db:
                await _get_or_create_student(db, user)
                await db.commit()
        except Exception as db_err:
            logger.warning(f"Database unavailable in /start handler, continuing without DB: {db_err}")

    welcome_html = ""
    try:
        await update.message.chat.send_action(ChatAction.TYPING)
        rag = get_rag_pipeline()
        raw_welcome = await asyncio.wait_for(
            rag.generate_welcome(user.first_name or ""),
            timeout=6.0,
        )
        if raw_welcome and not any(
            banned in raw_welcome
            for banned in ("مساعد ذكي", "مساعد تعليمي ذكي", "ذكاء اصطناعي", "نموذج لغوي")
        ):
            welcome_html = markdown_to_telegram_html(strip_reference_blocks(raw_welcome))
    except Exception as welcome_err:
        logger.warning(f"Dynamic /start welcome fell back to template: {welcome_err}")

    if not welcome_html:
        welcome_html = format_welcome_message(user.first_name or "")

    try:
        await update.message.reply_text(
            welcome_html,
            parse_mode=ParseMode.HTML,
            reply_markup=QUICK_MENU_KEYBOARD,
        )
    except Exception as html_err:
        logger.warning(f"HTML formatting failed on /start welcome: {html_err}. Sending plain text.")
        await update.message.reply_text(
            strip_markdown_to_plain(welcome_html),
            reply_markup=QUICK_MENU_KEYBOARD,
        )
    logger.info(f"Student started bot: {user.id} ({user.first_name})")


async def help_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /help command."""
    if not update.message:
        return
    await update.message.reply_text(
        format_help_message(),
        parse_mode=ParseMode.HTML,
        reply_markup=QUICK_MENU_KEYBOARD,
    )


async def contact_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /contact command — show center/online class modes and contact numbers."""
    if not update.message:
        return
    await update.message.reply_text(
        format_contact_message(),
        parse_mode=ParseMode.HTML,
        reply_markup=QUICK_MENU_KEYBOARD,
    )


async def subjects_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /subjects command — list available subjects."""
    if not update.message:
        return

    subjects = []
    if not is_standalone_mode():
        try:
            async with async_session_factory() as db:
                result = await db.execute(
                    select(Subject).where(Subject.is_active.is_(True))
                )
                subjects = result.scalars().all()
        except Exception as db_err:
            logger.warning(f"Database unavailable in /subjects handler: {db_err}")

    if not subjects:
        await update.message.reply_text(
            "📚 <b>المواد الدراسية:</b>\n\n"
            "• <b>التاريخ المصري</b> (المنهج الدراسي المعتمد)\n\n"
            "يمكنك طرح سؤالك في التاريخ مباشرة وسأساعدك! 🎓",
            parse_mode=ParseMode.HTML,
            reply_markup=QUICK_MENU_KEYBOARD,
        )
        return

    text = "📚 <b>المواد الدراسية المتاحة:</b>\n\n"
    for subj in subjects:
        text += f"• <b>{html.escape(subj.name_ar)}</b>"
        if subj.name_en:
            text += f" ({html.escape(subj.name_en)})"
        if subj.description:
            text += f" - {html.escape(subj.description)}"
        text += "\n"

    text += "\n💡 <i>اكتب سؤالك عن أي درس أو مفهوم وسأجيبك فوراً!</i>"
    await update.message.reply_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=QUICK_MENU_KEYBOARD,
    )


async def cancel_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /cancel or starting fresh conversation."""
    if not update.effective_user or not update.message:
        return

    user = update.effective_user
    _memory_conversations.pop(user.id, None)

    if not is_standalone_mode():
        try:
            async with async_session_factory() as db:
                student = await _get_or_create_student(db, user)
                result = await db.execute(
                    select(Conversation)
                    .where(Conversation.student_id == student.id, Conversation.is_active.is_(True))
                )
                for conv in result.scalars().all():
                    conv.is_active = False
                await db.commit()
        except Exception as db_err:
            logger.warning(f"Database unavailable in /cancel handler: {db_err}")

    await update.message.reply_text(
        "✨ تم فتح محادثة جديدة يا بطل! ابعت سؤالك في التاريخ وأنا معاك خطوة بخطوة. ⚔️🎓",
        reply_markup=QUICK_MENU_KEYBOARD,
    )


# ── Callback Query Handler (Interactive Buttons) ────────────


async def callback_query_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle inline button reactions and navigation."""
    query = update.callback_query
    if not query:
        return

    await query.answer()
    data = query.data

    if data == "feedback_good":
        await query.edit_message_reply_markup(
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✨ شكراً لتقييمك الإيجابي! سعداء بمساعدتك 🎓", callback_data="noop")]
            ])
        )
    elif data == "feedback_bad":
        await query.edit_message_reply_markup(
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📝 تم تسجيل ملاحظتك وسنعمل على تحسين الشرح", callback_data="noop")]
            ])
        )
    elif data == "btn_subjects":
        subjects = []
        if not is_standalone_mode():
            try:
                async with async_session_factory() as db:
                    result = await db.execute(select(Subject).where(Subject.is_active.is_(True)))
                    subjects = result.scalars().all()
            except Exception as db_err:
                logger.warning(f"Database unavailable in btn_subjects: {db_err}")

        if not subjects:
            await query.message.reply_text(
                "📚 <b>المواد الدراسية:</b>\n\n• <b>التاريخ المصري</b>\n\nاكتب سؤالك وسأساعدك!",
                parse_mode=ParseMode.HTML,
            )
            return

        text = "📚 <b>المواد الدراسية المتاحة:</b>\n\n"
        for subj in subjects:
            text += f"• <b>{html.escape(subj.name_ar)}</b>\n"
        text += "\nاكتب سؤالك وسأساعدك!"
        await query.message.reply_text(text, parse_mode=ParseMode.HTML)

    elif data == "btn_help":
        await query.message.reply_text(format_help_message(), parse_mode=ParseMode.HTML)


# ── Message Handler ──────────────────────────────────────────


async def message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle regular text messages with real-time typing and AI RAG processing."""
    if not update.effective_user or not update.message or not update.message.text:
        return

    user = update.effective_user
    question = update.message.text.strip()

    if not question:
        return

    # Handle quick keyboard buttons
    if question in ("📚 المواد المتاحة", "المواد المتاحة", "المواد"):
        await subjects_handler(update, context)
        return
    elif question in ("❓ مساعدة", "مساعدة", "تعليمات"):
        await help_handler(update, context)
        return
    elif question in ("📞 الحجز والتواصل", "الحجز والتواصل", "تواصل معنا", "أرقام التواصل", "ارقام التواصل"):
        await contact_handler(update, context)
        return
    elif question in ("🔄 محادثة جديدة", "محادثة جديدة", "مسح المحادثة"):
        await cancel_handler(update, context)
        return

    logger.info(f"Question from {user.id}: {question[:100]}...")

    # Start background continuous typing indicator
    stop_typing_event = asyncio.Event()
    typing_task = asyncio.create_task(_keep_typing(update.message.chat, stop_typing_event))

    try:
        rag = get_rag_pipeline()
        answer_text = ""

        if not is_standalone_mode():
            try:
                async with async_session_factory() as db:
                    try:
                        student = await _get_or_create_student(db, user)

                        # Check rate limit (Redis if available, else in-memory)
                        try:
                            from app.dependencies import _redis_pool
                            if _redis_pool:
                                rate_limiter = RateLimiter(_redis_pool)
                                await rate_limiter.check_student_limit(student.id)
                            elif not _check_memory_rate_limit(user.id):
                                stop_typing_event.set()
                                await typing_task
                                await update.message.reply_text(format_error_message("rate_limit"))
                                return
                        except Exception as rate_err:
                            if "429" in str(type(rate_err).__name__) or "RateLimit" in str(type(rate_err).__name__):
                                stop_typing_event.set()
                                await typing_task
                                await update.message.reply_text(format_error_message("rate_limit"))
                                return
                            logger.warning(f"Rate limit check failed: {rate_err}")

                        conversation = await _get_or_create_conversation(db, student.id)
                        conv_history = await _load_conversation_history(db, conversation.id)

                        student_msg = Message(
                            conversation_id=conversation.id,
                            role="student",
                            content=question,
                        )
                        db.add(student_msg)

                        response = await rag.answer(
                            question,
                            db,
                            student_id=student.id,
                            conversation_history=conv_history,
                            conversation_summary=conversation.summary,
                        )
                        answer_text = response.answer

                        assistant_msg = Message(
                            conversation_id=conversation.id,
                            role="assistant",
                            content=response.answer,
                            retrieved_chunks=response.retrieved_chunks,
                            citations=response.citations_data,
                            response_time_ms=response.latency_ms,
                            input_tokens=response.input_tokens,
                            output_tokens=response.output_tokens,
                            ai_provider=response.provider,
                            ai_model=response.model,
                            confidence_score=response.confidence,
                        )
                        db.add(assistant_msg)

                        conversation.message_count += 2
                        if not conversation.title:
                            conversation.title = question[:100]

                        student.last_seen_at = datetime.now(timezone.utc)
                        await db.commit()
                    except Exception:
                        try:
                            await db.rollback()
                        except Exception:
                            pass
                        raise
            except Exception as db_err:
                logger.warning(f"Database path unavailable, switching to standalone memory path: {db_err}")
                answer_text = ""

        if not answer_text:
            # Standalone path (no DB required)
            if not _check_memory_rate_limit(user.id):
                stop_typing_event.set()
                await typing_task
                await update.message.reply_text(format_error_message("rate_limit"))
                return

            conv_history = list(_memory_conversations.get(user.id, []))
            response = await rag.answer(
                question,
                None,
                conversation_history=conv_history,
            )
            answer_text = response.answer
            _append_memory_history(user.id, question, answer_text)

        # Stop typing task
        stop_typing_event.set()
        await typing_task

        # Strip any reference/citation blocks and convert Markdown to clean Telegram HTML
        cleaned_answer = strip_reference_blocks(answer_text)
        chunks = split_message(cleaned_answer, max_length=3500)

        for i, chunk in enumerate(chunks):
            is_last = (i == len(chunks) - 1)
            reply_markup = get_answer_inline_keyboard() if is_last else None
            html_chunk = markdown_to_telegram_html(chunk)
            try:
                await update.message.reply_text(
                    html_chunk,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                )
            except Exception as html_err:
                logger.warning(
                    f"HTML formatting failed on chunk {i+1}/{len(chunks)}: {html_err}. Sending plain text."
                )
                await update.message.reply_text(
                    strip_markdown_to_plain(chunk),
                    reply_markup=reply_markup,
                )

    except Exception as e:
        stop_typing_event.set()
        await typing_task
        logger.error(f"Error processing message from {user.id}: {e}")
        await update.message.reply_text(
            format_error_message("general"),
            reply_markup=QUICK_MENU_KEYBOARD,
        )


# ── Helper Functions ─────────────────────────────────────────


async def _get_or_create_student(db: AsyncSession, tg_user) -> Student:
    """Get existing student or create a new one from Telegram user info."""
    result = await db.execute(
        select(Student).where(Student.telegram_user_id == tg_user.id)
    )
    student = result.scalar_one_or_none()

    if student:
        student.username = tg_user.username
        student.first_name = tg_user.first_name or ""
        student.last_name = tg_user.last_name
        student.last_seen_at = datetime.now(timezone.utc)
        return student

    student = Student(
        telegram_user_id=tg_user.id,
        username=tg_user.username,
        first_name=tg_user.first_name or "",
        last_name=tg_user.last_name,
        preferred_language=tg_user.language_code or "ar",
    )
    db.add(student)
    await db.flush()

    logger.info(f"New student registered: {student.display_name} (tg={tg_user.id})")
    return student


async def _get_or_create_conversation(db: AsyncSession, student_id: str) -> Conversation:
    """Get the student's active conversation or create a new one."""
    result = await db.execute(
        select(Conversation)
        .where(
            Conversation.student_id == student_id,
            Conversation.is_active.is_(True),
        )
        .order_by(Conversation.created_at.desc())
        .limit(1)
    )
    conversation = result.scalar_one_or_none()

    if conversation:
        return conversation

    conversation = Conversation(
        student_id=student_id,
        is_active=True,
    )
    db.add(conversation)
    await db.flush()
    return conversation


async def _load_conversation_history(
    db: AsyncSession, conversation_id: str, limit: int = 6
) -> list[dict]:
    """Load recent messages from a conversation for context."""
    result = await db.execute(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.desc())
        .limit(limit)
    )
    messages = result.scalars().all()

    return [
        {
            "role": "user" if msg.role in ("student", MessageRole.STUDENT, "STUDENT") else "assistant",
            "content": msg.content,
        }
        for msg in reversed(messages)
    ]
