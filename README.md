# Telegram Media Forward Bot

This bot watches messages in Telegram groups and private chat, downloads media from supported links, and sends the result back to the same chat.

## What it does

- Accepts a message that contains a direct media link.
- Accepts TikTok post links, including posts with multiple images or multiple videos.
- Accepts Instagram post and reel links when `yt-dlp` can extract them.
- Accepts X/Twitter post links, including posts with multiple images or videos when available.
- Detects whether the link is an image or video.
- Sends the media back to the same group where the link was posted.
- Sends the media back to you when you message the bot directly in private chat.
- Sends multiple TikTok items as one Telegram media group when possible.
- Supports `/sticker` when you reply to an image or video.
- Supports `/gif` when you reply to an image or video.
- Supports `/copy` when you reply to a sticker, copying it into your own sticker pack.
- Includes the sender name and original link in the caption.

## Setup

1. Create a bot with `@BotFather` and copy the bot token.
2. Add the bot to your target group.
3. If the bot needs to post in the group, make it an admin.
4. Copy `.env.example` to `.env` and fill in `BOT_TOKEN`

## What is chat ID

`Chat ID` is the Telegram ID of a Telegram group or private chat.

- A group chat ID usually looks like `-1001234567890`
- A private chat ID is usually just a positive number
- Add the bot to the group, then send `/chatid` in that group
- The bot will reply with the exact chat ID for that group

You do not need to put the chat ID in `.env` anymore. The bot now uses the current group automatically.

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip3 install -r requirements.txt
python3 bot.py
```

## Deploy On Railway

1. Push this repo to GitHub.
2. In Railway, create a new project and choose `Deploy from GitHub repo`.
3. Select this repository: `4imaN/telegrambot`
4. In the Railway service variables, add:
   - `BOT_TOKEN=your_bot_token_here`
5. Deploy the service.

This project includes `railway.json`, so Railway will start the bot with:

```bash
python3 bot.py
```

Notes:

- This bot is a worker-style service. It does not need an HTTP port.
- Do not upload your local `.env` file to GitHub. Put the token in Railway Variables instead.

## Usage

- Send the bot a message with a direct file URL like:
  - `https://example.com/photo.jpg`
  - `https://example.com/video.mp4`
- Or send a TikTok post URL like:
  - `https://www.tiktok.com/@name/video/123456789`
- Or send an Instagram reel/post URL like:
  - `https://www.instagram.com/reel/ABC123/`
- Or send an X/Twitter post URL like:
  - `https://x.com/user/status/123456789`
- In a group, the bot will post it back into that same group.
- In private chat, the bot will send it back directly to you.
- Reply to an image or video with `/sticker` to make a sticker.
- Reply to an image or video with `/gif` to make a GIF.
- Reply to a sticker with `/copy` to copy it into your own sticker pack.

## Limits

- Normal links must point directly to an image or video file.
- The bot currently rejects files larger than about 45 MB.
- Instagram, TikTok, and X/Twitter support depend on `yt-dlp` being installed from `requirements.txt`.
- Telegram media groups are limited, so very large extracted galleries are capped to the first 10 items.
- `/gif` is capped to a short clip so conversion stays within normal Telegram animation limits.
- `/sticker` creates a static 512x512 WebP sticker. For videos, it uses the first frame as the sticker image.
