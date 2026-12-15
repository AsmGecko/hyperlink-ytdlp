#!/bin/sh
# Puts this plugin on a box by hand, as HyperLink does with one from a public repository.
#   sh install.sh STATE [PYTHON]       STATE is the state directory, PYTHON the one HyperLink runs on
# On a box, as root: runuser -u hyperlink -- sh install.sh /data/state /data/current/venv/bin/python, then Restart on the page.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
TO=$1/plugins/ytdlp
PYTHON=${2:-python3}
rm -rf "$TO.part"
mkdir -p "$TO.part/code" "$TO.part/tmp"
export TMPDIR="$TO.part/tmp"             # pip unpacks here: /tmp is in memory on a box
cp -R "$HERE/hyperlink-plugin.json" "$HERE/hyperlink_ytdlp" "$TO.part/code/"
"$PYTHON" - "$TO.part" <<'PY'
import json, subprocess, sys, time
about = json.load(open(sys.argv[1] + '/code/hyperlink-plugin.json'))
subprocess.run([sys.executable, '-m', 'pip', 'install', '--quiet', '--no-cache-dir', '--target', sys.argv[1] + '/lib',
                *about['requirements']], check=True)
json.dump({'repo': '', 'tag': '', 'at': int(time.time()), 'name': about['name'], 'about': about['about'],
           'version': about['version']}, open(sys.argv[1] + '/from.json', 'w'))
PY
rm -rf "$TO" "$TO.part/tmp"
mv "$TO.part" "$TO"
echo "there after a restart of HyperLink"
