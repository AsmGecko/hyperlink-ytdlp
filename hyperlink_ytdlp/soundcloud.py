"""SoundCloud. yt-dlp's own search asks again for every hit, and its lists leave out titles and artists,
so both go to SoundCloud's API through yt-dlp's extractor, which knows how to get in. That is no public
interface of yt-dlp's and may change."""
from urllib.parse import urlsplit

from hyperlink.api import register

from .source import HITS, YtDlp

AT_ONCE = 50                            # tracks the API gives in one request


@register
class SoundCloud(YtDlp):
    kind, label, host = 'soundcloud', 'SoundCloud', 'soundcloud.com'
    about = 'SoundCloud in the deck\'s SEARCH. A track downloads when you load it.'
    colour, tag = 'yellow', 'SC'        # orange is too near red on a deck
    url, extractor = 'https://api.soundcloud.com/tracks/%s', 'Soundcloud'
    best = 'bestaudio[ext=mp3]/bestaudio[ext=m4a]'

    def search(self, text):
        return self.tracks(self.session(
            lambda ydl: playable(self.call(ydl, 'search/tracks', q=text, limit=HITS).get('collection') or [])))

    def newest_first(self, url):
        """A user's tracks, reposts and likes; a set is as its owner put it."""
        parts = urlsplit(url).path.strip('/').split('/')
        return len(parts) == 1 or parts[1] in ('tracks', 'reposts', 'likes')

    def details(self, entries):
        """Also leaves out the tracks that are gone there."""
        ids = [entry['id'] for entry in entries]

        def ask(ydl):
            return {entry['id']: entry for at in range(0, len(ids), AT_ONCE)
                    for entry in playable(self.call(ydl, 'tracks', ids=','.join(ids[at:at + AT_ONCE])))}
        known = self.session(ask)
        return [known[i] for i in ids if i in known]

    def call(self, ydl, what, **query):
        api = ydl.get_info_extractor(self.extractor)
        api.initialize()
        return api._call_api(api._API_V2_BASE + what, what, headers=api._HEADERS, query=query)


def playable(found):
    """The tracks in an answer of the API as entries. Left out: those with a preview only or blocked here,
    and those streamed only encrypted (most of what a label put there), which yt-dlp cannot fetch."""
    return [{'id': str(t['id']), 'title': t['title'], 'uploader': t['user']['username'],
             'duration': t['duration'] / 1000, 'view_count': t.get('playback_count')}
            for t in found if t and t.get('policy') not in ('SNIP', 'BLOCK')
            and any('encrypted' not in (s.get('format') or {}).get('protocol', '')
                    for s in (t.get('media') or {}).get('transcodings') or [])]
