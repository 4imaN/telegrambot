import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch, MagicMock
import bot
import translation

class TranslationTests(unittest.TestCase):
    def test_validation(self):
        for text, target in [('', 'en'), ('a'*4501, 'en'), ('hi', '../')]:
            with self.assertRaises(ValueError): translation.translate_text(text,target)
    def test_response_and_boundaries(self):
        result=NS(stdout=b'[[["Hello","bonjour",null,null]],null,"fr"]')
        with patch('translation.subprocess.run',return_value=result) as run:
            self.assertEqual(translation.translate_text('bonjour'), 'Hello')
            self.assertIn('tl=en',run.call_args.args[0])
            self.assertNotIn('bonjour',run.call_args.args[0])
            self.assertEqual(run.call_args.kwargs['input'],b'bonjour')
            self.assertIn('--max-filesize',run.call_args.args[0])
    def test_empty_response(self):
        with patch('translation.subprocess.run',return_value=NS(stdout=b'not translated')):
            with self.assertRaises(ValueError): translation.translate_text('bonjour')

class CommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_reply_caption_default(self):
        message=NS(reply_to_message=NS(text=None,caption='bonjour'),reply_text=AsyncMock())
        context=NS(args=[],application=NS(bot_data={}))
        with patch('bot.translate_text',return_value='hello') as translate:
            await bot.translate_command(NS(effective_message=message),context)
            translate.assert_called_once_with('bonjour','en')
        message.reply_text.assert_awaited_once_with('hello',disable_web_page_preview=True)
    async def test_target_inline(self):
        message=NS(reply_to_message=None,reply_text=AsyncMock())
        with patch('bot.translate_text',return_value='translated') as translate:
            await bot.translate_command(NS(effective_message=message),NS(args=['am','hello'],application=NS(bot_data={})))
            translate.assert_called_once_with('hello','am')
