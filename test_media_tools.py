import asyncio
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from telegram.error import BadRequest, NetworkError
from PIL import Image
import bot


class ConversionTests(unittest.TestCase):
    def test_gif_arguments(self):
        self.assertEqual(bot.parse_gif_args([]), (0,6))
        self.assertEqual(bot.parse_gif_args(['5','3']), (5,3))
        for args in [['nan'], ['inf'], ['-1'], ['0','11'], ['0','0'], ['one'], ['1','2','3']]:
            with self.assertRaises(ValueError): bot.parse_gif_args(args)

    def test_video_outputs(self):
        with tempfile.TemporaryDirectory() as d:
            source=str(Path(d)/'source.mp4')
            subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=320x180:rate=24','-t','4','-c:v','libx264','-threads','2',source],check=True)
            gif=bot.create_video_gif(source,str(Path(d)/'out.gif'),1,2)
            with Image.open(gif) as image:
                self.assertGreater(image.n_frames,1)
                self.assertEqual(image.size,(480,270))
                duration=0
                for i in range(image.n_frames):
                    image.seek(i)
                    duration+=image.info.get('duration',0)
                self.assertLessEqual(duration,2100)
                self.assertGreater(duration,1800)
            video=bot.create_video_sticker(source,str(Path(d)/'sticker.webm'))
            probe=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format','-of','json',video]))
            self.assertLessEqual(Path(video).stat().st_size,256*1024)
            self.assertEqual(len(probe['streams']),1)
            stream=probe['streams'][0]
            self.assertEqual(stream['codec_name'],'vp9')
            self.assertEqual(max(stream['width'],stream['height']),512)
            self.assertLessEqual(float(probe['format']['duration']),3.1)
            with self.assertRaises(ValueError):
                bot.create_video_gif(source,str(Path(d)/'empty.gif'),60,2)


class PackTests(unittest.IsolatedAsyncioTestCase):
    def context(self):
        return NS(bot=NS(username='ExampleBot',get_sticker_set=AsyncMock(),create_new_sticker_set=AsyncMock(),add_sticker_to_set=AsyncMock(),delete_sticker_from_set=AsyncMock()),user_data={},args=[])

    async def test_missing_pack_created(self):
        ctx=self.context()
        ctx.bot.get_sticker_set.side_effect=BadRequest('Stickerset_invalid')
        name=await bot.ensure_sticker_pack(ctx,12,'A'*100,'ExampleBot','file','video','🙂')
        self.assertEqual(name,'video_12_by_ExampleBot')
        self.assertLessEqual(len(ctx.bot.create_new_sticker_set.call_args.kwargs['title']),64)
        self.assertEqual(ctx.bot.create_new_sticker_set.call_args.kwargs['stickers'][0].format,'video')
        ctx.bot.add_sticker_to_set.assert_not_called()

    async def test_network_error_does_not_create_pack(self):
        ctx=self.context()
        ctx.bot.get_sticker_set.side_effect=NetworkError('network unavailable')
        with self.assertRaises(NetworkError):
            await bot.ensure_sticker_pack(ctx,12,'Name','ExampleBot','file','static','🙂')
        ctx.bot.create_new_sticker_set.assert_not_called()

    async def test_unrelated_bad_request_does_not_create_pack(self):
        ctx=self.context()
        ctx.bot.get_sticker_set.side_effect=BadRequest('Invalid request')
        with self.assertRaises(BadRequest):
            await bot.ensure_sticker_pack(ctx,12,'Name','ExampleBot','file','static','🙂')
        ctx.bot.create_new_sticker_set.assert_not_called()

    async def test_existing_pack_adds_sticker(self):
        ctx=self.context()
        await bot.ensure_sticker_pack(ctx,12,'Name','ExampleBot','file','animated','🙂')
        ctx.bot.create_new_sticker_set.assert_not_called()
        ctx.bot.add_sticker_to_set.assert_awaited_once()

    async def test_deletion_rejects_other_owner(self):
        ctx=self.context()
        reply=NS(sticker=NS(file_id='file',set_name='static_99_by_ExampleBot'))
        message=NS(reply_to_message=reply,reply_text=AsyncMock())
        await bot.delete_sticker_command(NS(effective_message=message,effective_user=NS(id=12)),ctx)
        ctx.bot.delete_sticker_from_set.assert_not_called()

    async def test_deletion_accepts_own_pack(self):
        ctx=self.context()
        reply=NS(sticker=NS(file_id='file',set_name='static_12_by_ExampleBot'))
        message=NS(reply_to_message=reply,reply_text=AsyncMock())
        await bot.delete_sticker_command(NS(effective_message=message,effective_user=NS(id=12)),ctx)
        ctx.bot.delete_sticker_from_set.assert_awaited_once_with('file')

    async def test_steal_preserves_all_formats(self):
        for kind in ['static','video','animated']:
            ctx=self.context()
            sticker=NS(is_video=kind=='video',is_animated=kind=='animated',file_id='file',emoji='🙂')
            message=NS(reply_to_message=NS(sticker=sticker),reply_text=AsyncMock())
            user=NS(id=12,first_name='Name')
            await bot.copy_command(NS(effective_message=message,effective_user=user),ctx)
            self.assertEqual(ctx.bot.add_sticker_to_set.call_args.kwargs['sticker'].format,kind)
            self.assertIn('t.me/addstickers/',message.reply_text.call_args.args[0])

    async def test_anonymous_sender_cannot_modify_pack(self):
        ctx=self.context()
        message=NS(reply_to_message=NS(sticker=NS()),sender_chat=NS(id=1),reply_text=AsyncMock())
        await bot.copy_command(NS(effective_message=message,effective_user=NS(id=12)),ctx)
        ctx.bot.add_sticker_to_set.assert_not_called()

    async def test_oversized_reply_rejected_before_download(self):
        media=NS(file_size=21*1024*1024,get_file=AsyncMock())
        message=NS(photo=[],video=media)
        with self.assertRaisesRegex(ValueError,'20 MB'):
            await bot.download_reply_media(message,'/tmp')
        media.get_file.assert_not_called()

    async def test_busy_conversion_does_not_download(self):
        ctx=NS(args=[],application=NS(bot_data={'conversion_slots':asyncio.Semaphore(0)}))
        message=NS(reply_to_message=NS(),reply_text=AsyncMock())
        with patch('bot.download_reply_media',new_callable=AsyncMock) as download:
            await bot.gif_command(NS(effective_message=message),ctx)
            download.assert_not_called()

if __name__ == '__main__':
    unittest.main()
