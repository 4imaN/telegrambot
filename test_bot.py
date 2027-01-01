import asyncio
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import bot


class BotTests(unittest.TestCase):
    def test_supported_domains(self):
        for url in ['https://youtu.be/abc', 'https://www.youtube.com/shorts/abc',
                    'https://m.youtube.com/watch?v=abc', 'https://vm.tiktok.com/abc',
                    'https://www.instagram.com/reel/abc', 'https://x.com/u/status/1']:
            self.assertTrue(bot.is_social_extractor_url(url), url)

    def test_domain_spoofing(self):
        for url in ['https://youtube.com.evil.test/a', 'https://notyoutube.com/a',
                    'https://instagram.com.evil.test/a', 'https://x.com@evil.test/a']:
            self.assertFalse(bot.is_social_extractor_url(url), url)

    def test_private_addresses_rejected(self):
        for ip in ['127.0.0.1', '10.0.0.1', '169.254.169.254', '::1', '192.168.1.1']:
            with patch('bot.socket.getaddrinfo', return_value=[(0,0,0,'',(ip,443))]):
                with self.assertRaises(ValueError):
                    bot.validate_public_url('https://example.com/video.mp4')

    def test_unsafe_schemes_and_credentials(self):
        for url in ['file:///etc/passwd', 'http://user:secret@example.com/a', 'http://example.com:22/a']:
            with self.assertRaises(ValueError):
                bot.validate_public_url(url)

    def test_public_address_allowed(self):
        with patch('bot.socket.getaddrinfo', return_value=[(0,0,0,'',('8.8.8.8',443))]):
            bot.validate_public_url('https://example.com/a')

    def test_partial_download_is_cleaned(self):
        response = MagicMock()
        response.is_redirect = False
        response.headers = {'Content-Type': 'video/mp4'}
        response.iter_content.return_value = [b'ab', b'cd']
        with tempfile.TemporaryDirectory() as directory:
            original = tempfile.NamedTemporaryFile
            def temp_file(**kwargs):
                return original(dir=directory, **kwargs)
            with patch('bot.validate_public_url'), patch('bot.requests.get', return_value=response), \
                 patch('bot.MAX_DOWNLOAD_BYTES', 3), patch('bot.tempfile.NamedTemporaryFile', side_effect=temp_file):
                with self.assertRaises(ValueError):
                    bot.download_media('https://example.com/a.mp4')
            self.assertEqual(list(Path(directory).iterdir()), [])
            response.close.assert_called_once()

    def test_redirect_is_revalidated(self):
        response = MagicMock()
        response.is_redirect = True
        response.headers = {'Location': 'http://127.0.0.1/a.mp4'}
        with patch('bot.validate_public_url', side_effect=[None, ValueError('Private')]) as validate, \
             patch('bot.requests.get', return_value=response) as get:
            with self.assertRaises(ValueError):
                bot.download_media('https://example.com/a')
            self.assertEqual(get.call_count, 1)
            self.assertEqual(validate.call_args.args[0], 'http://127.0.0.1/a.mp4')

    def test_merged_output_selected(self):
        with tempfile.TemporaryDirectory() as d:
            merged = Path(d) / 'video.mp4'
            merged.write_bytes(b'video and audio')
            stream = Path(d) / 'video.f137.mp4'
            stream.write_bytes(b'video only')
            ydl = MagicMock()
            ydl.prepare_filename.return_value = str(Path(d) / 'video.webm')
            self.assertEqual(bot.resolve_downloaded_file({'requested_downloads':[{'filepath':str(stream)}]}, ydl), str(merged))

    def test_extractor_limits_and_configuration(self):
        captured = {}
        class FakeYDL:
            def __init__(self, options):
                captured.update(options)
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def extract_info(self, url, download): return None
        with patch('bot.YoutubeDL', FakeYDL):
            with self.assertRaises(ValueError):
                bot.download_extractor_media('https://youtu.be/example')
        self.assertTrue(captured['noplaylist'])
        self.assertEqual(captured['playlistend'], 10)
        self.assertEqual(captured['max_filesize'], bot.MAX_DOWNLOAD_BYTES)
        self.assertIsNotNone(captured['match_filter']({'is_live':True}))
        self.assertIsNotNone(captured['match_filter']({'duration':1201}))
        self.assertIsNone(captured['match_filter']({'duration':30}))
        with self.assertRaises(ValueError):
            captured['progress_hooks'][0]({'downloaded_bytes':bot.MAX_DOWNLOAD_BYTES+1})

    def test_youtube_playlist_rejected(self):
        with self.assertRaisesRegex(ValueError, "individual YouTube"):
            bot.download_extractor_media('https://www.youtube.com/playlist?list=test')

    def test_image_sticker_and_gif(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as d:
            source = str(Path(d) / 'source.png')
            Image.new('RGB', (80, 40), 'blue').save(source)
            for fn, extension in [(bot.create_static_sticker_from_image, 'webp'),
                                  (bot.create_gif_from_image, 'gif')]:
                result = fn(source, str(Path(d) / ('output.' + extension)))
                with Image.open(result) as image:
                    self.assertEqual(image.size, (512, 512))

    def test_http_logs_suppressed(self):
        import logging
        self.assertEqual(logging.getLogger('httpx').level, logging.CRITICAL)


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_busy_download_does_not_start_worker(self):
        message = SimpleNamespace(text='https://youtu.be/test', caption=None, chat_id=1, reply_text=AsyncMock())
        update = SimpleNamespace(effective_message=message, effective_chat=SimpleNamespace(id=1,type='private'), effective_user=None)
        semaphore = asyncio.Semaphore(0)
        context = SimpleNamespace(bot=SimpleNamespace(send_chat_action=AsyncMock()), application=SimpleNamespace(bot_data={'download_slots':semaphore}))
        with patch('bot.asyncio.create_subprocess_exec', new_callable=AsyncMock) as spawn:
            await bot.handle_message(update, context)
            spawn.assert_not_called()
            message.reply_text.assert_awaited_once()

    async def test_missing_message_commands(self):
        update = SimpleNamespace(effective_message=None,effective_user=None)
        for handler in [bot.sticker_command,bot.gif_command,bot.copy_command]:
            await handler(update, None)

if __name__ == '__main__':
    unittest.main()
