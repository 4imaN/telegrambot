import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch,AsyncMock
from PIL import Image
import requests
import bot
import x_posts

class XPostTests(unittest.TestCase):
    def test_post_urls(self):
        for url in ['https://x.com/jack/status/20','https://twitter.com/jack/status/20?s=1','https://x.com/i/web/status/20','https://mobile.twitter.com/a/status/20/video/1']:
            self.assertEqual(x_posts.x_post_id(url),'20')
        for url in ['https://x.com.evil.test/jack/status/20','https://x.com/jack','https://notx.com/a/status/20']:
            self.assertIsNone(x_posts.x_post_id(url))

    def test_metadata_id_validation_and_embed_fallback(self):
        embed={'html':'<blockquote><p>Hello &amp; goodbye<br>Next line</p>Author</blockquote>','author_name':'Name','author_url':'https://twitter.com/name'}
        with patch('x_posts.public_json',side_effect=[{'code':200,'tweet':{'id':'99'}},embed]):
            post=x_posts.fetch_x_post('https://x.com/name/status/20')
        self.assertEqual(post['text'],'Hello & goodbye\nNext line')
        self.assertTrue(post['media_unknown'])

    def test_source_link_cleanup_keeps_other_posts(self):
        text = 'Hello https://x.com/a/status/20 https://x.com/a/status/200 https://example.com'
        cleaned = x_posts.clean_post_text(text, '20')
        self.assertIn('https://x.com/a/status/200', cleaned)
        self.assertIn('https://example.com', cleaned)
        self.assertNotIn('status/20 ', cleaned)

    def test_private_post_failure(self):
        with patch('x_posts.public_json',side_effect=requests.HTTPError()):
            with self.assertRaisesRegex(ValueError,'private, deleted'):
                x_posts.fetch_x_post('https://x.com/name/status/20')

    def test_text_only_does_not_download_video(self):
        with tempfile.TemporaryDirectory() as d, patch('bot.fetch_x_post',return_value={'id':'20','text':'Hello'}), patch('bot.download_extractor_media') as download, patch('bot.render_x_cards',return_value=[(d+'/card.png','image')]) as render:
            result=bot.process_x_post('https://x.com/jack/status/20')
            download.assert_not_called()
            render.assert_called_once()
            self.assertEqual(result['post_text'],'')
            self.assertTrue(result['x_post'])

    def test_video_keeps_post_text(self):
        post={'text':'The actual post text','media':{'videos':[{'url':'ignored'}]}}
        with patch('bot.fetch_x_post',return_value=post),patch('bot.download_extractor_media',return_value=('/tmp',[('/tmp/v.mp4','video')])):
            result=bot.process_x_post('https://x.com/a/status/20')
        self.assertEqual(result['post_text'],'The actual post text')
        self.assertEqual(result['items'][0][1],'video')

    def test_unsafe_photo_address_rejected(self):
        with patch('bot.fetch_x_post',return_value={'media':{'photos':[{'url':'http://127.0.0.1/private'}]}}),patch('bot.download_media') as download:
            with self.assertRaises(ValueError): bot.process_x_post('https://x.com/a/status/20')
            download.assert_not_called()

    def test_video_download_error_is_not_disguised_as_card(self):
        with patch('bot.fetch_x_post',return_value={'media':{'videos':[{}]}}),patch('bot.download_extractor_media',side_effect=bot.DownloadError('unavailable')),patch('bot.render_x_cards') as render:
            with self.assertRaises(bot.DownloadError): bot.process_x_post('https://x.com/a/status/20')
            render.assert_not_called()

    def test_long_text_cards_are_paginated(self):
        with tempfile.TemporaryDirectory() as d, patch('x_posts.fetch_avatar',return_value=None):
            paths=x_posts.render_x_cards({'text':'\n'.join('Line '+str(i) for i in range(55)),'author':{'name':'Test','screen_name':'test'}},d)
            self.assertEqual(len(paths),3)
            for path,kind in paths:
                with Image.open(path) as image:
                    self.assertEqual(image.width,1080)
                    self.assertLess(image.height,1700)

    def test_unicode_caption_never_truncated(self):
        text='🙂'*1100+' end'
        chunks=bot.split_telegram_text(text)
        self.assertEqual(''.join(chunks),text)
        self.assertTrue(all(len(c.encode('utf-16-le'))//2<=900 for c in chunks))

class CaptionTests(unittest.IsolatedAsyncioTestCase):
    async def test_x_caption_has_no_source_link_or_sender(self):
        context=NS(bot=NS(send_message=AsyncMock()))
        result={'x_post':True,'post_text':'Original post text','items':[('/tmp/video','video')]}
        with patch('bot.send_media_items',new_callable=AsyncMock) as send:
            await bot.send_download_result(context,'123',result,'Telegram User','https://x.com/a/status/20')
            self.assertEqual(send.call_args.args[3],'Original post text')
            context.bot.send_message.assert_not_called()

    async def test_long_caption_is_sent_in_full(self):
        context=NS(bot=NS(send_message=AsyncMock()))
        result={'x_post':True,'post_text':'a'*1900,'items':[('/tmp/video','video')]}
        with patch('bot.send_media_items',new_callable=AsyncMock) as send:
            await bot.send_download_result(context,'123',result,'Name','https://x.com/a/status/20')
            text=send.call_args.args[3]+''.join(call.kwargs['text'] for call in context.bot.send_message.call_args_list)
            self.assertEqual(text,result['post_text'])

    async def test_non_x_caption_preserved(self):
        with patch('bot.send_media_items',new_callable=AsyncMock) as send:
            await bot.send_download_result(NS(),'123',{'items':[]},'Name','https://youtube.com/watch?v=test')
            self.assertEqual(send.call_args.args[3],'From Name\nhttps://youtube.com/watch?v=test')

if __name__=='__main__': unittest.main()
