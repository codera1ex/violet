# Licensed under the MIT License.
# Violet Music


import asyncio
import ipaddress
import re
import socket
import time
from urllib.parse import urlparse

from pyrogram import enums, errors, types

from violetmusic import app


_SANS_REGULAR = (
    "𝖠𝖡𝖢𝖣𝖤𝖥𝖦𝖧𝖨𝖩𝖪𝖫𝖬𝖭𝖮𝖯𝖰𝖱𝖲𝖳𝖴𝖵𝖶𝖷𝖸𝖹"
    "𝖺𝖻𝖼𝖽𝖾𝖿𝗀𝗁𝗂𝗃𝗄𝗅𝗆𝗇𝗈𝗉𝗊𝗋𝗌𝗍𝗎𝗏𝗐𝗑𝗒𝗓"
)
_SANS_TRANS = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    "𝗔𝗕𝗖𝗗𝗘𝗙𝗚𝗛𝗜𝗝𝗞𝗟𝗠𝗡𝗢𝗣𝗤𝗥𝗦𝗧𝗨𝗩𝗪𝗫𝗬𝗭"
    "𝗮𝗯𝗰𝗱𝗲𝗳𝗴𝗵𝗶𝗷𝗸𝗹𝗺𝗻𝗼𝗽𝗾𝗿𝘀𝘁𝘂𝘃𝘄𝘅𝘆𝘇",
    _SANS_REGULAR * 2,
)


class Utilities:
    def __init__(self):
        self._chat_locks: dict[int, asyncio.Lock] = {}
        self._chat_lock_last_used: dict[int, float] = {}

    @staticmethod
    def to_sans(text: str) -> str:
        return (text or "").translate(_SANS_TRANS)

    def get_chat_lock(self, chat_id: int) -> asyncio.Lock:
        lock = self._chat_locks.get(chat_id)
        if lock is None:
            lock = asyncio.Lock()
            self._chat_locks[chat_id] = lock
        self._chat_lock_last_used[chat_id] = time.monotonic()
        return lock

    def prune_chat_locks(
        self,
        active_chat_ids: set[int] | None = None,
        max_idle_seconds: float = 900.0,
        max_locks: int = 512,
    ) -> int:
        now = time.monotonic()
        active = active_chat_ids or set()
        removed = 0

        for cid in list(self._chat_locks):
            if cid in active:
                continue
            lock = self._chat_locks[cid]
            if lock.locked():
                continue
            last_used = self._chat_lock_last_used.get(cid, 0.0)
            if (now - last_used) >= max_idle_seconds:
                self._chat_locks.pop(cid, None)
                self._chat_lock_last_used.pop(cid, None)
                removed += 1

        if len(self._chat_locks) > max_locks:
            evictable = [
                (self._chat_lock_last_used.get(cid, 0.0), cid)
                for cid, lock in self._chat_locks.items()
                if cid not in active and not lock.locked()
            ]
            evictable.sort()
            for _, cid in evictable:
                if len(self._chat_locks) <= max_locks:
                    break
                self._chat_locks.pop(cid, None)
                self._chat_lock_last_used.pop(cid, None)
                removed += 1

        return removed

    def validate_external_url(self, url: str) -> bool:
        if not url or not isinstance(url, str):
            return False
        try:
            parsed = urlparse(url.strip())
        except Exception:
            return False
        if parsed.scheme.lower() not in ("http", "https"):
            return False
        hostname = parsed.hostname
        if not hostname:
            return False
        lower_host = hostname.lower().rstrip(".")
        if lower_host == "localhost" or lower_host.endswith((".local", ".internal")):
            return False

        def _is_blocked_ip(ip_str: str) -> bool:
            try:
                ip = ipaddress.ip_address(ip_str.split("%")[0])
            except ValueError:
                return True
            return (
                ip.is_private
                or ip.is_loopback
                or ip.is_link_local
                or ip.is_multicast
                or ip.is_reserved
                or ip.is_unspecified
            )

        try:
            ipaddress.ip_address(lower_host.split("%")[0])
            return not _is_blocked_ip(lower_host)
        except ValueError:
            pass

        try:
            infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
        except OSError:
            return False
        if not infos:
            return False
        for info in infos:
            ip_addr = info[4][0]
            if _is_blocked_ip(ip_addr):
                return False
        return True

    def format_eta(self, seconds: int) -> str:
        if seconds < 60:
            return f"{seconds}s"
        elif seconds < 3600:
            return f"{seconds // 60}:{seconds % 60:02d} min"
        else:
            h = seconds // 3600
            m = (seconds % 3600) // 60
            s = seconds % 60
            return f"{h}:{m:02d}:{s:02d} h"

    def format_size(self, bytes: int) -> str:
        if bytes >= 1024**3:
            return f"{bytes / 1024 ** 3:.2f} GB"
        elif bytes >= 1024**2:
            return f"{bytes / 1024 ** 2:.2f} MB"
        else:
            return f"{bytes / 1024:.2f} KB"

    def to_seconds(self, time: str) -> int:
        parts = [int(p) for p in time.strip().split(":")]
        return sum(value * 60**i for i, value in enumerate(reversed(parts)))


    def get_url(self, message_1: types.Message) -> str | None:
        link = None
        messages = [message_1]

        if message_1.reply_to_message:
            messages.append(message_1.reply_to_message)

        for message in messages:
            entities = message.entities or message.caption_entities or []

            for entity in entities:
                if entity.type == enums.MessageEntityType.TEXT_LINK:
                    link = entity.url
                    break
                elif entity.type == enums.MessageEntityType.URL:
                    text = message.text or message.caption
                    if not text:
                        continue
                    link = text[entity.offset: entity.offset + entity.length]
                    break

        if link:
            return link.split("&si")[0].split("?si")[0]
        return None


    async def extract_user(self, msg: types.Message) -> types.User | None:
        if msg.reply_to_message:
            return msg.reply_to_message.from_user

        if msg.entities:
            for e in msg.entities:
                if e.type == enums.MessageEntityType.TEXT_MENTION:
                    return e.user

        if msg.text:
            try:
                if m := re.search(r"@(\w{5,32})", msg.text):
                    return await app.get_users(m.group(0))
                if m := re.search(r"\b\d{6,15}\b", msg.text):
                    return await app.get_users(int(m.group(0)))
            except Exception:
                pass

        return None


    async def play_log(
        self,
        m: types.Message,
        link: str,
        title: str,
        duration: str,
    ) -> None:
        if m.chat.id == app.logger:
            return
        _text = m.lang["play_log"].format(
            app.name,
            m.chat.id,
            m.chat.title,
            m.from_user.id,
            m.from_user.mention,
            link,
            title,
            duration,
        )
        await app.send_message(chat_id=app.logger, text=_text)

    async def send_log(self, m: types.Message, chat: bool = False) -> None:
        if chat:
            user = m.from_user
            return await app.send_message(
                chat_id=app.logger,
                text=m.lang["log_chat"].format(
                    m.chat.id,
                    m.chat.title,
                    user.id if user else 0,
                    user.mention if user else "Anonymous",
                ),
            )

        await app.send_message(
            chat_id=app.logger,
            text=m.lang["log_user"].format(
                m.from_user.id,
                f"@{m.from_user.username}",
                m.from_user.mention,
            ),
        )

    async def safe_answer_callback(
        self,
        query: types.CallbackQuery,
        text: str | None = None,
        show_alert: bool = False,
        **kwargs,
    ) -> None:
        for attempt in range(2):
            try:
                await query.answer(text=text, show_alert=show_alert, **kwargs)
                return
            except errors.FloodWait as fw:
                if attempt == 0:
                    await asyncio.sleep(fw.value + 1)
                    continue
                return
            except (errors.QueryIdInvalid, errors.MessageIdInvalid):
                return
            except Exception:
                return

    async def safe_edit_message(
        self,
        message: types.Message,
        text: str,
        reply_markup: types.InlineKeyboardMarkup | None = None,
        **kwargs,
    ) -> types.Message | None:
        is_media = bool(
            getattr(message, "photo", None)
            or getattr(message, "video", None)
            or getattr(message, "animation", None)
            or getattr(message, "document", None)
            or getattr(message, "audio", None)
        )
        for attempt in range(2):
            try:
                if is_media:
                    return await message.edit_caption(
                        caption=text, reply_markup=reply_markup, **kwargs
                    )
                return await message.edit_text(
                    text, reply_markup=reply_markup, **kwargs
                )
            except errors.FloodWait as fw:
                if attempt == 0:
                    await asyncio.sleep(fw.value + 1)
                    continue
                return None
            except (
                errors.MessageNotModified,
                errors.MessageIdInvalid,
                errors.ChannelPrivate,
                errors.ChatWriteForbidden,
            ):
                return None
            except Exception:
                return None
        return None

    async def safe_edit_reply_markup(
        self,
        chat_id: int,
        message_id: int,
        reply_markup: types.InlineKeyboardMarkup | None = None,
    ) -> None:
        for attempt in range(2):
            try:
                await app.edit_message_reply_markup(
                    chat_id=chat_id,
                    message_id=message_id,
                    reply_markup=reply_markup,
                )
                return
            except errors.FloodWait as fw:
                if attempt == 0:
                    await asyncio.sleep(fw.value + 1)
                    continue
                return
            except (
                errors.MessageNotModified,
                errors.MessageIdInvalid,
                errors.ChannelPrivate,
                errors.ChatWriteForbidden,
            ):
                return
            except Exception:
                return

    async def safe_send(
        self,
        chat_id: int,
        text: str,
        **kwargs,
    ) -> types.Message | None:
        for attempt in range(2):
            try:
                return await app.send_message(chat_id=chat_id, text=text, **kwargs)
            except errors.FloodWait as fw:
                if attempt == 0:
                    await asyncio.sleep(fw.value + 1)
                    continue
                return None
            except (
                errors.ChannelPrivate,
                errors.ChatWriteForbidden,
                errors.UserIsBlocked,
                errors.PeerIdInvalid,
            ):
                return None
            except Exception:
                return None
        return None
