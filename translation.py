"""On-demand Google web translation; no credentials or message logging."""
import json
import re
import subprocess


def translate_text(text, target='en'):
    if not re.fullmatch(r'[a-z]{2,3}(?:-[A-Za-z]{2,4})?', target):
        raise ValueError('Use a language code, for example en, am, ar or fr.')
    if not text.strip() or len(text) > 4500:
        raise ValueError('Please provide between 1 and 4,500 characters to translate.')
    # Send text via stdin, never command-line arguments. Curl's IPv4 transport
    # works on this VPS; Google's web endpoint rejects the Python HTTP client.
    command = ['curl', '-4', '--silent', '--fail', '--max-time', '25',
               '--connect-timeout', '5', '--max-filesize', '1000000', '--get',
               'https://translate.googleapis.com/translate_a/single',
               '--data-urlencode', 'client=gtx', '--data-urlencode', 'sl=auto',
               '--data-urlencode', 'tl='+target, '--data-urlencode', 'dt=t',
               '--data-urlencode', 'q@-']
    try:
        result = subprocess.run(command, input=text.encode('utf-8'), stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=30, check=True)
        payload = json.loads(result.stdout)
        translated = ''.join(segment[0] for segment in payload[0] if segment and isinstance(segment[0], str)).strip()
    except (subprocess.SubprocessError, OSError, ValueError, IndexError, KeyError, TypeError):
        raise ValueError('Translation is temporarily unavailable or the language code is unsupported. Please try again shortly.') from None
    if not translated: raise ValueError('No translation was returned. Please try again shortly.')
    return translated
