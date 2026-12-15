# yt-dlp for HyperLink

A HyperLink plugin that adds SoundCloud, YouTube and Mixcloud as sources, through [yt-dlp](https://github.com/yt-dlp/yt-dlp). You search them from the deck's own SEARCH, and a track downloads when a deck loads it.

## Installing

HyperLink installs plugins from public repositories. To put this one on a box by hand, copy the folder there and run this as root:

```sh
runuser -u hyperlink -- sh install.sh /data/state /data/current/venv/bin/python
systemctl restart hyperlink
```

To work on it, run HyperLink with `--plugin <this folder>`. yt-dlp, ytmusicapi and deno have to be there.

## The sources

| | Search | Sound |
|---|---|---|
| SoundCloud | SoundCloud's own | its MP3 when a track still has one, else AAC |
| YouTube | YouTube Music's songs first, then YouTube's own hits | Opus, or AAC with Keep fetched tracks as on Fastest |
| Mixcloud | Mixcloud's own | AAC at about 70 kbit/s |

Not listed, since yt-dlp can't fetch them or they're no use on a deck: SoundCloud tracks that are encrypted (most of what labels put there) or give a 30 second preview, live broadcasts, and on YouTube reactions, tutorials and the like unless you type the word.

On the NanoPi R28S a five minute track from YouTube loads in about 15 seconds: 3 to find it, 1 to 6 to download, 7 to 9 for the WAV and the analysis. The first one after a start takes 7 seconds longer, until deno has read YouTube's player.

## Lists

Paste a link to a playlist, a likes page, a channel or a user under Add a link, and it's a folder on the deck. It opens as it was read last while the box reads it again. Likes, channels and a user's tracks are read from the top down to what the box had. Once a day, and on Refresh, every list is read whole.

Private likes and playlists need your account: export the website's cookies as a `cookies.txt` with a browser extension and upload that on the Sources view. We haven't tried that with a real account yet.

## The code

| | |
|---|---|
| `source.py` | what the three share: yt-dlp, fetching, the index of fetched tracks |
| `lists.py` | what was read of a list, and reading only what is new |
| `soundcloud.py`, `youtube.py`, `mixcloud.py` | one kind of source each |
| `puzzles.py` | a deno that keeps running for YouTube's signature puzzles |

Three parts of other programs it uses are no public interface and may change: yt-dlp's SoundCloud extractor and puzzle solver, and ytmusicapi's parser for suggestions.

`python -m pytest` runs the tests, with HyperLink's checkout in `../hyperlink`.
