"""What was read of a list (a playlist, a likes page, a channel), kept on disk: it opens at once, after
a restart and without internet too, and only what is new is asked for.

A list that puts its newest first is read from the top until it reaches tracks it had. Once a day, and
on Refresh, a list is read whole, which catches what left it."""
import contextlib
import hashlib
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from hyperlink.api import load, save

WHOLE = 86400.0                         # seconds before a list is read whole again
RUN = 20                                # tracks in a row it had that end reading from the top
BATCH = 200                             # new tracks whose details are asked in one go, two at a time
FIELDS = ('id', 'title', 'uploader', 'duration', 'view_count', 'live_status')     # what is kept of a track


class Lists:
    def __init__(self, folder):
        self.folder = folder
        self.lock = threading.Lock()
        self.held = {}                  # link -> what its file has: {'at', 'whole', 'ids', 'tracks'}, None without one
        self.again = set()              # the links to read whole the next time

    def refresh(self, urls):
        self.again = set(urls)

    def file(self, url):
        return os.path.join(self.folder, hashlib.sha1(url.encode()).hexdigest()[:16] + '.json')

    def get(self, url):
        with self.lock:
            if url not in self.held:
                self.held[url] = load(self.file(url))
            return self.held[url]

    def kept(self, url):
        """The entries of a list as last read and when that was, or ([], 0)."""
        held = self.get(url)
        return (entries(held), held['at']) if held else ([], 0)

    def read(self, url, runs, newest_first, details, told):
        """The entries of a list. runs gives them as they come, a run for each part that has an order of its
        own. details(entries) asks what those leave out, told(count) hears how many are read so far."""
        now, before, again = time.time(), self.get(url), url in self.again
        self.again.discard(url)         # a Refresh while this reads asks for another
        whole = not before or again or now - before['whole'] >= WHOLE
        had = set() if whole else set(before['ids'])
        try:
            ids, new, cut = walk(runs, had, newest_first and not whole, details, told)
        except Exception:
            if again:
                self.again.add(url)
            raise
        if cut:
            ids = merged(ids, before['ids'])
        tracks = {**({} if whole else before['tracks']), **{str(e['id']): e for e in new}}
        held = {'at': now, 'whole': now if whole else before['whole'], 'ids': ids,
                'tracks': {i: tracks[i] for i in ids if i in tracks}}
        save(self.file(url), json.dumps(held))
        with self.lock:
            self.held[url] = held
        return entries(held)

    def forget(self, urls):
        """Delete what is kept of every list but these."""
        wanted = {os.path.basename(self.file(url)) for url in urls}
        for name in os.listdir(self.folder):
            if name.endswith(('.json', '.json.bak')) and name.removesuffix('.bak') not in wanted:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(os.path.join(self.folder, name))


def entries(held):
    return [held['tracks'][i] for i in held['ids'] if i in held['tracks']]


def walk(runs, had, top, details, told):
    """Read runs of entries: the ids in order, the entries not in had, and whether it stopped at what it had."""
    ids, new, asked, cut = {}, [], [], False
    with ThreadPoolExecutor(2) as pool:
        for run in runs:
            known = 0                   # in a row
            for entry in run:
                i = str(entry['id'])
                if i in ids:
                    continue
                ids[i] = True
                known = known + 1 if i in had else 0
                if i not in had:
                    new.append({key: entry[key] for key in FIELDS if entry.get(key) is not None})
                if details and len(new) == BATCH:
                    asked.append(pool.submit(details, new))
                    new = []
                if len(ids) % BATCH == 0:
                    told(len(ids))
                if top and known >= RUN:
                    cut = True
                    break
        if details:
            if new:
                asked.append(pool.submit(details, new))
            new = [entry for job in asked for entry in job.result()]
    return list(ids), new, cut


def merged(top, before):
    """The ids read from the top of a list put into the list as it was: a new one goes ahead of the one
    it had that follows it there, one with none after it at the end."""
    had, ahead, at = set(before), {}, None
    for i in reversed(top):
        if i in had:
            at = i
        else:
            ahead.setdefault(at, []).insert(0, i)
    out = []
    for i in before:
        out += ahead.pop(i, []) + [i]
    return out + ahead.pop(None, [])
