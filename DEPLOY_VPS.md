# VPS Deployment Guide (Ubuntu / Debian)

## 1. Install System Dependencies

```bash
sudo apt-get update && sudo apt-get upgrade -y
sudo apt-get install -y python3 python3-venv python3-pip ffmpeg git curl unzip
```

(Optional, for `yt-dlp` JS extraction support):

```bash
curl -fsSL https://deno.land/install.sh | sh
```

## 2. Clone & Set Up Virtual Environment

```bash
sudo mkdir -p /opt/violetmusic
sudo chown "$USER":"$USER" /opt/violetmusic
git clone <YOUR_REPO_URL> /opt/violetmusic
cd /opt/violetmusic

python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

## 3. Configure `.env`

```bash
cp sample.env /opt/violetmusic/.env
nano /opt/violetmusic/.env
```

Fill in `API_ID`, `API_HASH`, `BOT_TOKEN`, `LOGGER_ID`, `MONGO_URL`, `OWNER_ID`, and `SESSION`.

## 4. Install & Start Systemd Service

```bash
sudo cp /opt/violetmusic/deploy/violetmusic.service /etc/systemd/system/violetmusic.service
sudo systemctl daemon-reload
sudo systemctl enable violetmusic
sudo systemctl start violetmusic
```

## 5. Check Status & Logs

```bash
sudo systemctl status violetmusic
sudo journalctl -u violetmusic -f
```
