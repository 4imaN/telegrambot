"""Bounded public Reddit post lookup and media selection."""
import html
import json
import re
from urllib.parse import urlparse, urljoin
import requests

HEADERS = {'User-Agent': 'TelegramMediaForwardBot/1.0 (public Reddit media)'}
HOSTS = {'reddit.com', 'www.reddit.com', 'old.reddit.com', 'new.reddit.com',
         'm.reddit.com', 'np.reddit.com', 'redditmedia.com', 'www.redditmedia.com',
         'redd.it', 'v.redd.it', 'i.redd.it', 'preview.redd.it'}


def is_reddit_url(url):
    return (urlparse(url).hostname or '').lower() in HOSTS


def normalize_reddit_url(url, validate):
    for _ in range(6):
        validate(url)
        parsed = urlparse(url)
        host = (parsed.hostname or '').lower()
        if host not in HOSTS:
            raise ValueError('That Reddit link redirects outside Reddit. Send the original post link.')
        if host in {'i.redd.it', 'preview.redd.it'}:
            return url
        match = re.match(r'/(?:r/[^/]+/|user/[^/]+/)?comments/([a-z0-9]+)(?:/|$)', parsed.path, re.I)
        gallery = re.match(r'/gallery/([a-z0-9]+)(?:/|$)', parsed.path, re.I)
        short = re.fullmatch(r'/([a-z0-9]+)/?', parsed.path, re.I) if host == 'redd.it' else None
        if match or gallery or short:
            return 'https://www.reddit.com/comments/' + (match or gallery or short).group(1)
        if host == 'v.redd.it' and parsed.path.lower().endswith('.mp4'):
            return url
        if host != 'v.redd.it' and not re.fullmatch(r'/(?:r/[^/]+/)?s/[A-Za-z0-9]+/?', parsed.path):
            raise ValueError('Send an individual Reddit post, gallery or video link, not a subreddit feed.')
        with requests.get(url, headers=HEADERS, timeout=20, stream=True, allow_redirects=False) as response:
            if response.is_redirect:
                url = urljoin(url, response.headers['Location'])
                continue
            if response.status_code in {401, 403, 429}:
                raise ValueError('Reddit is restricting access from this server. Try the full public post link.')
            response.raise_for_status()
            raise ValueError('Could not resolve that Reddit share link. Send the full post link.')
    raise ValueError('That Reddit link redirects too many times.')


def fetch_reddit_post(url):
    with requests.get(url + '.json', params={'raw_json': 1}, headers=HEADERS,
                      timeout=20, stream=True, allow_redirects=False) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_content(65536):
            data.extend(chunk)
            if len(data) > 2 * 1024 * 1024:
                raise ValueError('Reddit post metadata is too large.')
    try:
        post = json.loads(data)[0]['data']['children'][0]['data']
        if str(post['id']).lower() != url.rsplit('/', 1)[-1].lower():
            raise ValueError('Reddit post metadata mismatch.')
        return post
    except (KeyError, IndexError, TypeError, json.JSONDecodeError):
        raise ValueError('Could not read that Reddit post.') from None


def reddit_image_urls(post):
    """Preserve gallery ordering and only accept Reddit's media CDN."""
    if post.get('crosspost_parent_list'):
        post = post['crosspost_parent_list'][0]
    media = post.get('media_metadata') or {}
    urls = []
    gallery = post.get('gallery_data', {}).get('items') or []
    if len(gallery) > 10:
        raise ValueError('Reddit galleries are limited to 10 items. Send an individual image instead.')
    if gallery:
        for item in gallery:
            entry = media.get(item.get('media_id'), {})
            source = entry.get('s') or {}
            url = source.get('mp4') or source.get('u') or source.get('gif')
            if entry.get('status') != 'valid' or not url:
                raise ValueError('Some images in this Reddit gallery are unavailable.')
            urls.append(html.unescape(url))
    else:
        url = html.unescape(post.get('url_overridden_by_dest') or post.get('url') or '')
        if urlparse(url).hostname in {'i.redd.it', 'preview.redd.it'}:
            urls.append(url)
    for url in urls:
        parsed = urlparse(url)
        if parsed.scheme != 'https' or parsed.hostname not in {'i.redd.it', 'preview.redd.it'} or parsed.username or parsed.port not in {None,443}:
            raise ValueError('Reddit returned an unsupported image address.')
    return urls
