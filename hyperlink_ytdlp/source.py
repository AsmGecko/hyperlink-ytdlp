"""What the three have in common: yt-dlp searches, reads lists and downloads. Each kind says in its
own module where its tracks are and what yt-dlp leaves out."""
import contextlib
import io
import itertools
import json
import os
import re
import shutil
import tempfile
import threading
import urllib.request
from urllib.parse import urlsplit

from hyperlink.api import RATE, Item, Option, Source, load, save

from .lists import Lists

HITS = 10                               # asked of a search
PICTURE = 300                           # pixels wide a track's picture should be, when there is one that small
PICTURE_MAX = 1 << 20
BUSY, NO_CONNECTION = '%s answers too many requests, try again later', 'no connection to %s'
# yt-dlp reads a download in blocks that start at 1 KB for every fragment of a stream, and writes out its
# progress after each, shown or not: half the time of a download on the box. A fragment in one block
BLOCK = 1 << 20
INDEX = 'index.json'                    # in the source's data: what was fetched
INDEXING = threading.Lock()             # a source and the one that takes its place write the same index


class Quiet:
    """yt-dlp's log: what goes wrong comes back as an exception."""

    def debug(self, text):
        pass

    warning = error = debug


def short(error, label):
    """A yt-dlp error as one plain line."""
    from yt_dlp.networking.exceptions import HTTPError, TransportError
    cause = error.exc_info[1] if getattr(error, 'exc_info', None) else None
    if isinstance(cause, HTTPError) and cause.status == 429:
        return BUSY % label
    if isinstance(cause, TransportError):
        return NO_CONNECTION % label
    text = re.sub(r'\x1b\[[0-9;]*m', '', str(error)).split('\n')[0]
    text = re.sub(r'^ERROR: (\[[^\]]+\] )?(\S+: )?', '', text)
    return re.split(r' \(caused by |; please report ', text)[0][:200]


def save_picture(thumbnails, path):
    """The smallest JPEG that is PICTURE wide, else the best one. An extra, so it never fails a fetch."""
    jpegs = [t for t in thumbnails or [] if urlsplit(t.get('url') or '').path.lower().endswith(('.jpg', '.jpeg'))]
    if not jpegs:
        return
    wide = [t for t in jpegs if (t.get('width') or 0) >= PICTURE]
    best = min(wide, key=lambda t: t['width']) if wide else jpegs[-1]
    with contextlib.suppress(Exception):
        with urllib.request.urlopen(best['url'], timeout=15) as reply:
            data = reply.read(PICTURE_MAX + 1)
        if data[:2] == b'\xff\xd8' and len(data) <= PICTURE_MAX:
            save(path, data, backup=False)


class YtDlp(Source):
    remote = downloads = True
    options = {'cookies': Option('cookies.txt', 'For private likes and playlists: export the cookies of the website as a '
                                 'cookies.txt with a browser extension.', file=True)}
    lists = {}
    host = ''                           # where its links point
    url = ''                            # a track's page, by its key
    extractor = ''                      # yt-dlp's name for one track of it
    best = 'bestaudio'                  # yt-dlp's format to fetch
    quick = ''                          # and the one that loads quickest, when that is another
    details = None                      # details(entries) of a kind whose lists leave out titles: the entries with them

    def __init__(self, name, root, **options):
        super().__init__(name, root, **options)
        os.makedirs(root, exist_ok=True)
        self.index = load(os.path.join(self.data, INDEX)) or {}      # key -> the fields of the Item of a fetched track
        self.read = Lists(os.path.join(self.data, 'lists'))

    def session(self, use, **options):
        """What use() makes of a YoutubeDL of its own: to share one between threads is not documented to work."""
        import yt_dlp                           # here and not at the top: it takes long to load
        with contextlib.suppress(Exception):    # a yt-dlp that changed inside solves the puzzles itself, slower
            from . import puzzles               # noqa: F401 (registers itself with yt-dlp)
        options = {'quiet': True, 'no_warnings': True, 'noprogress': True, 'logger': Quiet(), 'socket_timeout': 15,
                   'js_runtimes': {'deno': {}, 'node': {}}, **options}
        if self.cookies:
            # as text: it would write a file back at every close. Without this first line it takes none of it
            options['cookiefile'] = io.StringIO('# Netscape HTTP Cookie File\n' + self.cookies)
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                return use(ydl)
        except yt_dlp.utils.YoutubeDLError as error:
            raise RuntimeError(short(error, self.label)) from None

    # -- tracks -------------------------------------------------------------------

    def item(self, key, name='', **known):
        """A track as it was found, or as it was fetched when its file is still there."""
        fetched = self.index.get(key)
        if fetched and self.has(fetched):
            return Item(key, **{**known, **fetched})
        return Item(key, name or key, **known)

    def has(self, fetched):
        return os.path.exists(os.path.join(self.root, fetched['path']))

    def tracks(self, entries):
        """Entries as yt-dlp gives them, without what is being broadcast."""
        return [self.item(str(e['id']), e.get('title'), artist=self.artist(e), duration=int(e.get('duration') or 0),
                          plays=int(e.get('view_count') or 0), rating=self.grade(e))
                for e in entries if e.get('live_status') not in ('is_live', 'is_upcoming')]

    def artist(self, entry):
        return entry.get('uploader') or entry.get('channel') or ''

    def grade(self, entry):
        """How close a track is to the song as released, 1 to 5 (Item.rating)."""
        return 3

    def browse(self, key=''):
        """The top has the lists as folders, and every fetched track."""
        if key:
            return self.listed(key) if key in self.lists else []
        fetched = [self.item(k) for k, entry in list(self.index.items()) if self.has(entry)]
        return ([Item(url, title, folder=True) for url, title in self.lists.items()]
                + sorted(fetched, key=lambda item: item.name.lower()))

    # -- lists --------------------------------------------------------------------

    def refresh(self):
        self.read.refresh(self.lists)

    def stored(self):
        kept = {url: self.read.kept(url) for url in self.lists}
        return {url: (self.tracks(entries), at) for url, (entries, at) in kept.items() if at}

    def listed(self, url):
        return self.session(lambda ydl: self.take(url, self.runs(ydl, url)))

    def take(self, url, runs):
        """The tracks of a list, of which runs gives the entries (Lists.read)."""
        entries = self.read.read(url, runs, self.newest_first(url), self.details, lambda count: self.reading(url, count))
        self.read.forget(self.lists)
        return self.tracks(entries)

    def runs(self, ydl, url):
        """The runs of tracks behind a link, from yt-dlp's flat listing: a request for a page of them, none
        per track."""
        found = ydl.extract_info(url, download=False, process=False)
        while found.get('_type') in ('url', 'url_transparent'):     # a link that stands for another
            found = ydl.extract_info(found['url'], download=False, process=False)
        return ((e for e in run if e.get('ie_key') == self.extractor) for run in flat(found))

    def newest_first(self, url):
        """Whether what is new in a list is at its top."""
        return False

    def title(self, url):
        try:
            link = urlsplit(url)
            ours = link.scheme in ('http', 'https') and ('.' + (link.hostname or '')).endswith('.' + self.host)
        except ValueError:
            ours = False
        if not ours:
            raise RuntimeError('that is not a link to %s' % self.label)
        return self.list_title(url)

    def list_title(self, url):
        found = self.session(lambda ydl: ydl.extract_info(url, download=False), extract_flat='in_playlist', playlistend=1)
        if found.get('_type') != 'playlist':
            raise RuntimeError('that link is one track, not a list')
        return found.get('title') or url

    def file(self, option, text):
        """The rows of a cookies.txt that are cookies: seven fields with tabs between, the fifth when it
        expires. yt-dlp prints a row it cannot read, value and all, so the rest is left out."""
        rows = ''.join(line + '\n' for line in text.splitlines()
                       if line.count('\t') == 6 and re.fullmatch(r'([0-9]+(\.[0-9]+)?)?', line.split('\t')[4]))
        if not rows:
            raise RuntimeError('that is no cookies.txt as a browser exports it (the Netscape format)')
        return rows

    # -- fetching -----------------------------------------------------------------

    def link(self, key):
        return self.url % key

    def wanted(self, downloads):
        """yt-dlp's options for a track kept as downloads says."""
        if downloads == 'small':
            return {'format': self.best,
                    'postprocessors': [{'key': 'FFmpegExtractAudio', 'preferredcodec': 'mp3', 'preferredquality': '320'}],
                    'postprocessor_args': {'extractaudio': ['-ar', str(RATE)]}}
        return {'format': downloads == 'fast' and self.quick or self.best}

    def fetch(self, item, progress, downloads='best'):
        if not shutil.which('ffmpeg'):
            raise RuntimeError('ffmpeg is not installed, and %s needs it' % self.label)

        def hook(told):
            total = told.get('total_bytes') or told.get('total_bytes_estimate')
            if told['status'] == 'downloading' and total:
                progress(min(told.get('downloaded_bytes', 0) / total, 1.0))

        def found(info, *, incomplete):     # asked once more when it knows where the audio is
            if not incomplete:
                progress(0.0)

        # in a folder of its own, so a deck sees the track once it is whole
        with tempfile.TemporaryDirectory(prefix='fetch-', dir=self.data) as folder:
            got = self.session(lambda ydl: ydl.extract_info(self.link(item.key), download=True),
                               paths={'home': folder}, outtmpl='%(id)s.%(ext)s', progress_hooks=[hook], match_filter=found,
                               buffersize=BLOCK, noresizebuffer=True, **self.wanted(downloads))
            whole = got['requested_downloads'][0]['filepath']
            path = item.key + os.path.splitext(whole)[1]
            full = os.path.join(self.root, path)
            os.replace(whole, full)
        save_picture(got.get('thumbnails'), os.path.join(self.root, item.key + '.jpg'))
        bitrate = int(got.get('abr') or got.get('tbr') or 0)        # what was sent, whatever we made of it
        self.remember(item, path=path, size=os.path.getsize(full), bitrate=bitrate)
        return path, {'bitrate': bitrate}

    def remember(self, item, **fetched):
        """Put a fetched track in the index, and leave out those whose file made room since."""
        file = os.path.join(self.data, INDEX)
        fields = {key: getattr(item, key) for key in ('name', 'artist', 'album', 'duration', 'rating')}
        with INDEXING:
            index = {**(load(file) or {}), item.key: {**fields, **fetched}}
            self.index = {key: entry for key, entry in index.items() if self.has(entry)}
            save(file, json.dumps(self.index, indent=1))


def flat(found):
    """The runs of entries in what yt-dlp listed, each as it comes in pages. A channel is a list of lists
    (videos, live, shorts), and its videos leave out whose they are."""
    owner = found.get('channel') or found.get('uploader') or ''
    entries = (e for e in found.get('entries') or [] if e)
    first = next(entries, None)
    if first is None:
        return
    entries = itertools.chain([first], entries)
    if first.get('_type') == 'playlist':
        for entry in entries:
            if entry.get('_type') == 'playlist':
                yield from flat(entry)
    else:
        yield ({**e, 'uploader': e.get('uploader') or e.get('channel') or owner}
               for e in entries if e.get('_type') != 'playlist')
