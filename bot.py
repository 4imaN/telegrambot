from translation import translate_text
from reddit_posts import is_reddit_url, normalize_reddit_url, fetch_reddit_post, reddit_image_urls
import asyncio
import json
import sys
import signal
import logging
import os
import re
import shutil
import socket
import ipaddress
import time
import tempfile
import subprocess
import math
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import urlparse, urljoin, parse_qs

import imageio.v2 as imageio
import requests
from PIL import Image
from telegram import BotCommand, InputMediaPhoto, InputMediaVideo, InputSticker, Update
from telegram.constants import ChatAction
from telegram.error import BadRequest, TelegramError
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError
from x_posts import x_post_id, fetch_x_post, render_x_cards


logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)
# Telegram API URLs include the token. Never emit HTTP request URLs.
logging.getLogger("httpx").setLevel(logging.CRITICAL)
logging.getLogger("httpcore").setLevel(logging.CRITICAL)

URL_PATTERN = re.compile(r"(https?://[^\s]+)", re.IGNORECASE)
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm"}
SOCIAL_EXTRACTOR_DOMAINS = {
    "instagram.com",
    "instagr.am",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "youtube.com",
    "youtu.be",
    "youtube-nocookie.com",
}
REQUEST_TIMEOUT = 25
MAX_DOWNLOAD_BYTES = 45 * 1024 * 1024
MAX_MEDIA_GROUP_ITEMS = 10
MAX_JOB_SECONDS = 180
MAX_VIDEO_SECONDS = 20 * 60
STICKER_SIZE = 512
GIF_MAX_SECONDS = 6
GIF_FPS = 10
GIF_FRAME_MS = int(1000 / GIF_FPS)
BASE_DIR = Path(__file__).resolve().parent
COPY_CELEBRATION_GIF = BASE_DIR / "media" / "jackie-chan-slow-down.gif"


def load_env_file(env_path: str = ".env") -> None:
    if not os.path.exists(env_path):
        return

    with open(env_path, "r", encoding="utf-8") as env_file:
        for raw_line in env_file:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('\"\''))


def required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def clean_url(url: str) -> str:
    return url.rstrip('.,!?)"]}\'')


def find_first_url(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    match = URL_PATTERN.search(text)
    if not match:
        return None
    return clean_url(match.group(1))


def extension_from_url(url: str) -> str:
    return Path(urlparse(url).path).suffix.lower()


def detect_media_type(url: str, content_type: str) -> Optional[str]:
    extension = extension_from_url(url)
    if extension in IMAGE_EXTENSIONS:
        return "image"
    if extension in VIDEO_EXTENSIONS:
        return "video"
    if content_type.startswith("image/"):
        return "image"
    if content_type.startswith("video/"):
        return "video"
    return None


def detect_media_type_from_path(path: str) -> Optional[str]:
    extension = Path(path).suffix.lower()
    if extension in IMAGE_EXTENSIONS:
        return "image"
    if extension in VIDEO_EXTENSIONS:
        return "video"
    return None


def is_social_extractor_url(url: str) -> bool:
    hostname = (urlparse(url).hostname or "").lower()
    return any(hostname == domain or hostname.endswith("." + domain)
               for domain in SOCIAL_EXTRACTOR_DOMAINS)


def validate_public_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Please send a public HTTP or HTTPS media link.")
    if parsed.port not in {None, 80, 443}:
        raise ValueError("Only standard web ports are supported.")
    addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise ValueError("Private or local network links are not supported.")


class QuietExtractorLogger:
    # Extractor exceptions can contain signed URLs or cookies; keep them out of logs.
    def debug(self, message):
        pass

    def warning(self, message):
        pass

    def error(self, message):
        pass


def prepare_sticker_canvas(image: Image.Image) -> Image.Image:
    prepared = image.convert("RGBA")
    prepared.thumbnail((STICKER_SIZE, STICKER_SIZE))
    canvas = Image.new("RGBA", (STICKER_SIZE, STICKER_SIZE), (0, 0, 0, 0))
    offset = (
        (STICKER_SIZE - prepared.width) // 2,
        (STICKER_SIZE - prepared.height) // 2,
    )
    canvas.paste(prepared, offset, prepared)
    return canvas


def create_static_sticker_from_image(source_path: str, output_path: str) -> str:
    with Image.open(source_path) as image:
        prepare_sticker_canvas(image).save(output_path, format="WEBP")
    return output_path


def create_static_sticker_from_video(source_path: str, output_path: str) -> str:
    reader = imageio.get_reader(source_path)
    try:
        frame = reader.get_data(0)
    finally:
        reader.close()

    image = Image.fromarray(frame)
    prepare_sticker_canvas(image).save(output_path, format="WEBP")
    return output_path


def create_gif_from_image(source_path: str, output_path: str) -> str:
    with Image.open(source_path) as image:
        frame = prepare_sticker_canvas(image).convert("P", palette=Image.ADAPTIVE)
        frames = [frame.copy() for _ in range(GIF_FPS * 3)]
        frames[0].save(
            output_path,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=GIF_FRAME_MS,
            loop=0,
        )
    return output_path


def create_gif_from_video(source_path: str, output_path: str) -> str:
    reader = imageio.get_reader(source_path)
    try:
        meta = reader.get_meta_data()
        source_fps = float(meta.get("fps") or GIF_FPS)
        frame_step = max(int(round(source_fps / GIF_FPS)), 1)
        max_frames = GIF_MAX_SECONDS * GIF_FPS
        frames = []

        for index, frame in enumerate(reader):
            if index % frame_step != 0:
                continue
            image = Image.fromarray(frame)
            prepared = prepare_sticker_canvas(image).convert("P", palette=Image.ADAPTIVE)
            frames.append(prepared)
            if len(frames) >= max_frames:
                break
    finally:
        reader.close()

    if not frames:
        raise ValueError("I could not convert that video into a GIF.")

    frames[0].save(
        output_path,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=GIF_FRAME_MS,
        loop=0,
    )
    return output_path


def run_ffmpeg(arguments: list) -> None:
    try:
        subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *arguments],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=45, check=True,
        )
    except subprocess.TimeoutExpired:
        raise ValueError("Conversion took too long. Try a shorter or smaller video.") from None
    except (subprocess.CalledProcessError, FileNotFoundError):
        raise ValueError("I could not convert that media. Try a standard MP4 video or image.") from None


def parse_gif_args(args) -> Tuple[float, float]:
    if len(args) > 2:
        raise ValueError("Use /gif [start_seconds] [duration_seconds], e.g. /gif 5 3.")
    try:
        start = float(args[0]) if args else 0.0
        duration = float(args[1]) if len(args) > 1 else float(GIF_MAX_SECONDS)
    except ValueError:
        raise ValueError("Use numbers: /gif 5 3 starts at 5 seconds and lasts 3 seconds.") from None
    if not math.isfinite(start) or not math.isfinite(duration) or not 0 <= start <= MAX_VIDEO_SECONDS or not 0 < duration <= 10:
        raise ValueError("Start must be 0–1200 seconds; duration must be greater than 0 and at most 10 seconds.")
    return start, duration


def create_video_gif(source: str, output: str, start: float = 0, duration: float = GIF_MAX_SECONDS) -> str:
    run_ffmpeg([
        "-protocol_whitelist", "file,pipe", "-ss", str(start), "-i", source,
        "-t", str(duration), "-an", "-filter_complex_threads", "1",
        "-filter_complex",
        "fps=12,scale=480:480:force_original_aspect_ratio=decrease:flags=lanczos,setsar=1,split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer",
        "-loop", "0", "-threads", "2", output,
    ])
    if not Path(output).is_file() or Path(output).stat().st_size == 0:
        raise ValueError("That starting time is beyond the end of the video.")
    if Path(output).stat().st_size > 20 * 1024 * 1024:
        raise ValueError("The GIF is too large. Try a shorter duration, e.g. /gif 0 3.")
    return output


def create_video_sticker(source: str, output: str) -> str:
    for crf in (35, 45, 55):
        run_ffmpeg([
            "-protocol_whitelist", "file,pipe", "-i", source, "-t", "3", "-an",
            "-vf", "fps=15,scale=512:512:force_original_aspect_ratio=decrease,setsar=1",
            "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "0",
            "-crf", str(crf), "-deadline", "realtime", "-cpu-used", "5", "-threads", "2", output,
        ])
        if 0 < Path(output).stat().st_size <= 256 * 1024:
            return output
    raise ValueError("This clip is too detailed for a video sticker. Try a simpler, shorter clip.")


def download_media(url: str) -> Tuple[str, str]:
    started = time.monotonic()
    response = None
    temp_path = None
    try:
        for _ in range(6):
            validate_public_url(url)
            response = requests.get(url, stream=True, timeout=REQUEST_TIMEOUT, allow_redirects=False)
            if response.is_redirect:
                url = urljoin(url, response.headers["Location"])
                response.close()
                continue
            break
        else:
            raise ValueError("That link redirects too many times.")
        response.raise_for_status()
        content_type = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
        media_type = detect_media_type(url, content_type)
        if not media_type:
            raise ValueError("Send a supported social post or a direct image/video link.")
        if int(response.headers.get("Content-Length", "0")) > MAX_DOWNLOAD_BYTES:
            raise ValueError("The media is larger than the 45 MB limit.")
        suffix = extension_from_url(url)
        if suffix not in IMAGE_EXTENSIONS | VIDEO_EXTENSIONS:
            suffix = ".jpg" if media_type == "image" else ".mp4"
        total = 0
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as output:
            temp_path = output.name
            for chunk in response.iter_content(chunk_size=256 * 1024):
                total += len(chunk)
                if total > MAX_DOWNLOAD_BYTES:
                    raise ValueError("The media is larger than the 45 MB limit.")
                if time.monotonic() - started > MAX_JOB_SECONDS:
                    raise ValueError("The download took too long. Try a shorter video.")
                output.write(chunk)
        return temp_path, media_type
    except Exception:
        if temp_path:
            Path(temp_path).unlink(missing_ok=True)
        raise
    finally:
        if response is not None:
            response.close()


def resolve_downloaded_file(info: dict, ydl: YoutubeDL) -> Optional[str]:
    # Post-processing may merge separate video/audio streams into a new file.
    for key in ("filepath", "_filename"):
        candidate = info.get(key)
        if candidate and Path(candidate).is_file():
            return candidate
    expected = ydl.prepare_filename(info)
    merged = str(Path(expected).with_suffix(".mp4"))
    if Path(merged).is_file():
        return merged
    requested_downloads = info.get("requested_downloads") or []
    for item in requested_downloads:
        file_path = item.get("filepath")
        if file_path and os.path.exists(file_path):
            return file_path

    file_path = info.get("_filename")
    if file_path and os.path.exists(file_path):
        return file_path

    try:
        file_path = ydl.prepare_filename(info)
    except Exception:
        file_path = None

    if file_path and os.path.exists(file_path):
        return file_path

    return None


def download_extractor_media(url: str) -> Tuple[str, List[Tuple[str, str]]]:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host == "youtube.com" or host.endswith(".youtube.com"):
        if not ((parsed.path == "/watch" and parse_qs(parsed.query).get("v"))
                or any(parsed.path.startswith(prefix) for prefix in ("/shorts/", "/embed/", "/live/"))):
            raise ValueError("Send an individual YouTube video or Shorts link, not a channel or playlist.")
    temp_dir = tempfile.mkdtemp(prefix="telegrambot-extractor-")
    started = time.monotonic()

    def progress(status):
        if status.get("downloaded_bytes", 0) > MAX_DOWNLOAD_BYTES:
            raise ValueError("The media is larger than the 45 MB limit.")
        if time.monotonic() - started > MAX_JOB_SECONDS:
            raise ValueError("The download took too long. Try a shorter video.")

    def media_filter(info, *, incomplete=False):
        if info.get("is_live"):
            return "Live streams are not supported."
        if (info.get("duration") or 0) > MAX_VIDEO_SECONDS:
            return "Videos must be shorter than 20 minutes."
        return None

    ydl_opts = {
        "outtmpl": os.path.join(temp_dir, "%(autonumber)s-%(id)s.%(ext)s"),
        "quiet": True,
        "noplaylist": True,
        "playlistend": MAX_MEDIA_GROUP_ITEMS,
        "max_filesize": MAX_DOWNLOAD_BYTES,
        "socket_timeout": REQUEST_TIMEOUT,
        "retries": 2,
        "fragment_retries": 2,
        "concurrent_fragment_downloads": 1,
        "progress_hooks": [progress],
        "match_filter": media_filter,
        "logger": QuietExtractorLogger(),
        "format": "bv*[height<=720][ext=mp4]+ba[ext=m4a]/b[height<=720][ext=mp4]/b[height<=720]/b",
        "cachedir": False,
        "format_sort": ["vcodec:h264", "res:720", "acodec:aac"],
        "js_runtimes": {"deno": {}},
        "merge_output_format": "mp4",
    }

    is_youtube = host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com")
    cookies_file = (os.getenv("YOUTUBE_COOKIES_FILE") if is_youtube else None) or os.getenv("COOKIES_FILE")
    if cookies_file:
        ydl_opts["cookiefile"] = cookies_file
    media_items: List[Tuple[str, str]] = []
    try:
        with YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if not info:
                raise ValueError("No downloadable video was found (live or over 20 minutes).")
            entries = info.get("entries") or [info]

            for entry in entries:
                if not entry:
                    continue
                file_path = resolve_downloaded_file(entry, ydl)
                if not file_path:
                    continue
                media_type = detect_media_type_from_path(file_path)
                if not media_type:
                    continue
                if os.path.getsize(file_path) > MAX_DOWNLOAD_BYTES:
                    raise ValueError("The media is larger than the 45 MB limit.")
                media_items.append((file_path, media_type))

        if not media_items:
            raise ValueError("No media under 45 MB was found. Try a shorter public video.")

        return temp_dir, media_items[:MAX_MEDIA_GROUP_ITEMS]
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


async def send_media_items(
    context: ContextTypes.DEFAULT_TYPE,
    target_chat_id: str,
    media_items: List[Tuple[str, str]],
    caption: str,
) -> None:
    if len(media_items) == 1:
        file_path, media_type = media_items[0]
        with open(file_path, "rb") as media_file:
            if media_type == "image":
                await context.bot.send_photo(
                    chat_id=target_chat_id,
                    photo=media_file,
                    caption=caption,
                )
            else:
                await context.bot.send_video(
                    chat_id=target_chat_id,
                    video=media_file,
                    caption=caption,
                    supports_streaming=True,
                )
        return

    open_files = []
    try:
        album = []
        for index, (file_path, media_type) in enumerate(media_items):
            media_file = open(file_path, "rb")
            open_files.append(media_file)
            item_caption = caption if index == 0 else None
            if media_type == "image":
                album.append(InputMediaPhoto(media=media_file, caption=item_caption))
            else:
                album.append(InputMediaVideo(media=media_file, caption=item_caption))

        await context.bot.send_media_group(chat_id=target_chat_id, media=album)
    finally:
        for media_file in open_files:
            media_file.close()


async def download_reply_media(reply_message, temp_dir: str) -> Tuple[str, str]:
    media = None
    suffix = ".bin"
    kind = None
    if reply_message.photo:
        media, suffix, kind = reply_message.photo[-1], ".jpg", "image"
    elif reply_message.video:
        media, suffix, kind = reply_message.video, ".mp4", "video"
    elif reply_message.animation:
        media, suffix, kind = reply_message.animation, ".mp4", "video"
    elif getattr(reply_message, "sticker", None):
        sticker = reply_message.sticker
        if sticker.is_animated:
            raise ValueError("Use /steal to copy this animated sticker. TGS-to-GIF conversion is not supported.")
        media = sticker
        suffix, kind = (".webm", "video") if sticker.is_video else (".webp", "image")
    elif reply_message.document:
        media = reply_message.document
        mime = (media.mime_type or "").lower()
        suffix = Path(media.file_name or "file.bin").suffix.lower()
        if mime == "image/gif" or suffix == ".gif":
            kind = "video"
        elif mime.startswith("image/") or suffix in IMAGE_EXTENSIONS:
            kind = "image"
        elif mime.startswith("video/") or suffix in VIDEO_EXTENSIONS:
            kind = "video"
        if suffix not in IMAGE_EXTENSIONS | VIDEO_EXTENSIONS:
            suffix = ".jpg" if kind == "image" else ".mp4"
    if media is None or kind is None:
        raise ValueError("Reply to a photo, video, GIF, static sticker or video sticker.")
    if (media.file_size or 0) > 20 * 1024 * 1024:
        raise ValueError("Telegram lets bots download files up to 20 MB. Send a smaller clip for conversion.")
    telegram_file = await media.get_file()
    path = os.path.join(temp_dir, "reply" + suffix)
    await telegram_file.download_to_drive(path)
    return path, kind


def build_sticker_pack_name(user_id: int, bot_username: str, sticker_format: str) -> str:
    return f"{sticker_format}_{user_id}_by_{bot_username}"


def sticker_format_of(sticker) -> str:
    return "video" if sticker.is_video else "animated" if sticker.is_animated else "static"


def is_missing_pack(exc: BadRequest) -> bool:
    detail = str(exc).lower()
    return "stickerset_invalid" in detail or "sticker set not found" in detail


async def ensure_sticker_pack(
    context: ContextTypes.DEFAULT_TYPE,
    user_id: int,
    user_name: str,
    bot_username: str,
    sticker_file_id: str,
    sticker_format: str,
    emoji: str,
) -> str:
    pack_name = build_sticker_pack_name(user_id, bot_username, sticker_format)
    pack_title = f"{user_name}'s {sticker_format.title()} Pack"[:64]
    input_sticker = InputSticker(sticker=sticker_file_id, emoji_list=[emoji], format=sticker_format)
    # Serialize creation/addition for each user when Telegram delivers concurrent updates.
    async with context.user_data.setdefault("pack_lock", asyncio.Lock()):
        try:
            await context.bot.get_sticker_set(pack_name)
        except BadRequest as exc:
            if not is_missing_pack(exc):
                raise
            await context.bot.create_new_sticker_set(
                user_id=user_id, name=pack_name, title=pack_title, stickers=[input_sticker],
            )
        else:
            # Telegram treats an identical sticker as a no-op, so repeats are safe.
            await context.bot.add_sticker_to_set(user_id=user_id, name=pack_name, sticker=input_sticker)
    return pack_name


HELP_TEXT = (
    "Send a YouTube, Instagram, TikTok, X, Reddit or direct media link.\n"
    "X videos use the post text as caption; text-only posts become X-style cards.\n\n"
    "/translate — reply to text/caption; English by default (/translate am for Amharic). Text is sent to Google Translate.\n\n"
    "Reply to a photo/video/GIF/sticker with:\n"
    "/gif — make a looping GIF (first 6 seconds)\n"
    "/gif 5 3 — make a 3-second GIF starting at 5 seconds\n"
    "/sticker — photo to static sticker; video/GIF to a 3-second video sticker\n"
    "/steal — copy a sticker into your own pack (/copy also works)\n"
    "/steal 😎 — copy with a chosen emoji\n"
    "/pack — show your sticker packs\n"
    "/delsticker — reply to a sticker from your own pack to remove it\n\n"
    "For pack creation, first open a private chat with me and send /start. "
    "Conversion inputs must be under 20 MB."
)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_message:
        await update.effective_message.reply_text(HELP_TEXT)


async def translate_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return
    target = context.args[0] if context.args else 'en'
    replied = message.reply_to_message
    text = (replied.text or replied.caption or '') if replied else ' '.join(context.args[1:])
    if not text:
        await message.reply_text('Reply to text or a video caption with /translate (English) or /translate am. You can also use /translate en your text. Text is sent to Google Translate.')
        return
    try:
        async with context.application.bot_data.setdefault('translation_slots', asyncio.Semaphore(2)):
            translated = await asyncio.to_thread(translate_text, text, target)
        for part in split_telegram_text(translated):
            await message.reply_text(part, disable_web_page_preview=True)
    except ValueError as error:
        await message.reply_text(str(error))
    except requests.RequestException:
        await message.reply_text('Translation is temporarily unavailable. Please try again shortly.')


async def chat_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_message and update.effective_chat:
        await update.effective_message.reply_text(f"Current chat ID: {update.effective_chat.id}")


async def convert_command(update: Update, context: ContextTypes.DEFAULT_TYPE, kind: str) -> None:
    message = update.effective_message
    if not message:
        return
    reply = message.reply_to_message
    if not reply:
        await message.reply_text(f"Reply to a photo, video, GIF or sticker with /{kind}.")
        return
    try:
        start_at, duration = parse_gif_args(context.args) if kind == "gif" else (0, 3)
    except ValueError as exc:
        await message.reply_text(str(exc))
        return
    slots = context.application.bot_data["conversion_slots"]
    if slots.locked():
        await message.reply_text("I’m converting other media. Please try again shortly.")
        return
    async with slots:
        directory = tempfile.mkdtemp(prefix="telegrambot-convert-")
        try:
            await context.bot.send_chat_action(chat_id=message.chat_id, action=ChatAction.TYPING)
            source, media_type = await download_reply_media(reply, directory)
            if kind == "gif":
                output = os.path.join(directory, "animation.gif")
                if media_type == "video":
                    await asyncio.to_thread(create_video_gif, source, output, start_at, duration)
                else:
                    await asyncio.to_thread(create_gif_from_image, source, output)
                with open(output, "rb") as stream:
                    await context.bot.send_animation(chat_id=message.chat_id, animation=stream)
            else:
                output = os.path.join(directory, "sticker.webm" if media_type == "video" else "sticker.webp")
                converter = create_video_sticker if media_type == "video" else create_static_sticker_from_image
                await asyncio.to_thread(converter, source, output)
                with open(output, "rb") as stream:
                    await context.bot.send_sticker(chat_id=message.chat_id, sticker=stream, emoji="🙂")
        except ValueError as exc:
            await message.reply_text(str(exc))
        except Exception as exc:
            logger.error("Media conversion failed (%s)", type(exc).__name__)
            await message.reply_text("I could not convert that media. Try a smaller MP4 video or image.")
        finally:
            shutil.rmtree(directory, ignore_errors=True)


async def sticker_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await convert_command(update, context, "sticker")


async def gif_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await convert_command(update, context, "gif")


async def copy_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, user = update.effective_message, update.effective_user
    if not message:
        return
    reply = message.reply_to_message
    if not reply or not reply.sticker or not user or getattr(message, "sender_chat", None):
        await message.reply_text("Reply to a sticker with /steal using your personal account.")
        return
    sticker = reply.sticker
    emoji = context.args[0] if context.args else sticker.emoji or "🙂"
    if len(context.args) > 1 or len(emoji) > 32:
        await message.reply_text("Use /steal or /steal followed by one emoji, e.g. /steal 😎.")
        return
    try:
        pack_name = await ensure_sticker_pack(
            context, user.id, user.first_name, context.bot.username,
            sticker.file_id, sticker_format_of(sticker), emoji,
        )
        await message.reply_text(f"Saved to your pack: https://t.me/addstickers/{pack_name}")
    except BadRequest as exc:
        detail = str(exc).lower()
        if "emoji" in detail:
            text = "Use a valid emoji, for example /steal 😎."
        elif "too much" in detail or "too many" in detail:
            text = "Your pack is full. Remove a sticker with /delsticker first."
        else:
            text = "I could not save that sticker. Open my private chat, send /start, then try again."
        await message.reply_text(text)
    except TelegramError:
        await message.reply_text("Telegram could not update the pack. Please try again shortly.")


async def pack_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, user = update.effective_message, update.effective_user
    if not message or not user:
        return
    links = []
    try:
        for kind in ("static", "video", "animated"):
            name = build_sticker_pack_name(user.id, context.bot.username, kind)
            try:
                pack = await context.bot.get_sticker_set(name)
            except BadRequest as exc:
                if is_missing_pack(exc):
                    continue
                raise
            links.append(f"{kind.title()} ({len(pack.stickers)} stickers): https://t.me/addstickers/{name}")
        await message.reply_text("\n".join(links) if links else "No packs yet. Reply to a sticker with /steal to create your first pack.")
    except TelegramError:
        await message.reply_text("I could not load your packs. Please try again shortly.")


async def delete_sticker_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, user = update.effective_message, update.effective_user
    if not message or not user:
        return
    reply = message.reply_to_message
    sticker = reply.sticker if reply else None
    owned_names = {build_sticker_pack_name(user.id, context.bot.username, kind) for kind in ("static", "video", "animated")}
    if getattr(message, "sender_chat", None) or not sticker or sticker.set_name not in owned_names:
        await message.reply_text("Reply to a sticker from your own bot-created pack. Use /pack to find it.")
        return
    try:
        async with context.user_data.setdefault("pack_lock", asyncio.Lock()):
            await context.bot.delete_sticker_from_set(sticker.file_id)
        await message.reply_text("Sticker removed from your pack.")
    except TelegramError:
        await message.reply_text("I could not remove that sticker. Please try again shortly.")


async def register_commands(application):
    try:
        await application.bot.set_my_commands([
            BotCommand("help", "How to use the bot"),
            BotCommand("translate", "Translate replied text: /translate [language]"),
            BotCommand("gif", "Reply to media: /gif [start] [duration]"),
            BotCommand("sticker", "Turn a photo, video or GIF into a sticker"),
            BotCommand("steal", "Copy a sticker into your own pack"),
            BotCommand("pack", "Show your sticker packs"),
            BotCommand("delsticker", "Remove a sticker from your own pack"),
            BotCommand("copy", "Alias for /steal"),
        ])
    except TelegramError:
        logger.warning("Could not update the command menu")


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return

    chat = update.effective_chat
    if not chat or chat.type not in {"private", "group", "supergroup"}:
        return

    url = find_first_url(message.text or message.caption)
    if not url:
        return

    target_chat_id = str(chat.id)
    sender_name = update.effective_user.full_name if update.effective_user else "Unknown user"

    await context.bot.send_chat_action(chat_id=message.chat_id, action=ChatAction.TYPING)

    semaphore = context.application.bot_data["download_slots"]
    if semaphore.locked():
        await message.reply_text("I’m processing other videos. Please try again shortly.")
        return
    async with semaphore:
        temp_dir = tempfile.mkdtemp(prefix="telegrambot-job-")
        process = None
        try:
            env = os.environ.copy()
            env["TMPDIR"] = temp_dir
            # Downloader needs no Telegram credentials.
            env.pop("BOT_TOKEN", None)
            process = await asyncio.create_subprocess_exec(
                sys.executable, str(Path(__file__).resolve()), "--download-worker",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, env=env, start_new_session=True,
            )
            stdout, _ = await asyncio.wait_for(
                process.communicate(json.dumps({"url": url}).encode()),
                timeout=MAX_JOB_SECONDS,
            )
            result = json.loads(stdout)
            if "error" in result:
                raise ValueError(result["error"])
            await send_download_result(context, target_chat_id, result, sender_name, url)
        except asyncio.TimeoutError:
            await message.reply_text("The download took too long. Try a shorter video.")
        except ValueError as exc:
            await message.reply_text(str(exc))
        except Exception as exc:
            logger.error("Media processing failed (%s)", type(exc).__name__)
            await message.reply_text("I could not fetch or send that link. Try a shorter public video.")
        finally:
            if process is not None:
                # Also stop ffmpeg/JS child processes if the job times out.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await process.wait()
            shutil.rmtree(temp_dir, ignore_errors=True)


def split_telegram_text(text: str, limit: int = 900) -> list:
    """Telegram measures message limits in UTF-16 code units."""
    chunks, current, length = [], [], 0
    for char in text:
        size = len(char.encode("utf-16-le")) // 2
        if length + size > limit:
            chunks.append("".join(current)); current = []; length = 0
        current.append(char); length += size
    if current: chunks.append("".join(current))
    return chunks


def process_reddit_post(url: str) -> dict:
    url = normalize_reddit_url(url, validate_public_url)
    host = urlparse(url).hostname
    if host in {'i.redd.it', 'preview.redd.it', 'v.redd.it'}:
        return {'items': [download_media(url)]}
    try:
        post = fetch_reddit_post(url)
    except requests.RequestException:
        post = None
    if post:
        images = reddit_image_urls(post)
        if images:
            return {'items': [download_media(image) for image in images]}
        if post.get('is_self') and not post.get('media') and not post.get('crosspost_parent_list'):
            raise ValueError('This Reddit post contains text only. Send a post with a video, image or gallery.')
    try:
        _, items = download_extractor_media(url)
        return {'items': items}
    except DownloadError:
        raise ValueError('Reddit could not provide this media from the server. It may be private, removed or restricted by Reddit.') from None


def process_x_post(url: str) -> dict:
    post = fetch_x_post(url)
    media = post.get("media") or {}
    items = []
    if media.get("videos"):
        _, items = download_extractor_media(url)
    elif media.get("photos"):
        for photo in media["photos"][:MAX_MEDIA_GROUP_ITEMS]:
            media_url = photo.get("url", "")
            parsed = urlparse(media_url)
            if parsed.scheme != "https" or parsed.hostname != "pbs.twimg.com":
                raise ValueError("X returned an unsupported photo address.")
            items.append(download_media(media_url))
    elif post.get("media_unknown"):
        try:
            _, items = download_extractor_media(url)
        except DownloadError as exc:
            if "no video" not in str(exc).lower():
                raise
    if items:
        return {"items": items, "x_post": True, "post_text": post.get("text", "")}
    directory = tempfile.mkdtemp(prefix="telegrambot-x-card-")
    return {"items": render_x_cards(post, directory), "x_post": True, "post_text": ""}


async def send_download_result(context, target_chat_id, result, sender_name, url):
    if result.get("x_post"):
        chunks = split_telegram_text(result.get("post_text", ""))
        await send_media_items(context, target_chat_id, result["items"], chunks[0] if chunks else "")
        for chunk in chunks[1:]:
            await context.bot.send_message(chat_id=target_chat_id, text=chunk, disable_web_page_preview=True)
    else:
        await send_media_items(context, target_chat_id, result["items"], f"From {sender_name}\n{url}"[:900])


def download_worker():
    try:
        url = json.load(sys.stdin)["url"]
        validate_public_url(url)
        if is_reddit_url(url):
            print(json.dumps(process_reddit_post(url)))
            return
        if x_post_id(url):
            print(json.dumps(process_x_post(url)))
            return
        if is_social_extractor_url(url):
            _, items = download_extractor_media(url)
        else:
            items = [download_media(url)]
        print(json.dumps({"items": items}))
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}))
    except DownloadError as exc:
        # Classify internally, but never return raw errors, URLs or account details.
        detail = str(exc).lower()
        if "sign in to confirm" in detail or "login required" in detail or "login_required" in detail:
            message = "This platform requires sign-in from this server. The bot owner needs to configure account cookies."
        elif "requested format" in detail:
            message = "No suitable video format is available for this post."
        elif "private" in detail or "unavailable" in detail:
            message = "This post is private or unavailable. Please try a public video."
        else:
            message = "The platform could not provide this video. It may be restricted or temporarily blocked."
        print(json.dumps({"error": message}))
    except Exception:
        print(json.dumps({"error": "Could not download this post. It may be private, unavailable, or blocked by the platform. Some sites require cookies."}))


async def on_error(update, context):
    logger.error("Update failed (%s)", type(context.error).__name__)


def main() -> None:
    load_env_file()
    token = required_env("BOT_TOKEN")
    application = (Application.builder().token(token).concurrent_updates(4)
                   .connect_timeout(20).read_timeout(30).write_timeout(120)
                   .media_write_timeout(120).post_init(register_commands).build())
    application.bot_data["download_slots"] = asyncio.Semaphore(2)
    application.bot_data["conversion_slots"] = asyncio.Semaphore(2)
    application.add_error_handler(on_error)

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", start))
    application.add_handler(CommandHandler("chatid", chat_id))
    application.add_handler(CommandHandler("translate", translate_command))
    application.add_handler(CommandHandler("sticker", sticker_command))
    application.add_handler(CommandHandler("gif", gif_command))
    application.add_handler(CommandHandler(["copy", "steal"], copy_command))
    application.add_handler(CommandHandler(["pack", "packs"], pack_command))
    application.add_handler(CommandHandler("delsticker", delete_sticker_command))
    application.add_handler(MessageHandler((filters.TEXT | filters.CAPTION) & ~filters.COMMAND, handle_message))

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        application.run_polling(allowed_updates=Update.ALL_TYPES)
    finally:
        asyncio.set_event_loop(None)
        loop.close()


if __name__ == "__main__":
    if "--download-worker" in sys.argv:
        download_worker()
    else:
        try:
            main()
        except Exception as exc:
            logger.error("Bot startup/shutdown failed (%s)", type(exc).__name__)
            raise SystemExit(1) from None
