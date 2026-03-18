import asyncio
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import urlparse

import imageio.v2 as imageio
import requests
from PIL import Image
from telegram import InputMediaPhoto, InputMediaVideo, InputSticker, Update
from telegram.constants import ChatAction
from telegram.error import TelegramError
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters
from yt_dlp import YoutubeDL


logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

URL_PATTERN = re.compile(r"(https?://[^\s]+)", re.IGNORECASE)
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm"}
SOCIAL_EXTRACTOR_DOMAINS = {
    "instagram.com",
    "instagr.am",
    "tiktok.com",
    "twitter.com",
    "x.com",
}
REQUEST_TIMEOUT = 25
MAX_DOWNLOAD_BYTES = 45 * 1024 * 1024
MAX_MEDIA_GROUP_ITEMS = 10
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
            os.environ.setdefault(key.strip(), value.strip())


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
    return any(domain in hostname for domain in SOCIAL_EXTRACTOR_DOMAINS)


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


def download_media(url: str) -> Tuple[str, str]:
    response = requests.get(url, stream=True, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()

    content_type = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
    media_type = detect_media_type(url, content_type)
    if not media_type:
        raise ValueError("The link is not a direct image or video URL.")

    suffix = extension_from_url(url)
    if not suffix:
        suffix = ".jpg" if media_type == "image" else ".mp4"

    total_downloaded = 0
    temp_file = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    try:
        for chunk in response.iter_content(chunk_size=1024 * 256):
            if not chunk:
                continue
            total_downloaded += len(chunk)
            if total_downloaded > MAX_DOWNLOAD_BYTES:
                raise ValueError("The media file is too large to forward safely.")
            temp_file.write(chunk)
    finally:
        temp_file.close()

    return temp_file.name, media_type


def resolve_downloaded_file(info: dict, ydl: YoutubeDL) -> Optional[str]:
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
    temp_dir = tempfile.mkdtemp(prefix="telegrambot-extractor-")
    ydl_opts = {
        "outtmpl": os.path.join(temp_dir, "%(autonumber)s-%(id)s.%(ext)s"),
        "quiet": True,
        "noplaylist": False,
        "merge_output_format": "mp4",
    }

    media_items: List[Tuple[str, str]] = []
    try:
        with YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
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
                media_items.append((file_path, media_type))

        if not media_items:
            raise ValueError("I could not extract media from that link.")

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
    if reply_message.photo:
        telegram_file = await reply_message.photo[-1].get_file()
        path = os.path.join(temp_dir, "reply.jpg")
        await telegram_file.download_to_drive(path)
        return path, "image"

    if reply_message.video:
        telegram_file = await reply_message.video.get_file()
        path = os.path.join(temp_dir, "reply.mp4")
        await telegram_file.download_to_drive(path)
        return path, "video"

    if reply_message.animation:
        telegram_file = await reply_message.animation.get_file()
        path = os.path.join(temp_dir, "reply.mp4")
        await telegram_file.download_to_drive(path)
        return path, "video"

    if reply_message.document:
        mime_type = (reply_message.document.mime_type or "").lower()
        file_name = reply_message.document.file_name or "reply.bin"
        suffix = Path(file_name).suffix or ".bin"
        telegram_file = await reply_message.document.get_file()
        path = os.path.join(temp_dir, f"reply{suffix}")
        await telegram_file.download_to_drive(path)
        if mime_type.startswith("image/") or suffix.lower() in IMAGE_EXTENSIONS:
            return path, "image"
        if mime_type.startswith("video/") or suffix.lower() in VIDEO_EXTENSIONS:
            return path, "video"

    raise ValueError("Reply to an image, video, animation, or image/video file.")


def build_sticker_pack_name(user_id: int, bot_username: str, sticker_format: str) -> str:
    return f"{sticker_format}_{user_id}_by_{bot_username}"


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
    pack_title = f"{user_name}'s {sticker_format.title()} Pack"
    input_sticker = InputSticker(
        sticker=sticker_file_id,
        emoji_list=[emoji],
        format=sticker_format,
    )

    try:
        await context.bot.get_sticker_set(pack_name)
    except TelegramError:
        await context.bot.create_new_sticker_set(
            user_id=user_id,
            name=pack_name,
            title=pack_title,
            stickers=[input_sticker],
        )
    else:
        await context.bot.add_sticker_to_set(
            user_id=user_id,
            name=pack_name,
            sticker=input_sticker,
        )

    return pack_name


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Send me a direct image, video, Instagram, TikTok, or X link. In groups I post it there, and in private chat I send it back to you. Reply with /sticker, /gif, or /copy for sticker tools."
    )


async def chat_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    await update.message.reply_text(f"Current chat ID: {chat.id}")


async def sticker_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    reply = message.reply_to_message if message else None
    if not message or not reply:
        await message.reply_text("Reply to an image or video with /sticker.")
        return

    temp_dir = tempfile.mkdtemp(prefix="telegrambot-sticker-")
    output_path = os.path.join(temp_dir, "sticker.webp")
    source_path = None
    try:
        source_path, media_type = await download_reply_media(reply, temp_dir)
        if media_type == "image":
            create_static_sticker_from_image(source_path, output_path)
        else:
            create_static_sticker_from_video(source_path, output_path)

        with open(output_path, "rb") as sticker_file:
            await context.bot.send_sticker(chat_id=message.chat_id, sticker=sticker_file, emoji="🙂")
    except ValueError as exc:
        await message.reply_text(str(exc))
    except Exception:
        logger.exception("Failed to create sticker")
        await message.reply_text("I could not create a sticker from that media.")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


async def gif_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    reply = message.reply_to_message if message else None
    if not message or not reply:
        await message.reply_text("Reply to an image or video with /gif.")
        return

    temp_dir = tempfile.mkdtemp(prefix="telegrambot-gif-")
    output_path = os.path.join(temp_dir, "animation.gif")
    source_path = None
    try:
        source_path, media_type = await download_reply_media(reply, temp_dir)
        if media_type == "image":
            create_gif_from_image(source_path, output_path)
        else:
            create_gif_from_video(source_path, output_path)

        with open(output_path, "rb") as animation_file:
            await context.bot.send_animation(chat_id=message.chat_id, animation=animation_file)
    except ValueError as exc:
        await message.reply_text(str(exc))
    except Exception:
        logger.exception("Failed to create GIF")
        await message.reply_text("I could not create a GIF from that media.")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


async def copy_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    reply = message.reply_to_message if message else None
    user = update.effective_user
    if not message or not reply or not user or not reply.sticker:
        await message.reply_text("Reply to a sticker with /copy.")
        return

    bot_username = context.bot.username or (await context.bot.get_me()).username
    sticker = reply.sticker
    sticker_format = "video" if sticker.is_video else "animated" if sticker.is_animated else "static"
    emoji = sticker.emoji or "🙂"

    try:
        pack_name = await ensure_sticker_pack(
            context=context,
            user_id=user.id,
            user_name=user.first_name,
            bot_username=bot_username,
            sticker_file_id=sticker.file_id,
            sticker_format=sticker_format,
            emoji=emoji,
        )
    except Exception:
        logger.exception("Failed to copy sticker")
        await message.reply_text("I could not copy that sticker into your pack.")
        return

    await message.reply_text(f"Sticker copied: https://t.me/addstickers/{pack_name}")

    if not COPY_CELEBRATION_GIF.exists():
        return

    try:
        with open(COPY_CELEBRATION_GIF, "rb") as animation_file:
            await context.bot.send_animation(chat_id=message.chat_id, animation=animation_file)
    except Exception:
        logger.exception("Failed to send copy celebration GIF")
        await message.reply_text("Sticker copied, but I could not send the celebration GIF.")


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

    temp_dir = None
    file_path = None
    try:
        if is_social_extractor_url(url):
            temp_dir, media_items = download_extractor_media(url)
        else:
            file_path, media_type = download_media(url)
            media_items = [(file_path, media_type)]

        caption = f"From {sender_name}\n{url}"
        await send_media_items(context, target_chat_id, media_items, caption)
    except ValueError as exc:
        await message.reply_text(str(exc))
    except Exception:
        logger.exception("Failed to process media URL: %s", url)
        await message.reply_text("I could not fetch that link.")
    finally:
        if file_path and os.path.exists(file_path):
            os.remove(file_path)
        if temp_dir and os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)


def main() -> None:
    load_env_file()
    token = required_env("BOT_TOKEN")
    application = Application.builder().token(token).build()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("chatid", chat_id))
    application.add_handler(CommandHandler("sticker", sticker_command))
    application.add_handler(CommandHandler("gif", gif_command))
    application.add_handler(CommandHandler("copy", copy_command))
    application.add_handler(MessageHandler(filters.ALL, handle_message))

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        application.run_polling(allowed_updates=Update.ALL_TYPES)
    finally:
        asyncio.set_event_loop(None)
        loop.close()


if __name__ == "__main__":
    main()
