"""Личное одобрение новостей: кандидаты приходят владельцу в Telegram,
публикация в канал — по кнопке или команде «публикуй»."""
import html
import io
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
from aiogram import Bot
from aiogram.types import (
    BufferedInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)

from config import Config
from image_generator import ImageGenerator
from news_parser import NewsItem, PostedStore
from telegram_poster import TelegramPoster
from text_hook import HookWriter
from editorial import History, similar
from PIL import Image, ImageDraw

logger = logging.getLogger(__name__)

PUBLISH_PREFIXES = ("публику", "опубли", "запост", "пост", "publish")
SKIP_PREFIXES = ("пропусти", "скип", "skip", "мимо", "нет")

HELP_TEXT = (
    "Бот на связи ✅\n\n"
    "Буду присылать сюда свежие новости для канала. "
    "Под каждой — кнопки:\n"
    "✅ Опубликовать — пост уйдёт в канал\n"
    "⏭ Пропустить — уберу из очереди\n\n"
    "Можно и словами: «опубликовать» или «публикуй» (все из очереди), "
    "«опубликовать 2» (конкретная), «пропустить 1».\n\n"
    "Реакция — до ~15 минут (я проверяю ленты и твои команды по расписанию)."
)


def load_json_file(path: str, default: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json_file(path: str, data: Any) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def parse_command(text: str) -> Tuple[Optional[str], Optional[int]]:
    """Разбор команды владельца: действие ищется в любом месте фразы.
    «опубликовать», «давай опубликуем 3», «Пропустить 1!» — всё понимается.
    Возвращает (действие, номер|None)."""
    t = (text or "").strip().lower()
    if not t:
        return None, None
    if t.startswith("/start"):
        return "start", None
    words = [w for w in re.split(r"[\s,!?]+", t) if w]
    if not words:
        return None, None
    digits = re.search(r"\d+", t)
    num = int(digits.group()) if digits else None
    # «не публикуй» — отказ от действия, но «не нравится, пропусти 2» — команда
    if len(words) > 1 and words[0] == "не" and any(
        words[1].startswith(p) for p in PUBLISH_PREFIXES + SKIP_PREFIXES
    ):
        return None, None
    for w in words:
        if any(w.startswith(p) for p in PUBLISH_PREFIXES):
            return "publish", num
    for w in words:
        if any(w.startswith(p) for p in SKIP_PREFIXES):
            return "skip", num
    return None, None


class PendingStore:
    """Новости, отправленные владельцу и ожидающие решения."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.items: List[dict] = load_json_file(path, [])

    def save(self) -> None:
        save_json_file(self.path, self.items)

    def hashes(self) -> set:
        return {i["hash"] for i in self.items}

    def add(self, item: dict) -> None:
        self.items.append(item)

    def remove(self, id8: str) -> None:
        self.items = [i for i in self.items if i["id8"] != id8]

    def find(self, id8: str) -> Optional[dict]:
        return next((i for i in self.items if i["id8"] == id8), None)


def candidate_caption(title: str, summary: str, link: str, num: int, suffix: str = "") -> str:
    """Подпись к карточке кандидата в личке владельца."""
    summary = summary or title
    if len(summary) > 280:
        summary = summary[:277] + "…"
    return (
        f"<b>Новость №{num}</b>\n\n"
        f"<b>{html.escape(title)}</b>\n\n"
        f"{html.escape(summary)}\n\n"
        f"{html.escape(link)}"
        f"{suffix}"
    )


def _keyboard(id8: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Опубликовать", callback_data=f"pub:{id8}"),
        InlineKeyboardButton(text="⏭ Пропустить", callback_data=f"skip:{id8}"),
    ]])


def _empty_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[])


async def _edit_card(
    bot: Bot, item: dict, suffix: str
) -> None:
    """Пометить карточку кандидата решением и убрать кнопки."""
    caption = candidate_caption(
        item["title"], item["summary"], item["link"], item["num"], suffix
    )
    try:
        if item.get("kind") == "photo":
            await bot.edit_message_caption(
                chat_id=item["chat_id"],
                message_id=item["msg_id"],
                caption=caption,
                parse_mode="HTML",
                reply_markup=_empty_keyboard(),
            )
        else:
            await bot.edit_message_text(
                chat_id=item["chat_id"],
                message_id=item["msg_id"],
                text=caption,
                parse_mode="HTML",
                reply_markup=_empty_keyboard(),
            )
    except Exception as exc:
        logger.warning("Не удалось обновить карточку кандидата: %s", exc)


def brand_background() -> bytes:
    """Original, reusable graphic. The approved watermark is applied by TelegramPoster."""
    im=Image.new("RGB",(1200,675),(24,34,40))
    draw=ImageDraw.Draw(im)
    for x in range(1200):
        k=x/1199
        draw.line((x,0,x,675),fill=(int(28-10*k),int(40+18*k),int(48+1*k)))
    for n in range(6):
        draw.rounded_rectangle((62+n*32,60+n*25,790+n*32,430+n*25),radius=45,outline=(45+n*7,82+n*8,72+n*5),width=2)
    draw.ellipse((935,75,1085,225),outline=(72,187,120),width=5)
    draw.line((1065,205,1140,280),fill=(72,187,120),width=8)
    out=io.BytesIO()
    im.save(out,format="JPEG",quality=92)
    return out.getvalue()


async def publish_pending_item(session, config, item, generator, poster, history):
    """Публикация одобренной новости; лимиты в часовом поясе Новосибирска."""
    entry={"title":item.get("original_title",item["title"]),"link":item["link"],"source":item.get("source")}
    if not history.allowed(item,config.MAX_POSTS_PER_DAY,config.MAX_POSTS_PER_SOURCE):
        logger.info("Дневной лимит: %s",item["title"]); return False
    if any(r["status"]=="published" and similar(r,entry) for r in history.records):
        logger.warning("Повторная публикация отклонена: %s",item["title"]); return False
    # Newly selected cards have editor text already generated in the same LLM batch.
    body=item.get("editorial_body") or "Подробнее — по ссылке на материал."
    title=item.get("editorial_title") or item["title"]
    if not re.search(r"[А-Яа-яЁё]",title):
        logger.warning("Нет русского заголовка; публикация отменена"); return False
    image_bytes=brand_background()
    # Publisher images require an explicit permitted mode AND source permission.
    if config.IMAGE_MODE=="rss" and item.get("image_allowed") and item.get("image_url"):
        try:
            image_bytes=await ImageGenerator.download_image(session,item["image_url"]) or image_bytes
            with Image.open(io.BytesIO(image_bytes)) as im: im.verify()
        except Exception:
            image_bytes=brand_background()
    ok=await poster.post(title,body,item["link"],image_bytes)
    if ok: history.remember(entry,"published")
    return ok


async def _handle_callback(
    bot: Bot,
    cb,
    config: Config,
    session: aiohttp.ClientSession,
    pending: PendingStore,
    posted: PostedStore,
    generator: ImageGenerator,
    poster: TelegramPoster,
    owner: Optional[dict],
    history: History,
) -> None:
    if not owner or (cb.from_user and cb.from_user.id != owner.get("id")):
        return
    action, _, id8 = (cb.data or "").partition(":")
    item = pending.find(id8) if id8 else None
    if item is None:
        await bot.answer_callback_query(callback_query_id=cb.id, text="Уже решено ранее")
        return

    if action == "pub":
        ok = await publish_pending_item(session, config, item, generator, poster, history)
        if ok:
            posted.mark_posted(item["hash"])
            posted.save()
            pending.remove(id8)
            pending.save()
            await _edit_card(bot, item, "\n\n✅ <b>Опубликовано в канал</b>")
            await bot.answer_callback_query(callback_query_id=cb.id, text="Готово — пост в канале")
            logger.info("Опубликовано по кнопке: %s", item["title"])
        else:
            await bot.answer_callback_query(
                callback_query_id=cb.id, text="Не опубликовано: лимит, дубликат или ошибка отправки. Проверь журнал."
            )
    elif action == "skip":
        history.remember(item,"skipped")
        pending.remove(id8)
        pending.save()
        await _edit_card(bot, item, "\n\n⏭ <b>Пропущено</b>")
        await bot.answer_callback_query(callback_query_id=cb.id, text="Пропустил")


async def _handle_message(
    bot: Bot,
    msg,
    config: Config,
    session: aiohttp.ClientSession,
    pending: PendingStore,
    posted: PostedStore,
    generator: ImageGenerator,
    poster: TelegramPoster,
    owner: Optional[dict],
    owner_path: str,
    history: History,
) -> None:
    user_id = msg.from_user.id if msg.from_user else None
    if user_id is None or msg.chat.type != "private":
        return
    action, num = parse_command(msg.text or "")
    chat_id = msg.chat.id

    if action == "start":
        if owner is None:
            save_json_file(
                owner_path,
                {"id": user_id, "first_name": msg.from_user.first_name},
            )
            logger.info("Зарегистрирован владелец: id=%s", user_id)
        await bot.send_message(chat_id=chat_id, text=HELP_TEXT)
        return

    if owner is None or user_id != owner.get("id"):
        return

    if action == "publish":
        targets = (
            list(pending.items)
            if num is None
            else [item for item in pending.items if item.get("num")==num]
        )
        if not targets:
            await bot.send_message(
                chat_id=chat_id, text="Нет новостей в ожидании решения."
            )
            return
        ok_count = 0
        for item in list(targets):
            if await publish_pending_item(session, config, item, generator, poster, history):
                posted.mark_posted(item["hash"])
                posted.save()
                pending.remove(item["id8"])
                pending.save()
                await _edit_card(bot, item, "\n\n✅ <b>Опубликовано в канал</b>")
                ok_count += 1
        fail = len(targets) - ok_count
        reply = f"✅ Опубликовано: {ok_count}"
        if fail:
            reply += f", не удалось: {fail} (остались в очереди)"
        await bot.send_message(chat_id=chat_id, text=reply)

    elif action == "skip":
        targets = (
            list(pending.items)
            if num is None
            else [item for item in pending.items if item.get("num")==num]
        )
        for item in targets:
            history.remember(item,"skipped")
            pending.remove(item["id8"])
            pending.save()
            await _edit_card(bot, item, "\n\n⏭ <b>Пропущено</b>")
        await bot.send_message(chat_id=chat_id, text=f"⏭ Пропущено: {len(targets)}")
    else:
        await bot.send_message(
            chat_id=chat_id,
            text="Не понял команду. Жми кнопки под новостью или пиши "
            "«опубликовать» / «опубликовать 2» / «пропустить 1».",
        )


async def process_updates(
    bot: Bot,
    session: aiohttp.ClientSession,
    config: Config,
    pending: PendingStore,
    posted: PostedStore,
    generator: ImageGenerator,
    poster: TelegramPoster,
    owner_path: str,
    history: History,
) -> None:
    """Забирает накопившиеся действия владельца (кнопки, команды) и выполняет их."""
    state_dir = os.path.dirname(config.PENDING_JSON_PATH)
    offset_path = os.path.join(state_dir, "updates_offset.json")
    offset = int(load_json_file(offset_path, {"offset": 0})["offset"])
    owner = load_json_file(owner_path, None)

    try:
        updates = await bot.get_updates(offset=offset, timeout=0)
    except Exception as exc:
        logger.error("Не удалось получить обновления Telegram: %s", type(exc).__name__)
        raise
    if not updates:
        return

    for upd in updates:
        offset = max(offset, upd.update_id + 1)
        try:
            if upd.callback_query:
                await _handle_callback(
                    bot, upd.callback_query, config, session,
                    pending, posted, generator, poster, owner, history,
                )
            elif upd.message and upd.message.text:
                await _handle_message(
                    bot, upd.message, config, session,
                    pending, posted, generator, poster, owner, owner_path, history,
                )
        except Exception as exc:
            logger.error("Ошибка обработки действия владельца: %s", type(exc).__name__)

    save_json_file(offset_path, {"offset": offset})


async def expire_pending(bot: Bot, pending: PendingStore, config: Config, history: History) -> None:
    """Убирает из очереди кандидатов, по которым владелец так и не решил."""
    now = datetime.now(timezone.utc)
    keep: List[dict] = []
    expired = 0
    for item in pending.items:
        try:
            sent_at = datetime.fromisoformat(item["sent_at"])
            if now - sent_at > timedelta(hours=config.PENDING_TTL_HOURS):
                await _edit_card(bot, item, "\n\n⌫ <i>Устарело, удалено из очереди</i>")
                history.remember(item,"expired")
                expired += 1
                continue
        except Exception:
            pass
        keep.append(item)
    if expired:
        pending.items = keep
        pending.save()
        logger.info("Из очереди убрано устаревших кандидатов: %d", expired)


async def send_candidates(
    bot: Bot,
    session: aiohttp.ClientSession,
    config: Config,
    pending: PendingStore,
    batch: List[NewsItem],
    owner: dict,
) -> int:
    """Рассылает новые кандидаты владельцу в личку с кнопками решения."""
    sent = 0
    existing_nums = [i.get("num", 0) for i in pending.items]
    next_num = max(existing_nums, default=0)
    for item in batch:
        next_num += 1
        num = next_num
        entry = {
            "id8": item.news_hash[:8],
            "hash": item.news_hash,
            "title": getattr(item,"editorial_title",item.title),
            "original_title": item.title,
            "editorial_title": getattr(item,"editorial_title",item.title),
            "editorial_body": getattr(item,"editorial_body","Подробнее — по ссылке на материал."),
            "source": item.source,
            "score": item.score,
            "image_allowed": item.image_allowed,
            "link": item.link,
            "summary": getattr(item,"editorial_body","Подробнее — по ссылке на материал."),
            "image_url": item.image_url,
            "chat_id": owner["id"],
            "num": num,
            "kind": "text",
            "msg_id": 0,
            "sent_at": datetime.now(timezone.utc).isoformat(),
        }
        caption = candidate_caption(entry["title"], entry["summary"], item.link, num, f"\n\nИсточник: {html.escape(item.source)} · Оценка: {item.score}/100")
        photo_bytes = None
        try:
            if photo_bytes:
                m = await bot.send_photo(
                    chat_id=owner["id"],
                    photo=BufferedInputFile(photo_bytes, "news.jpg"),
                    caption=caption,
                    parse_mode="HTML",
                    reply_markup=_keyboard(entry["id8"]),
                )
                entry["kind"] = "photo"
            else:
                m = await bot.send_message(
                    chat_id=owner["id"],
                    text=caption,
                    parse_mode="HTML",
                    reply_markup=_keyboard(entry["id8"]),
                )
            entry["msg_id"] = m.message_id
            pending.add(entry)
            pending.save()
            sent += 1
            logger.info("Кандидат отправлен владельцу (№%d): %s", num, item.title)
        except Exception as exc:
            logger.error("Не удалось отправить кандидата: %s", exc)
    return sent
