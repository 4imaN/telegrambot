import unittest
from unittest.mock import patch, MagicMock
import requests
import bot
import reddit_posts as reddit

class RedditTests(unittest.TestCase):
    def test_normalize_posts(self):
        for url in ['https://old.reddit.com/r/aww/comments/abc123/title/', 'https://redd.it/abc123', 'https://www.reddit.com/gallery/abc123', 'https://reddit.com/comments/abc123']:
            self.assertEqual(reddit.normalize_reddit_url(url,lambda u:None),'https://www.reddit.com/comments/abc123')
    def test_host_spoofing(self):
        for url in ['https://reddit.com.evil.test/comments/abc', 'https://notreddit.com/a', 'https://reddit.com@evil.test/a']:
            self.assertFalse(reddit.is_reddit_url(url))
    def test_feed_rejected(self):
        with self.assertRaisesRegex(ValueError,'individual'):
            reddit.normalize_reddit_url('https://reddit.com/r/aww/',lambda u:None)
    def test_share_redirect_revalidated(self):
        response=MagicMock(); response.is_redirect=True
        response.headers={'Location':'http://127.0.0.1/internal'}
        validate=MagicMock(side_effect=[None,ValueError('private')])
        with patch('reddit_posts.requests.get') as get:
            get.return_value.__enter__.return_value=response
            with self.assertRaisesRegex(ValueError,'private'):
                reddit.normalize_reddit_url('https://reddit.com/r/aww/s/share123',validate)
        self.assertEqual(validate.call_count,2)
    def test_gallery_order_and_unescape(self):
        post={'gallery_data':{'items':[{'media_id':'b'},{'media_id':'a'}]},'media_metadata':{
          'a':{'status':'valid','s':{'u':'https://i.redd.it/a.jpg'}},
          'b':{'status':'valid','s':{'u':'https://preview.redd.it/b.jpg?a=1&amp;b=2'}}}}
        self.assertEqual(reddit.reddit_image_urls(post),['https://preview.redd.it/b.jpg?a=1&b=2','https://i.redd.it/a.jpg'])
    def test_gallery_unsafe_url(self):
        post={'gallery_data':{'items':[{'media_id':'a'}]},'media_metadata':{'a':{'status':'valid','s':{'u':'http://127.0.0.1/a.jpg'}}}}
        with self.assertRaises(ValueError):reddit.reddit_image_urls(post)
    def test_gallery_limit(self):
        with self.assertRaisesRegex(ValueError,'10 items'):
            reddit.reddit_image_urls({'gallery_data':{'items':[{}]*11}})
    def test_crosspost_image(self):
        self.assertEqual(reddit.reddit_image_urls({'crosspost_parent_list':[{'url':'https://i.redd.it/a.jpg'}]}),['https://i.redd.it/a.jpg'])
    def test_images_skip_video_extractor(self):
        with patch('bot.normalize_reddit_url',return_value='https://www.reddit.com/comments/abc'),patch('bot.fetch_reddit_post',return_value={'url':'https://i.redd.it/a.jpg'}),patch('bot.download_media',return_value=('/tmp/a.jpg','image')),patch('bot.download_extractor_media') as extract:
            self.assertEqual(bot.process_reddit_post('url')['items'],[('/tmp/a.jpg','image')]);extract.assert_not_called()
    def test_video_route(self):
        with patch('bot.normalize_reddit_url',return_value='https://www.reddit.com/comments/abc'),patch('bot.fetch_reddit_post',return_value={'is_video':True}),patch('bot.download_extractor_media',return_value=('/tmp',[('/tmp/v.mp4','video')])) as extract:
            self.assertEqual(bot.process_reddit_post('url')['items'],[('/tmp/v.mp4','video')]);extract.assert_called_once()
    def test_blocked_metadata_falls_back(self):
        with patch('bot.normalize_reddit_url',return_value='https://www.reddit.com/comments/abc'),patch('bot.fetch_reddit_post',side_effect=requests.HTTPError()),patch('bot.download_extractor_media',side_effect=bot.DownloadError('403')):
            with self.assertRaisesRegex(ValueError,'restricted by Reddit'):bot.process_reddit_post('url')
    def test_text_only_explanation(self):
        with patch('bot.normalize_reddit_url',return_value='https://www.reddit.com/comments/abc'),patch('bot.fetch_reddit_post',return_value={'is_self':True}):
            with self.assertRaisesRegex(ValueError,'text only'):bot.process_reddit_post('url')
