"""Public X post metadata and deterministic, screenshot-style text cards."""
import html
import io
import re
from functools import lru_cache
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps

X_HOSTS = {'x.com', 'twitter.com'}
HEADERS = {'User-Agent': 'TelegramMediaForwardBot/1.0 (public post previews)'}


def x_post_id(url):
    parsed = urlparse(url)
    host = (parsed.hostname or '').lower()
    if not any(host == h or host.endswith('.' + h) for h in X_HOSTS):
        return None
    match = re.search(r'/(?:[^/]+/status|i/status|i/web/status)/(\d+)(?:/|$)', parsed.path)
    return match.group(1) if match else None


def public_json(url, params=None):
    with requests.get(url, params=params, headers=HEADERS, timeout=15, stream=True) as response:
        response.raise_for_status()
        content = bytearray()
        for chunk in response.iter_content(65536):
            content.extend(chunk)
            if len(content) > 2 * 1024 * 1024:
                raise ValueError('Post metadata is too large.')
        import json
        return json.loads(content)


class EmbedText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_post = False
        self.parts = []
    def handle_starttag(self, tag, attrs):
        if tag == 'p': self.in_post = True
        elif tag == 'br' and self.in_post: self.parts.append('\n')
    def handle_endtag(self, tag):
        if tag == 'p': self.in_post = False
    def handle_data(self, data):
        if self.in_post: self.parts.append(data)


def clean_post_text(text, post_id):
    text = html.unescape(str(text or ''))
    # Strip embedded media shortcuts and the original post URL, not unrelated links.
    text = re.sub(r'https?://(?:pic\.twitter\.com)/\S+', '', text)
    text = re.sub(r'https?://(?:www\.)?(?:x|twitter)\.com/[^\s/]+/status/' + re.escape(post_id) + r'(?!\d)(?:/[^\s?]*)?(?:\?\S*)?', '', text)
    return text.strip()


def fetch_x_post(url):
    post_id = x_post_id(url)
    if not post_id:
        raise ValueError('Send a link to an individual X post.')
    try:
        data = public_json('https://api.fxtwitter.com/status/' + post_id)
        post = data.get('tweet')
        if data.get('code') != 200 or not isinstance(post, dict):
            raise ValueError('X post unavailable')
        # Do not render another post if an upstream cache returns mismatched metadata.
        if str(post.get('id')) != post_id:
            raise ValueError('X post metadata mismatch')
        text = clean_post_text(post.get('text'), post_id)
        raw = post.get('raw_text') or {}
        for facet in raw.get('facets', []) if isinstance(raw, dict) else []:
            if not isinstance(facet, dict): continue
            if facet.get('type') == 'media' and facet.get('original'):
                text = text.replace(facet['original'], '')
        post['text'] = text.strip()
        post['metadata_source'] = 'FxEmbed'
        return post
    except (requests.RequestException, ValueError, TypeError):
        # X's official embed endpoint still supplies text when the rich API is unavailable.
        try:
            data = public_json('https://publish.twitter.com/oembed', {
                'url': 'https://twitter.com/i/status/' + post_id, 'omit_script': 'true', 'dnt': 'true',
            })
            parser = EmbedText()
            parser.feed(data['html'])
            text = clean_post_text(''.join(parser.parts), post_id)
            if not text: raise ValueError('No post text available')
            return {'id': post_id, 'text': text, 'author': {
                'name': data.get('author_name', 'X user'),
                'screen_name': urlparse(data.get('author_url', '')).path.strip('/'),
            }, 'media_unknown': True, 'metadata_source': 'X embed'}
        except (requests.RequestException, ValueError, KeyError, TypeError):
            raise ValueError('I could not read this X post. It may be private, deleted or temporarily unavailable.') from None


@lru_cache(maxsize=32)
def font(size, bold=False):
    name = 'DejaVuSans-Bold.ttf' if bold else 'DejaVuSans.ttf'
    sans = 'LiberationSans-Bold.ttf' if bold else 'LiberationSans-Regular.ttf'
    arial = 'Arial Bold.ttf' if bold else 'Arial.ttf'
    for path in [Path('/usr/share/fonts/truetype/liberation2') / sans, Path('/usr/share/fonts/truetype/liberation') / sans, Path('/System/Library/Fonts/Supplemental') / arial, Path('/usr/share/fonts/truetype/dejavu') / name, Path('/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf')]:
        if path.exists(): return ImageFont.truetype(str(path), size)
    return ImageFont.load_default(size=size)


def wrapped_lines(text, face, width):
    lines = []
    for paragraph in text.split('\n'):
        if not paragraph:
            lines.append('')
            continue
        current = ''
        for word in re.findall(r'\S+\s*', paragraph):
            if current and face.getlength(current + word) > width:
                lines.append(current.rstrip()); current = ''
            for char in word:
                if current and face.getlength(current + char) > width:
                    lines.append(current.rstrip()); current = ''
                current += char
        lines.append(current.rstrip())
    return lines or ['']


def compact_count(value):
    if not isinstance(value, (int, float)) or value < 0: return None
    for divisor, suffix in [(1_000_000,'M'),(1_000,'K')]:
        if value >= divisor: return f'{value/divisor:.1f}'.rstrip('0').rstrip('.') + suffix
    return str(int(value))


def fetch_avatar(url):
    parsed = urlparse(url or '')
    # Only retrieve public profile images from X's image CDN, without redirects.
    if parsed.scheme != 'https' or parsed.hostname != 'pbs.twimg.com' or parsed.username:
        return None
    try:
        with requests.get(url, headers=HEADERS, timeout=8, stream=True, allow_redirects=False) as response:
            if response.status_code != 200: return None
            content=bytearray()
            for chunk in response.iter_content(16384):
                content.extend(chunk)
                if len(content) > 2 * 1024 * 1024: return None
        with Image.open(io.BytesIO(content)) as image:
            if image.width * image.height > 4_000_000: return None
            return ImageOps.fit(image.convert('RGB'), (88,88))
    except (requests.RequestException, OSError, ValueError):
        return None


def ellipsize(text, face, width):
    if face.getlength(text) <= width: return text
    while text and face.getlength(text + '…') > width: text=text[:-1]
    return text+'…'


def render_x_cards(post, directory):
    """Use only observed metadata; never invent verification badges or statistics."""
    width, padding, line_height = 1080, 48, 51
    body_font, name_font, meta_font = font(37), font(31,True), font(26)
    lines=wrapped_lines(post.get('text') or '(No post text)',body_font,width-2*padding)
    chunks=[lines[i:i+24] for i in range(0,len(lines),24)]
    if len(chunks)>10:
        raise ValueError('This X post is too long to render as cards.')
    author=post.get('author') or {}
    avatar=fetch_avatar(author.get('avatar_url'))
    timestamp=''
    if isinstance(post.get('created_timestamp'),(int,float)):
        try: timestamp=datetime.fromtimestamp(post['created_timestamp'],timezone.utc).strftime('%I:%M %p · %b %d, %Y · UTC').lstrip('0')
        except (ValueError,OverflowError,OSError): pass
    paths=[]
    for index,chunk in enumerate(chunks):
        body_y=174
        footer_y=body_y+line_height*len(chunk)+30
        image=Image.new('RGB',(width,footer_y+154),'#000000')
        draw=ImageDraw.Draw(image)
        draw.rectangle((0,0,width-1,image.height-1),outline='#2F3336',width=2)
        if avatar:
            mask=Image.new('L',(88,88),0); ImageDraw.Draw(mask).ellipse((0,0,87,87),fill=255)
            image.paste(avatar,(padding,42),mask)
        else:
            draw.ellipse((padding,42,padding+88,130),fill='#2F3336')
            draw.text((padding+29,62),(author.get('name') or 'X')[0],font=name_font,fill='#71767B')
        draw.text((154,43),ellipsize(author.get('name') or 'X user',name_font,760),font=name_font,fill='#E7E9EA')
        draw.text((154,87),'@'+(author.get('screen_name') or 'unknown'),font=meta_font,fill='#71767B')
        draw.line((978,48,1019,100),fill='#E7E9EA',width=6)
        draw.line((1019,48,978,100),fill='#E7E9EA',width=3)
        if post.get('replying_to'):
            draw.text((padding,139),'Replying to @'+str(post['replying_to']),font=font(22),fill='#71767B')
        for n,line in enumerate(chunk):
            draw.text((padding,body_y+n*line_height),line,font=body_font,fill='#E7E9EA')
        date_text=timestamp
        views=compact_count(post.get('views'))
        if views is not None: date_text += (' · ' if date_text else '') + views+' Views'
        if date_text: draw.text((padding,footer_y),date_text,font=font(24),fill='#71767B')
        draw.line((padding,footer_y+48,width-padding,footer_y+48),fill='#2F3336',width=2)
        stats=[]
        for key,label in [('replies','Replies'),('retweets','Reposts'),('likes','Likes'),('bookmarks','Bookmarks')]:
            count=compact_count(post.get(key))
            if count is not None: stats.append(count+' '+label)
        draw.text((padding,footer_y+65),'     '.join(stats),font=font(22),fill='#71767B')
        footer='Post preview' + (f' · {index+1}/{len(chunks)}' if len(chunks)>1 else '')
        draw.text((padding,footer_y+114),footer,font=font(18),fill='#8B98A5')
        path=str(Path(directory)/f'x-post-{index+1}.png')
        image.save(path)
        paths.append((path,'image'))
    return paths
