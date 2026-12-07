<h1 align="center">🎵 Violet Music 🎵</h1>

<h2 align="center">Low-Lag Telegram Voice Chat Music Player</h2>

---

### 🌟 Features

- 🎵 **Fast Audio & Video Playback:** Optimized `yt-dlp` extraction, 7-day persistent Opus audio caching, and `lookahead=2` background prefetching.
- 📃 **Queue Controls:** `/play`, `/vplay`, `/queue`, `/shuffle`, `/clear`, `/jump <pos>`, `/seek`, `/loop`.
- 🔒 **Production Reliability:** Per-chat async locking, `FloodWait`-safe UI callbacks, SSRF-validated external URLs, 120s empty/idle VC auto-leave, and graceful shutdown.
- 🌍 **Multilingual Support:** 13 built-in locales.

---

### 🔧 Quick Setup

#### Prerequisites

- Python 3.10+
- `deno` & `ffmpeg` installed on `PATH`
- MongoDB connection URI (`MONGO_URL`)
- Variables configured in `.env` (see `sample.env`)

```bash
cp sample.env .env
# Edit .env with API_ID, API_HASH, BOT_TOKEN, MONGO_URL, LOGGER_ID, OWNER_ID, SESSION
pip3 install -U -r requirements.txt
bash start
```

For production VPS systemd deployment, see [DEPLOY_VPS.md](DEPLOY_VPS.md).

---

### 🛠 Commands & Usage

| Command | Description |
|---|---|
| `/play <song/url>` | Play or queue audio in Voice Chat |
| `/vplay <song/url>` | Play or queue video in Voice Chat |
| `/pause` / `/resume` | Pause or resume playback |
| `/skip` / `/stop` | Skip current track or stop & clear queue |
| `/queue` | Show current track and upcoming queue |
| `/shuffle` / `/clear` | Shuffle or clear upcoming tracks |
| `/jump <pos>` | Jump directly to queue position |
| `/seek <sec>` / `/loop <n>` | Seek or loop current track |

Use `/help` in private chat with the bot for the full command menu.

---

### 📜 License

This project is licensed under the MIT License. See [LICENSE](LICENSE) for details.
