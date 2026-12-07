# Licensed under the MIT License.
# Violet Music


from pyrogram import types

from violetmusic import app, config, lang
from violetmusic.core.lang import lang_codes


class Inline:
    def __init__(self):
        self.ikm = types.InlineKeyboardMarkup
        self.ikb = types.InlineKeyboardButton

    def cancel_dl(self, text) -> types.InlineKeyboardMarkup:
        return self.ikm([[self.ikb(text=text, callback_data="cancel_dl")]])

    def controls(
        self,
        chat_id: int,
        status: str | None = None,
        timer: str | None = None,
        remove: bool = False,
    ) -> types.InlineKeyboardMarkup:
        keyboard = []
        if status:
            keyboard.append(
                [self.ikb(text=status, callback_data=f"controls status {chat_id}")]
            )
        elif timer:
            keyboard.append(
                [self.ikb(text=timer, callback_data=f"controls status {chat_id}")]
            )

        if not remove:
            keyboard.append(
                [
                    self.ikb(text="▷", callback_data=f"controls resume {chat_id}"),
                    self.ikb(text="II", callback_data=f"controls pause {chat_id}"),
                    self.ikb(text="‣‣I", callback_data=f"controls skip {chat_id}"),
                    self.ikb(text="❤️", callback_data=f"controls like {chat_id}"),
                    self.ikb(text="▢", callback_data=f"controls stop {chat_id}"),
                ]
            )
            keyboard.append(
                [
                    self.ikb(text="🔁 Loop", callback_data=f"controls loop {chat_id}"),
                    self.ikb(text="🔀 Shuffle", callback_data=f"controls shuffle {chat_id}"),
                    self.ikb(text="✨ Autoplay", callback_data=f"controls autoplay {chat_id}"),
                    self.ikb(text="📑 Queue", callback_data=f"controls queue {chat_id}"),
                    self.ikb(text="✖️", callback_data=f"controls close {chat_id}"),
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
                    self.ikb(text="⬅️ Back", callback_data=back_cb),
                    self.ikb(text="✖️ Close", callback_data="ui close"),
                ]
            ]
        else:
            suffix = " start" if from_start else ""
            rows = [
                [
                    self.ikb(text="🎵 Playback", callback_data=f"ui help playback{suffix}"),
                    self.ikb(text="📑 Queue", callback_data=f"ui help queue{suffix}"),
                ],
                [
                    self.ikb(text="🛡 Admin", callback_data=f"ui help admin{suffix}"),
                    self.ikb(text="🎧 Audio & Queue", callback_data=f"ui help audio{suffix}"),
                ],
            ]
            if from_start:
                rows.append(
                    [
                        self.ikb(text="⬅️ Back", callback_data="ui home"),
                        self.ikb(text="✖️ Close", callback_data="ui close"),
                    ]
                )
            else:
                rows.append([self.ikb(text="✖️ Close", callback_data="ui close")])

        return self.ikm(rows)

    def lang_markup(self, _lang: str) -> types.InlineKeyboardMarkup:
        langs = lang.get_languages()

        buttons = [
            self.ikb(
                text=f"{name} ({code}) {'✔️' if code == _lang else ''}",
                callback_data=f"lang_change {code}",
            )
            for code, name in langs.items()
        ]
        rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
        return self.ikm(rows)

    def ping_markup(self, text: str) -> types.InlineKeyboardMarkup:
        if config.SUPPORT_CHAT:
            return self.ikm([[self.ikb(text=text, url=config.SUPPORT_CHAT)]])
        return self.ikm([])

    def play_queued(
        self, chat_id: int, item_id: str, _text: str
    ) -> types.InlineKeyboardMarkup:
        return self.ikm(
            [
                [
                    self.ikb(
                        text=_text, callback_data=f"controls force {chat_id} {item_id}"
                    )
                ]
            ]
        )

    def queue_markup(
        self, chat_id: int, _text: str, playing: bool
    ) -> types.InlineKeyboardMarkup:
        _action = "pause" if playing else "resume"
        return self.ikm(
            [[self.ikb(text=_text, callback_data=f"controls {_action} {chat_id} q")]]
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
                    text=lang["play_mode"] + " ➜",
                    callback_data="settings",
                ),
                self.ikb(text=str(admin_only), callback_data="settings play"),
            ],
            [
                self.ikb(
                    text=lang["cmd_delete"] + " ➜",
                    callback_data="settings",
                ),
                self.ikb(text=str(cmd_delete), callback_data="settings delete"),
            ],
            [
                self.ikb(
                    text="✨ Autoplay ➜",
                    callback_data="settings",
                ),
                self.ikb(
                    text="ON" if autoplay else "OFF",
                    callback_data="settings autoplay",
                ),
            ],
            [
                self.ikb(
                    text=lang["language"] + " ➜",
                    callback_data="settings",
                ),
                self.ikb(text=lang_codes[language], callback_data="language"),
            ],
        ]
        if from_start:
            rows.append([self.ikb(text="⬅️ Back", callback_data="ui home")])
        else:
            rows.append([self.ikb(text="✖️ Close", callback_data="ui close")])
        return self.ikm(rows)

    def start_key(
        self, lang: dict | None = None, private: bool = False
    ) -> types.InlineKeyboardMarkup:
        rows = [
            [
                self.ikb(
                    text="➕ Add To Group",
                    url=f"https://t.me/{app.username}?startgroup=true",
                )
            ],
            [
                self.ikb(text="🎛 Commands", callback_data="ui help main start"),
                self.ikb(text="🎧 Audio & Queue", callback_data="ui help audio start"),
            ],
        ]
        bottom_row = []
        if not private:
            bottom_row.append(
                self.ikb(text="⚙️ Settings", callback_data="ui settings")
            )
        if config.SUPPORT_CHAT:
            bottom_row.append(
                self.ikb(text="💬 Support", url=config.SUPPORT_CHAT)
            )
        if bottom_row:
            rows.append(bottom_row)
        return self.ikm(rows)

    def yt_key(self, link: str) -> types.InlineKeyboardMarkup:
        return self.ikm(
            [
                [
                    self.ikb(text="❐", copy_text=link),
                    self.ikb(text="YouTube", url=link),
                ],
            ]
        )
