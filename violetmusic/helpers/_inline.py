# Licensed under the MIT License.
# Violet Music


import re

from pyrogram import types

from violetmusic import app, config, lang
from violetmusic.core.lang import lang_codes
from violetmusic.helpers._utilities import Utilities

_sans = Utilities.to_sans
_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


class Inline:
    def __init__(self):
        self.ikm = types.InlineKeyboardMarkup
        self.ikb = types.InlineKeyboardButton

    def cancel_dl(self, text) -> types.InlineKeyboardMarkup:
        return self.ikm([[self.ikb(text=_sans(text), callback_data="cancel_dl")]])

    def controls(
        self,
        chat_id: int,
        status: str | None = None,
        timer: str | None = None,
        remove: bool = False,
        autoplay: bool | None = None,
        vidid: str | None = None,
    ) -> types.InlineKeyboardMarkup:
        keyboard = []
        if status:
            keyboard.append(
                [self.ikb(text=_sans(status), callback_data=f"controls status {chat_id}")]
            )
        elif timer:
            keyboard.append(
                [self.ikb(text=_sans(timer), callback_data=f"controls status {chat_id}")]
            )

        if not remove:
            autoplay_label = (
                "Autoplay · On"
                if autoplay is True
                else ("Autoplay · Off" if autoplay is False else "Autoplay")
            )
            keyboard.append(
                [
                    self.ikb(text="▷", callback_data=f"controls resume {chat_id}"),
                    self.ikb(text="II", callback_data=f"controls pause {chat_id}"),
                    self.ikb(text="↻", callback_data=f"controls replay {chat_id}"),
                    self.ikb(text="‣‣I", callback_data=f"controls skip {chat_id}"),
                    self.ikb(text="▢", callback_data=f"controls stop {chat_id}"),
                ]
            )
            keyboard.append(
                [
                    self.ikb(text=_sans(autoplay_label), callback_data=f"controls autoplay {chat_id}"),
                    self.ikb(text=_sans("Favorite"), callback_data=f"controls like {chat_id}"),
                ]
            )
            if vidid and _YT_ID_RE.match(vidid) and config.DOWNLOAD_BOT_USERNAME:
                keyboard.append(
                    [
                        self.ikb(
                            text=_sans("Download"),
                            url=f"https://t.me/{config.DOWNLOAD_BOT_USERNAME}?start=aud_{vidid}",
                        )
                    ]
                )
        return self.ikm(keyboard)

    def help_markup(
        self,
        _lang: dict | None = None,
        back: bool = False,
        from_start: bool = False,
    ) -> types.InlineKeyboardMarkup:
        if back:
            back_cb = "ui help main" if not from_start else "ui help main start"
            rows = [
                [
                    self.ikb(text=_sans("⬅️ 𝖡𝖺𝖼𝗄"), callback_data=back_cb),
                    self.ikb(text=_sans("✖️ 𝖢𝗅𝗈𝗌𝖾"), callback_data="ui close"),
                ]
            ]
        else:
            suffix = " start" if from_start else ""
            rows = [
                [
                    self.ikb(text=_sans("🎵 𝖯𝗅𝖺𝗒𝖻𝖺𝖼𝗄"), callback_data=f"ui help playback{suffix}"),
                    self.ikb(text=_sans("📑 Queue"), callback_data=f"ui help queue{suffix}"),
                ],
                [
                    self.ikb(text=_sans("🛡 𝖠𝖽𝗆𝗂𝗇"), callback_data=f"ui help admin{suffix}"),
                    self.ikb(text=_sans("🎧 𝖠𝗎𝖽𝗂𝗈 & 𝖰𝗎𝖾𝗎𝖾"), callback_data=f"ui help audio{suffix}"),
                ],
            ]
            if from_start:
                rows.append(
                    [
                        self.ikb(text=_sans("⬅️ 𝖡𝖺𝖼𝗄"), callback_data="ui home"),
                        self.ikb(text=_sans("✖️ 𝖢𝗅𝗈𝗌𝖾"), callback_data="ui close"),
                    ]
                )
            else:
                rows.append([self.ikb(text=_sans("✖️ 𝖢𝗅𝗈𝗌𝖾"), callback_data="ui close")])

        return self.ikm(rows)

    def lang_markup(self, _lang: str) -> types.InlineKeyboardMarkup:
        langs = lang.get_languages()

        buttons = [
            self.ikb(
                text=_sans(f"{name} ({code}) {'✔️' if code == _lang else ''}"),
                callback_data=f"lang_change {code}",
            )
            for code, name in langs.items()
        ]
        rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
        return self.ikm(rows)

    def ping_markup(self, text: str) -> types.InlineKeyboardMarkup:
        if config.SUPPORT_CHAT:
            return self.ikm([[self.ikb(text=_sans(text), url=config.SUPPORT_CHAT)]])
        return self.ikm([])

    def play_queued(
        self, chat_id: int, item_id: str, _text: str
    ) -> types.InlineKeyboardMarkup:
        return self.ikm(
            [
                [
                    self.ikb(
                        text=_sans(_text), callback_data=f"controls force {chat_id} {item_id}"
                    )
                ]
            ]
        )

    def queue_markup(
        self, chat_id: int, _text: str, playing: bool
    ) -> types.InlineKeyboardMarkup:
        _action = "pause" if playing else "resume"
        return self.ikm(
            [[self.ikb(text=_sans(_text), callback_data=f"controls {_action} {chat_id} q")]]
        )

    def settings_markup(
        self,
        lang: dict,
        admin_only: bool,
        cmd_delete: bool,
        language: str,
        chat_id: int,
        autoplay: bool = True,
        from_start: bool = False,
    ) -> types.InlineKeyboardMarkup:
        rows = [
            [
                self.ikb(
                    text=_sans(lang["play_mode"] + " ➜"),
                    callback_data="settings",
                ),
                self.ikb(text=_sans(str(admin_only)), callback_data="settings play"),
            ],
            [
                self.ikb(
                    text=_sans(lang["cmd_delete"] + " ➜"),
                    callback_data="settings",
                ),
                self.ikb(text=_sans(str(cmd_delete)), callback_data="settings delete"),
            ],
            [
                self.ikb(
                    text=_sans("✨ Autoplay ➜"),
                    callback_data="settings",
                ),
                self.ikb(
                    text=_sans("ON" if autoplay else "OFF"),
                    callback_data="settings autoplay",
                ),
            ],
            [
                self.ikb(
                    text=_sans(lang["language"] + " ➜"),
                    callback_data="settings",
                ),
                self.ikb(text=_sans(lang_codes[language]), callback_data="language"),
            ],
        ]
        if from_start:
            rows.append([self.ikb(text=_sans("⬅️ Back"), callback_data="ui home")])
        else:
            rows.append([self.ikb(text=_sans("✖️ Close"), callback_data="ui close")])
        return self.ikm(rows)

    def start_key(
        self, lang: dict | None = None, private: bool = False
    ) -> types.InlineKeyboardMarkup:
        rows = [
            [
                self.ikb(
                    text=_sans("➕ 𝖠𝖽𝖽 𝗍𝗈 𝖦𝗋𝗈𝗎𝗉"),
                    url=f"https://t.me/{app.username}?startgroup=true",
                )
            ],
            [
                self.ikb(text=_sans("🎛 𝖢𝗈𝗆𝗆𝖺𝗇𝖽"), callback_data="ui help main start"),
                self.ikb(text=_sans("👤 𝖮𝗐𝗇𝖾𝗋"), url=config.OWNER_URL),
            ],
        ]
        bottom_row = []
        if not private:
            bottom_row.append(
                self.ikb(text=_sans("⚙️ 𝖲𝖾𝗍𝗍𝗂𝗇𝗀𝗌"), callback_data="ui settings")
            )
        if config.SUPPORT_CHAT:
            bottom_row.append(
                self.ikb(text=_sans("💬 𝖲𝗎𝗉𝗉𝗈𝗋𝗍"), url=config.SUPPORT_CHAT)
            )
        if bottom_row:
            rows.append(bottom_row)
        return self.ikm(rows)

    def yt_key(
        self, link: str, vidid: str | None = None
    ) -> types.InlineKeyboardMarkup:
        row = [self.ikb(text=_sans("YouTube"), url=link)]
        if vidid and _YT_ID_RE.match(vidid) and config.DOWNLOAD_BOT_USERNAME:
            row.insert(
                0,
                self.ikb(
                    text=_sans("Download MP3"),
                    url=f"https://t.me/{config.DOWNLOAD_BOT_USERNAME}?start=aud_{vidid}",
                ),
            )
        return self.ikm([row])
