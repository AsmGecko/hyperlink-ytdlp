"""Mixcloud. yt-dlp only fetches here: searching and lists go through Mixcloud's own open API. A mix is
keyed user~slug, which makes a file name."""
import json
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlsplit

from hyperlink.api import register

from .source import BUSY, HITS, NO_CONNECTION, YtDlp

API = 'https://api.mixcloud.com'


@register
class Mixcloud(YtDlp):
    kind, label, host = 'mixcloud', 'Mixcloud', 'mixcloud.com'
    about = 'Mixes from Mixcloud in the deck\'s SEARCH, at its low quality (about 70 kbit/s).'
    colour, tag = 'blue', 'MC'

    def grade(self, entry):
        return 2                        # for the sound

    def search(self, text):
        found = self.call('%s/search/?%s' % (API, urlencode({'q': text, 'type': 'cloudcast', 'limit': HITS})))
        return self.tracks(map(entry_of, found['data']))

    def link(self, key):
        return 'https://www.mixcloud.com/%s/' % key.replace('~', '/')

    def listed(self, url):
        return self.take(url, [self.mixes(url)])

    def mixes(self, url):
        page = '%s/%s/?limit=100' % (API, '/'.join(endpoint(url)[0]))
        while page:
            got = self.call(page)
            yield from map(entry_of, got['data'])
            page = got.get('paging', {}).get('next')

    def newest_first(self, url):
        return endpoint(url)[0][1] != 'playlists'

    def list_title(self, url):
        mixes, owner = endpoint(url)
        name = self.call('%s/%s/' % (API, '/'.join(owner)))['name']
        return name if mixes[-1] == 'cloudcasts' else '%s (%s)' % (name, mixes[-1])

    def call(self, url):
        try:
            with urllib.request.urlopen(url, timeout=15) as reply:
                return json.load(reply)
        except urllib.error.HTTPError as error:
            raise RuntimeError(BUSY % self.label if error.code == 429
                               else '%s answers %d' % (self.label, error.code)) from None
        except (OSError, ValueError):
            raise RuntimeError(NO_CONNECTION % self.label) from None


def entry_of(mix):
    return {'id': mix['key'].strip('/').replace('/', '~'), 'title': mix['name'], 'uploader': mix['user']['name'],
            'duration': mix.get('audio_length'), 'view_count': mix.get('play_count')}


def endpoint(url):
    """Where the API has what a link shows, and whose it is: a user's page is their uploads, a playlist
    its mixes, favorites and listens are as they are."""
    parts = urlsplit(url).path.strip('/').split('/')
    if len(parts) == 1 or parts[1:] == ['uploads']:
        return parts[:1] + ['cloudcasts'], parts[:1]
    if parts[1] == 'playlists' and len(parts) == 3:
        return parts + ['cloudcasts'], parts
    if parts[1:] in (['favorites'], ['listens']):
        return parts, parts[:1]
    raise RuntimeError('that link is no list of mixes')
