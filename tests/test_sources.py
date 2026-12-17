"""The sources against a stand-in for yt-dlp: what a search and a saved
link give the catalog, and what a fetch leaves on disk."""
import json
import os
import sys
import time
import types

import pytest

from hyperlink import settings as settings_file
from hyperlink.catalog import Catalog
from hyperlink.control import Control, Error
from hyperlink.log import Log
from hyperlink.service import Service
from hyperlink.sources import FRESH, Item
from hyperlink_ytdlp.lists import RUN, merged
from hyperlink_ytdlp.mixcloud import Mixcloud
from hyperlink_ytdlp.soundcloud import SoundCloud
from hyperlink_ytdlp.youtube import YouTube

HITS = [{'id': 11, 'title': 'Acid One', 'uploader': 'Somebody', 'duration': 200.4},
        {'id': 14, 'title': 'Acid One (reaction)', 'uploader': 'A Viewer', 'duration': 600},
        {'id': 12, 'title': 'On Air', 'uploader': 'Somebody', 'live_status': 'is_live'},
        {'id': 13, 'title': 'Acid Two', 'channel': 'Someone Else', 'duration': 90}]

SET, CHANNEL = 'https://soundcloud.com/somebody/sets/friday', 'https://www.youtube.com/@somebody'
LISTS = {
    # as yt-dlp lists them: a set by number, a channel as a list of lists whose videos name no channel
    SET: {'_type': 'playlist', 'title': 'Friday', 'entries': [
        {'id': n, 'ie_key': 'Soundcloud'} for n in ('21', '22', '23', '24', '25')] + [{'id': '21', 'ie_key': None}]},
    CHANNEL: {'_type': 'playlist', 'title': 'Somebody', 'channel': 'Somebody', 'entries': [
        {'_type': 'playlist', 'channel': 'Somebody', 'entries': [
            {'id': 'aaa', 'ie_key': 'Youtube', 'title': 'At home', 'duration': 3600.0},
            {'id': 'bbb', 'ie_key': 'Youtube', 'title': '[Private video]'}]},
        {'_type': 'playlist', 'channel': 'Somebody', 'entries': [
            {'id': 'ccc', 'ie_key': 'Youtube', 'title': 'With a guest', 'channel': 'Guest', 'duration': 20}]}]},
}


def sc_track(number, title, protocols=('hls',), policy='ALLOW'):
    return {'id': number, 'title': title, 'user': {'username': 'Somebody'}, 'duration': 61500, 'policy': policy,
            'media': {'transcodings': [{'format': {'protocol': protocol}} for protocol in protocols]}}


# 23 is gone there, 24 is a label's and 25 a preview
SC_TRACKS = {'21': sc_track(21, 'First'), '22': sc_track(22, 'Second', ('ctr-encrypted-hls', 'hls')),
             '24': sc_track(24, 'Locked', ('ctr-encrypted-hls', 'cbc-encrypted-hls')),
             '25': sc_track(25, 'Half a minute', policy='SNIP')}


class FakeApi:
    """SoundCloud's extractor in yt-dlp, as far as the source reaches into it."""
    _API_V2_BASE, _HEADERS = 'api/', {}

    def initialize(self):
        pass

    def _call_api(self, url, what, headers, query):
        if url.endswith('search/tracks'):
            FakeDL.asked.append(url + '?q=' + query['q'])
            return {'collection': [SC_TRACKS.get(n) for n in ('21', '23', '24', '25') if query['q'] == 'locked']}
        FakeDL.asked.append(url + '?ids=' + query['ids'])
        return [SC_TRACKS[n] for n in reversed(query['ids'].split(',')) if n in SC_TRACKS]


class FakeDL:
    asked = []

    def __init__(self, options):
        self.options = FakeDL.options = options

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def extract_info(self, url, download, process=True):
        self.asked.append(url)
        if not download:
            return LISTS.get(url, {'entries': HITS})
        key = url.rpartition('/')[2]
        part = os.path.join(self.options['paths']['home'], self.options['outtmpl'] % {'id': key, 'ext': 'mp3'})
        with open(part, 'wb') as f:
            f.write(b'\xff\xfb' * 50)
        FakeDL.halfway = part
        for incomplete in (True, False):            # yt-dlp asks twice, last with all it knows of the track
            self.options['match_filter']({}, incomplete=incomplete)
        self.options['progress_hooks'][0]({'status': 'downloading', 'downloaded_bytes': 50, 'total_bytes': 100})
        return {'abr': 128, 'requested_downloads': [{'filepath': part}]}

    def get_info_extractor(self, name):
        return FakeApi()


@pytest.fixture(autouse=True)
def fake_yt_dlp(monkeypatch):
    FakeDL.asked = []
    monkeypatch.setattr('shutil.which', lambda name: name)
    monkeypatch.setitem(sys.modules, 'yt_dlp', types.SimpleNamespace(
        YoutubeDL=FakeDL, utils=types.SimpleNamespace(YoutubeDLError=Exception)))
    monkeypatch.setitem(sys.modules, 'ytmusicapi', None)       # YouTube Music fails, which leaves YouTube's own search


@pytest.fixture
def root(tmp_path):
    """Where a source has its tracks in a state directory; its own files go in data/ beside cache/."""
    return tmp_path / 'cache' / 'source'


def test_search_gives_the_hits_as_tracks_to_fetch(root):
    found = YouTube('YT', str(root)).search('acid')
    assert FakeDL.asked == ['ytsearch10:acid']
    assert found == [Item('11', 'Acid One', artist='Somebody', duration=200, rating=2),
                     Item('13', 'Acid Two', artist='Someone Else', duration=90, rating=2)]
    # on SoundCloud without the label's tracks and the previews, which a deck could not load
    assert [item.name for item in SoundCloud('SC', str(root)).search('locked')] == ['First']


def test_suggestions_are_read_in_both_ways_youtube_music_lays_them_out(root, monkeypatch):
    phrase = {'searchSuggestionRenderer': {'suggestion': {'runs': [{'text': 'amy', 'bold': True}, {'text': ' winehouse'}]}}}
    artist = {'musicResponsiveListItemRenderer': {'resultType': 'artist', 'artist': 'Amy Macdonald'}}
    monkeypatch.setitem(sys.modules, 'ytmusicapi.parsers.search',
                        types.SimpleNamespace(parse_search_result=lambda row, *_: row))
    for contents in ([{'searchSuggestionsSectionRenderer': {'contents': [row]}} for row in (phrase, artist)],
                     [{'sectionListRenderer': {'contents': [{'musicShelfRenderer': {'contents': [phrase, artist]}}]}}]):
        source = YouTube('YT', str(root))
        source.typist = types.SimpleNamespace(_send_request=lambda *_, contents=contents: {'contents': contents})
        assert source.suggest('amy') == (['amy winehouse', 'Amy Macdonald'], [])


def test_a_fetched_track_is_a_whole_file_and_still_listed_after_a_restart(root):
    source = YouTube('YT', str(root))
    item, seen = source.search('acid')[0], []
    assert source.fetch(item, seen.append) == ('11.mp3', {'bitrate': 128})
    assert FakeDL.halfway.startswith(source.data + '/') and os.listdir(source.data) == ['index.json']
    # 0 once yt-dlp said where the audio is, which is where the benchmark's download starts
    assert seen == [0, 0.5] and os.listdir(root) == ['11.mp3']
    fetched = Item('11', 'Acid One', artist='Somebody', duration=200, bitrate=128, size=100, path='11.mp3',
                   rating=2)
    again = YouTube('YT', str(root))
    assert again.browse('') == [fetched]
    assert again.search('acid')[0] == fetched


def test_over_the_cap_the_tracks_unused_longest_go_but_none_of_the_last_hour(root):
    source = SoundCloud('SC', str(root))
    source.cache_mb = 250 / 1e6
    catalog = Catalog([source])

    def fetch(keys):
        for key in keys:
            catalog.fetch(source, Item(key, key), ('fetch', 'SC', key))
        return sorted(name for name in os.listdir(root) if name.endswith('.mp3'))

    fetch('ab')
    for key, age in (('a', 2), ('b', 3)):
        os.utime(root / (key + '.mp3'), (time.time() - age * FRESH,) * 2)
    assert fetch('c') == ['a.mp3', 'c.mp3']
    assert fetch('de') == ['c.mp3', 'd.mp3', 'e.mp3']                   # still over the cap, but all just fetched
    assert [item.key for item in SoundCloud('SC', str(root)).browse('')] == ['c', 'd', 'e']


def test_a_saved_link_is_a_folder_of_its_tracks(root):
    source = SoundCloud('SC', str(root), lists={SET: 'Friday'})
    source.fetch(Item('11', 'Acid One'), lambda part: None)
    assert [(item.key, item.name, item.folder) for item in source.browse('')] == [(SET, 'Friday', True),
                                                                                 ('11', 'Acid One', False)]
    FakeDL.asked = []
    assert source.browse(SET) == [Item('21', 'First', artist='Somebody', duration=61, rating=3),
                                  Item('22', 'Second', artist='Somebody', duration=61, rating=3)]
    assert FakeDL.asked == [SET, 'api/tracks?ids=21,22,23,24,25']
    assert source.browse('https://soundcloud.com/somebody/sets/not-saved') == []
    assert source.title(SET) == 'Friday'
    for link in ('https://www.youtube.com/playlist?list=PL1', 'https://notsoundcloud.com/a/sets/b', 'scsearch5:a'):
        with pytest.raises(RuntimeError, match='not a link to SoundCloud'):
            source.title(link)


def test_a_channel_lists_the_videos_of_every_tab_under_its_name(root):
    found = YouTube('YT', str(root), lists={CHANNEL: 'Somebody'}).browse(CHANNEL)
    assert found == [Item('aaa', 'At home', artist='Somebody', duration=3600, rating=2),
                     Item('ccc', 'With a guest', artist='Guest', duration=20, rating=2)]


class Paged:
    """A likes page as yt-dlp hands it out: a page at a time, as far as it is read."""

    def __init__(self, ids):
        self.ids, self.taken = ids, 0

    def __iter__(self):
        for i in self.ids:
            self.taken += 1
            yield {'id': i, 'ie_key': 'Soundcloud', 'title': '?'}


def test_a_likes_page_is_kept_and_read_again_from_the_top_until_what_it_had(root, monkeypatch):
    likes, page = 'https://soundcloud.com/somebody/likes', Paged([str(n) for n in range(300, 100, -1)])
    for n in range(100, 303):
        monkeypatch.setitem(SC_TRACKS, str(n), sc_track(n, 'Track %d' % n))
    monkeypatch.setitem(LISTS, likes, {'_type': 'playlist', 'entries': page})
    source = SoundCloud('SC', str(root), lists={likes: 'Likes'})
    assert len(source.browse(likes)) == 200

    FakeDL.asked = []
    again = SoundCloud('SC', str(root), lists={likes: 'Likes'})        # after a restart, without internet
    (items, at), = again.stored().values()
    assert [item.name for item in items[:2]] == ['Track 300', 'Track 299'] and FakeDL.asked == []

    page.ids, page.taken = ['302', '301'] + page.ids, 0                     # two liked since
    assert [item.name for item in again.browse(likes)[:3]] == ['Track 302', 'Track 301', 'Track 300']
    assert page.taken == 2 + RUN and FakeDL.asked == [likes, 'api/tracks?ids=302,301']

    page.ids.remove('200')                                                  # one unliked: seen on a Refresh
    page.taken = 0
    again.refresh()
    assert len(again.browse(likes)) == 201 and page.taken == 201


def test_new_tracks_read_from_the_top_go_where_they_came(root):
    # a channel lists its videos, then its shorts, each newest first
    assert merged(['v2', 'v1', 's2', 's1'], ['v1', 'v0', 's1']) == ['v2', 'v1', 'v0', 's2', 's1']
    assert merged(['n'], ['a']) == ['a', 'n']


def test_mixcloud_lists_a_user_through_its_api_page_by_page_and_fetches_by_the_mix_link(root, monkeypatch):
    mix = {'key': '/someone/friday-mix/', 'name': 'Friday Mix', 'user': {'name': 'Someone'}, 'audio_length': 3600}
    pages = {'https://api.mixcloud.com/someone/cloudcasts/?limit=100': {'data': [mix], 'paging': {'next': 'next'}},
             'next': {'data': [{**mix, 'key': '/someone/late/', 'name': 'Late'}]}}
    source = Mixcloud('MC', str(root))
    monkeypatch.setattr(source, 'call', pages.get)
    found = source.listed('https://www.mixcloud.com/someone/')
    assert [(item.key, item.name, item.artist, item.duration) for item in found] == [
        ('someone~friday-mix', 'Friday Mix', 'Someone', 3600), ('someone~late', 'Late', 'Someone', 3600)]
    assert source.link(found[0].key) == 'https://www.mixcloud.com/someone/friday-mix/'


def test_the_cap_leaves_what_is_kept_and_takes_a_picture_with_its_track(root):
    source = SoundCloud('SC', str(root))
    catalog = Catalog([source])
    for age, key in enumerate('cba', 2):
        source.fetch(Item(key, key), lambda part: None)
        os.utime(root / (key + '.mp3'), (time.time() - age * FRESH,) * 2)
    (root / 'b.jpg').write_bytes(b'\xff\xd8')
    source.cache_mb = 250 / 1e6
    catalog.spared = {'SC': frozenset(['a.mp3'])}               # the one unused longest
    catalog.fetch(source, Item('d', 'd'), ('fetch', 'SC', 'd'))
    assert sorted(os.listdir(root)) == ['a.mp3', 'd.mp3']
    # the tracks that went are tracks to fetch again
    assert [item.key for item in source.browse('')] == ['a', 'd'] and not source.item('b').path


def test_a_link_and_cookies_go_in_by_command_and_are_there_after_a_restart(tmp_path):
    state, log, entry = str(tmp_path), Log(), {'kind': 'soundcloud', 'name': 'SC'}
    settings = dict(settings_file.defaults(), sources=[entry])
    catalog = Catalog([settings_file.make_source(entry, state)], state, log)
    box = Control(Service(catalog, '10.0.0.3', bytes(6), '10.0.0.255', log=log), catalog, settings, state, log)
    cookies = '.soundcloud.com\tTRUE\t/\tTRUE\t0\toauth_token\ts3cr3t-t0ken\n'

    # yt-dlp would print the row it cannot read
    said = [box.call('lists.add', {'name': 'SC', 'url': SET}), box.call('debug.bundle'),
            box.call('sources.file', {'name': 'SC', 'option': 'cookies',
                                      'text': '# Cookies\n\n' + cookies + 'sid s3cr3t-t0ken\n'})]
    assert 's3cr3t-t0ken' not in json.dumps(said)
    assert said[2]['sources'][0]['options'] == {'lists': {SET: 'Friday'}}
    assert said[2]['sources'][0]['secrets'] == {'cookies': True}
    with pytest.raises(Error, match='no cookies.txt'):
        box.call('sources.file', {'name': 'SC', 'option': 'cookies', 'text': '[{"name": "oauth_token"}]'})

    again = settings_file.make_source(settings_file.load(state)['sources'][0], state)
    assert again.browse('') == [Item(SET, 'Friday', folder=True)]
    again.search('acid')
    # yt-dlp reads them from text, so it writes no file, and wants this first line
    assert FakeDL.options['cookiefile'].read() == '# Netscape HTTP Cookie File\n' + cookies

    box.call('lists.remove', {'name': 'SC', 'url': SET})
    assert settings_file.load(state)['sources'] == [{'kind': 'soundcloud', 'name': 'SC', 'cookies': cookies}]
