# Telegram Media Forward Bot

This bot watches messages in Telegram groups and private chat, downloads media from supported links, and sends the result back to the same chat.

## What it does

- Accepts a message that contains a direct media link.
- Accepts individual YouTube videos and Shorts links (not channels, playlists or live streams).
- Accepts TikTok post links, including posts with multiple images or multiple videos.
- Accepts Instagram post and reel links when `yt-dlp` can extract them.
- Accepts X/Twitter post links, including posts with multiple images or videos when available.
- Detects whether the link is an image or video.
- Sends the media back to the same group where the link was posted.
- Sends the media back to you when you message the bot directly in private chat.
- Sends multiple TikTok items as one Telegram media group when possible.
- Supports `/sticker` for photos, videos, GIFs, and static/video stickers; videos become animated WEBM stickers.
- Supports `/gif` when you reply to an image or video.
- Supports `/steal` (or `/copy`) to copy a sticker into your own pack, plus `/pack` and `/delsticker` to manage your packs.
- Uses post text for X video/photo captions; other media includes the sender name and original link.
- Supports Reddit videos, images and galleries when Reddit permits server access.
- Translates replied text and captions with `/translate` (English) or `/translate am` (Amharic).

## Setup

1. Create a bot with `@BotFather` and copy the bot token.
2. Add the bot to your target group.
3. Allow the bot to send media and disable Privacy Mode in BotFather so it can receive ordinary group messages. Re-add it to existing groups after changing Privacy Mode.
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
- YouTube, Instagram, TikTok, and X/Twitter support depend on `yt-dlp` from `requirements.txt`; YouTube also needs Deno and FFmpeg.
- Telegram media groups are limited, so very large extracted galleries are capped to the first 10 items.
- `/gif` is capped to a short clip so conversion stays within normal Telegram animation limits.
- `/sticker` creates a static WebP from images or a silent VP9 WEBM video sticker (up to 3 seconds and 256 KB) from video/GIF input.

## Contabo deployment

The updated bot supports individual YouTube videos and Shorts, Instagram, TikTok,
X/Twitter and direct media URLs. YouTube channel/playlist URLs and live streams
are rejected. Downloads prefer up to 720p, are limited to 45 MB per item,
20 minutes of video duration, 10 gallery items and 180 seconds per job.
Two isolated download workers may run at once; extra requests receive a busy reply.
Platform authentication, regional restrictions and datacenter IP blocks can still
prevent a download. An optional `COOKIES_FILE` environment variable can point to a
private Netscape-format cookies file; never commit cookies or the bot token.

Server prerequisites: Python 3.12+, FFmpeg, Deno on PATH, and dependencies from
`requirements.txt`. The deployed versions are recorded in `requirements.lock`.

- App: `/opt/telegrambot`
- Token: `/etc/telegrambot/bot.env`, root-only (systemd injects it)
- Service: `telegrambot.service`, runs as the `telegrambot` system user
- Persistent state: `/var/lib/telegrambot`
- No inbound HTTP port is required; Telegram uses long polling.

```bash
ssh contabo 'systemctl status telegrambot --no-pager'
ssh contabo 'systemctl restart telegrambot'
ssh contabo 'journalctl -u telegrambot -n 40 --no-pager'
```

The service starts on boot, restarts on failure, limits resource usage, isolates
temporary files and blocks connections to private/link-local networks (except the
local DNS stub). Source files are root-owned and read-only to the bot. HTTP request
URLs and raw extractor errors are deliberately excluded from logs.

In groups, disable Privacy Mode using BotFather or make the bot an administrator
if it must detect ordinary messages. Only run one polling instance per bot token.

Run all tests with `python -m unittest discover -v`.

### YouTube sign-in limitation on this VPS

A live YouTube check on Contabo returned “Sign in to confirm you’re not a bot.”
YouTube link handling and the required runtimes are installed, but this server
currently needs authenticated cookies before YouTube downloads can work.
Do not paste cookies in chat or commit them. If you choose to configure them,
place a dedicated account’s Netscape cookie file at
`/var/lib/telegrambot/youtube-cookies.txt`, owned by `telegrambot` with mode `600`.
Add `YOUTUBE_COOKIES_FILE=/var/lib/telegrambot/youtube-cookies.txt` to the root-only
`/etc/telegrambot/bot.env` and restart the service. Cookies can expire and do not
guarantee that YouTube will permit downloads from the VPS.


## GIF and sticker commands

Reply to an uploaded video, photo, animation or static/video sticker:

| Command | Result |
| --- | --- |
| `/gif` | Loop the first 6 seconds as an actual GIF |
| `/gif 5 3` | A 3-second GIF starting at second 5 |
| `/sticker` | Static sticker from a photo; moving sticker from video/GIF |
| `/steal` | Copy the replied-to sticker into your own bot-created pack |
| `/steal 😎` | Copy with a chosen emoji |
| `/copy` | Alias for `/steal` |
| `/pack` or `/packs` | Links to your static, video and animated packs |
| `/delsticker` | Remove a replied-to sticker from your own bot-created pack |
| `/help` | Show command instructions |

Send `/start` to the bot privately before creating a pack in a group. Packs are
owned by your Telegram account and are separate by sticker format. To save a
newly generated sticker, reply to the resulting sticker with `/steal`. To remove
one, send it from your pack and reply with `/delsticker`; stickers in other users'
packs are rejected. Existing packs created outside this bot are not managed.

GIF duration is at most 10 seconds. Telegram's Bot API limits downloads of uploaded
conversion inputs to 20 MB; this is separate from the social-link download limit.
TGS animated stickers can be copied unchanged with `/steal`, but converting TGS
to GIF is not supported. Conversion tasks are bounded and run outside the bot's
async message loop. The Telegram command menu is registered on startup.

Tests: `python -m unittest -v test_bot test_media_tools`. Media tests use a
synthetic silent video, and sticker API tests use mocks rather than live user packs.

YouTube authentication was configured privately on Contabo and a live download
with audio succeeded on December 29, 2026. No cookie values are stored in this repo.


## X post captions and text cards

X/Twitter videos now use the original post text as the Telegram caption, without
adding the source-post link or the Telegram sender name. Long captions continue
in additional messages without truncation. The same text captions apply to X
photo posts. Links deliberately written within the post text remain intact.

Text-only posts become white X-style image cards with the real author's name,
handle, avatar when available, text, UTC posting time and available engagement
counts. Cards are labeled "Post preview"; they are generated renderings, not
browser screenshots. Missing badges/statistics are never invented. Long posts
are split across cards. Other platforms retain their existing caption behavior.

Metadata is fetched from the public FxEmbed/FxTwitter API (`api.fxtwitter.com`),
with X's public oEmbed endpoint as a fallback. Only public post IDs are sent to
FxEmbed; no Telegram tokens or account cookies are shared. Profile images come
from `pbs.twimg.com`. Upstream API restrictions or deleted/private posts can
prevent previews. Keep `x_posts.py` alongside `bot.py` when deploying.

Run all tests: `python -m unittest -v test_bot test_media_tools test_x_posts`.

### Translation and dark X cards

Reply to text or a media caption with `/translate` for English, or `/translate am` for Amharic (other Google language codes also work). Inline text: `/translate en bonjour`. Translation is on demand and sends the requested text to Google Translate; the free web endpoint may be rate limited. Inputs are limited to 4,500 characters.

X post cards use a black background, light text and Liberation Sans (Arial fallback locally). Install `fonts-liberation2` on Ubuntu.

### Reddit

Send an individual Reddit post, `redd.it` short link, Reddit `/s/` share link, gallery (up to 10 items), or direct Reddit image/video URL. Reddit-hosted post videos use yt-dlp's video/audio merger; image galleries preserve post order. Direct MP4 links contain only the streams in that file. Text-only posts and subreddit feeds return an explanation. Existing 45 MB and 20-minute limits apply.

Reddit may block data-center IP addresses. The bot reports inaccessible posts rather than claiming a download succeeded. Reddit metadata requests from Contabo returned HTTP 403 during deployment testing; direct media URLs can be tried separately.
