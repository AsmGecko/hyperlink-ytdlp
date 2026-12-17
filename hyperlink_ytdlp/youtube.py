"""YouTube. Searched on YouTube Music first (ytmusicapi), which tells a song from a video and knows its
artist and album, and below that on YouTube itself for what it lacks: remixes, bootlegs, sets. Both
name a track by its video id, so yt-dlp fetches either."""
import contextlib
import functools
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from hyperlink.api import has, register, words

from .source import HITS, YtDlp

TOP = 10                                # an artist's top songs in SEARCH
MUSIC_TIMEOUT = 5                       # seconds YouTube Music may take to answer; a deck waits on it
SUGGEST_TIMEOUT = 2                     # and for its suggestions, which are no use later
# YouTube Music's kinds of video as stars: the song as released, an artist's own video
RATINGS = {'MUSIC_VIDEO_TYPE_ATV': 5, 'MUSIC_VIDEO_TYPE_OMV': 4, 'MUSIC_VIDEO_TYPE_OFFICIAL_SOURCE_MUSIC': 4}
GONE = ('[Private video]', '[Deleted video]')       # what a list has where a video was
# words in a title that say it is no music, unless they are typed
NO_MUSIC = ('reaction', 'reacts', 'tutorial', 'type beat', 'interview', 'trailer')


@register
class YouTube(YtDlp):
    kind, label, host = 'youtube', 'YouTube', 'youtube.com'
    about = 'YouTube and YouTube Music in the deck\'s SEARCH. A track downloads when you load it.'
    colour, tag = 'red', 'YT'
    url, extractor = 'https://www.youtube.com/watch?v=%s', 'Youtube'
    quick = 'bestaudio[ext=m4a]/bestaudio'          # AAC, which decodes in half the time of Opus and sounds a little less

    def __init__(self, name, root, **options):
        super().__init__(name, root, **options)
        self.lock = threading.Lock()
        self.idle = []                      # the clients of YouTube Music nobody uses now
        self.typing, self.typist = threading.Lock(), None       # the one kept for suggestions

    # -- YouTube ------------------------------------------------------------------

    def runs(self, ydl, url):
        return ((e for e in run if e.get('title') not in GONE) for run in super(YouTube, self).runs(ydl, url))

    def newest_first(self, url):
        """A channel; a playlist is as its owner put it."""
        link = urlsplit(url)
        return 'list=' not in link.query and not link.path.startswith(('/playlist', '/watch'))

    def artist(self, entry):
        return re.sub(r'( - Topic|VEVO)$', '', super().artist(entry))

    def grade(self, entry):
        """A Topic channel has the songs as released; an artist's VEVO channel or official audio comes close."""
        channel = super().artist(entry)
        if channel.endswith(' - Topic'):
            return 5
        return 4 if channel.endswith('VEVO') or has(words(entry.get('title') or ''), 'official audio') else 2

    def videos(self, text):
        """The hits of YouTube's own search."""
        found = self.session(lambda ydl: ydl.extract_info('ytsearch%d:%s' % (HITS, text), download=False),
                             extract_flat='in_playlist')
        typed = words(text)
        return [item for item in self.tracks(found.get('entries') or [])
                if not any(has(words(item.name), word) and not has(typed, word) for word in NO_MUSIC)]

    def search(self, text):
        """YouTube Music's songs, then YouTube's own hits; one of the two is enough."""
        with ThreadPoolExecutor(1) as pool:
            videos = pool.submit(self.videos, text)
            songs = []
            with contextlib.suppress(Exception), self.music() as music:     # it changes without notice
                songs = self.songs(music.search(text, filter='songs'))
            try:
                more = videos.result()
            except RuntimeError:
                if not songs:
                    raise
                more = []
        keys = {item.key for item in songs}
        return songs + [item for item in more if item.key not in keys]

    # -- YouTube Music ------------------------------------------------------------

    @contextlib.contextmanager
    def music(self):
        """A client for one use, as no two threads share one. Kept for the next: a new one first asks for
        YouTube Music's page, half a second on the box."""
        with self.lock:
            client = self.idle.pop() if self.idle else None
        client = client or new_client(MUSIC_TIMEOUT)
        try:
            yield client
        finally:
            with self.lock:
                self.idle.append(client)

    def songs(self, rows):
        """YouTube Music's rows as tracks, of those it plays here."""
        return [self.song(row) for row in rows if row.get('videoId') and row.get('isAvailable', True) is not False]

    def song(self, row):
        artist = ', '.join(a['name'] for a in row.get('artists') or [] if a.get('name'))
        rating = RATINGS.get(row.get('videoType')) or self.grade({'title': row.get('title'), 'uploader': artist})
        return self.item(row['videoId'], row.get('title'), artist=artist, album=(row.get('album') or {}).get('name') or '',
                         duration=int(row.get('duration_seconds') or 0), plays=views(row.get('views')), rating=rating)

    def suggest(self, text):
        """The phrases YouTube Music suggests (carl: carly rae jepsen, carl cox), and the artists and songs it
        shows with them. Those come through ytmusicapi's own parser, which is no public interface.
        All letters share a client: a second one would be a second late while the first is being made."""
        from ytmusicapi.parsers.search import parse_search_result
        with self.typing:
            self.typist = self.typist or new_client(SUGGEST_TIMEOUT)
            got = self.typist._send_request('music/get_search_suggestions', {'input': text})
        phrases = [''.join(run['text'] for run in row['suggestion']['runs'])
                   for row in within(got, 'searchSuggestionRenderer')]
        try:
            rows = [parse_search_result(row, None, None) for row in within(got, 'musicResponsiveListItemRenderer')]
        except (KeyError, IndexError, TypeError):       # it changes without notice: the phrases still do
            rows = []
        artists = [row['artist'] for row in rows if row.get('resultType') == 'artist' and row.get('artist')]
        return (phrases + artists,
                self.songs(row for row in rows if row.get('resultType') in ('song', 'video')))

    def top(self, text):
        """An artist's top songs under a heading, when YouTube Music's first hit is the artist a text names."""
        with self.music() as music:
            first = next(iter(music.search(text)), {})
            named = (first.get('artists') or [{}])[0]
            name, channel = first.get('artist') or named.get('name', ''), first.get('browseId') or named.get('id')
            if (first.get('category') != 'Top result' or first.get('resultType') != 'artist' or not channel
                    or words(name) != words(text)):
                return []
            songs = music.get_artist(channel).get('songs') or {}
            # the playlist behind them has their lengths, the artist's page not
            best = (music.get_playlist(songs['browseId'], limit=TOP)['tracks'] if songs.get('browseId')
                    else songs.get('results', []))
        return ['%s: top songs' % name] + self.songs(best)[:TOP]


def new_client(timeout):
    import requests
    from ytmusicapi import YTMusic
    session = requests.Session()
    session.request = functools.partial(session.request, timeout=timeout)
    return YTMusic(requests_session=session)


def within(got, name):
    """Every `name` in an answer, however deep: YouTube Music lays suggestions out in another way for
    one visitor in so many, and a client stays the visitor it is."""
    for key, value in got.items() if isinstance(got, dict) else enumerate(got) if isinstance(got, list) else ():
        if key == name:
            yield value
        else:
            yield from within(value, name)


def views(text):
    """YouTube Music's count of views as a number: 87M is 87000000."""
    found = re.fullmatch(r'([0-9.]+)([KMB]?)', (text or '').replace(',', ''))
    return int(float(found.group(1)) * {'': 1, 'K': 1e3, 'M': 1e6, 'B': 1e9}[found.group(2)]) if found else 0
