"""YouTube's signature puzzles, solved in one deno that keeps running.

yt-dlp starts a deno for every track and hands it YouTube's player script, which
takes deno 6 to 7 s to read on the box. This one keeps the player as yt-dlp's
solver prepares it and answers the next track in under 0.1 s, so only the first
track after YouTube changes its player waits. yt-dlp asks it before its own way
(it is a provider of yt_dlp.extractor.youtube.jsc), which stays there for when
this one fails."""
import collections
import contextlib
import json
import os
import select
import subprocess
import tempfile
import threading

from yt_dlp.extractor.youtube.jsc._builtin.deno import DenoJCP
from yt_dlp.extractor.youtube.jsc._builtin.ejs import ScriptVariant
from yt_dlp.extractor.youtube.jsc.provider import (
    JsChallengeProviderError, JsChallengeProviderRejectedRequest, JsChallengeProviderResponse, JsChallengeResponse,
    JsChallengeType, NChallengeOutput, SigChallengeOutput, register_preference, register_provider)

TIMEOUT = 60                            # seconds of one answer before the deno counts as stuck
# After yt-dlp's solver (its lib and core scripts, as yt-dlp hands them to deno, with the require()
# of its yt_dlp/extractor/youtube/jsc/_builtin/ejs.py; yt-dlp is under the Unlicense): a line of
# JSON in, {url, requests} with the player itself the first time, a line of JSON out.
LOOP = r'''
function require(name) {
  const found = (lib?.lib ?? lib)[name];
  if (!found) {
    throw `Missing library: ${name}`;
  }
  return found;
}
%s
const players = new Map();
let buffer = '';
for await (const chunk of Deno.stdin.readable.pipeThrough(new TextDecoderStream())) {
  buffer += chunk;
  let end;
  while ((end = buffer.indexOf('\n')) >= 0) {
    const ask = JSON.parse(buffer.slice(0, end));
    buffer = buffer.slice(end + 1);
    let out;
    try {
      if (ask.player) {
        out = jsc.default({type: 'player', player: ask.player, requests: ask.requests, output_preprocessed: true});
        players.clear();
        players.set(ask.url, out.preprocessed_player);
        delete out.preprocessed_player;
      } else if (players.has(ask.url)) {
        out = jsc.default({type: 'preprocessed', preprocessed_player: players.get(ask.url), requests: ask.requests});
      } else {
        out = {type: 'unknown'};
      }
    } catch (error) {
      out = {type: 'error', error: String(error)};
    }
    console.log(JSON.stringify(out));
  }
}
'''


class Solver:
    """The deno that keeps running, one for the whole program: the workers take turns. Once it cannot run a
    solver of yt-dlp's (another shape after an update), the puzzles are left to yt-dlp."""

    def __init__(self):
        self.lock = threading.Lock()
        self.process = None
        self.script = ''                # the file it runs
        self.solver = None              # the hash of yt-dlp's solver in that
        self.player = None              # the url of the player it holds
        self.failed = 0                 # answers in a row it did not give
        self.broken = None              # the solver it could not run, twice in a row

    def start(self, provider, solver):
        self.stop()
        fd, self.script = tempfile.mkstemp('.js', 'hyperlink-')
        with open(fd, 'w') as f:
            f.write(LOOP % '\n'.join((provider._lib_script.code, provider._core_script.code)))
        self.process = subprocess.Popen(
            [provider.runtime_info.path, 'run', *provider._DENO_BASE_OPTIONS, '--no-npm', '--cached-only', self.script],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=provider._get_env_options())
        self.solver = solver

    def stop(self):
        if self.process:
            self.process.kill()
            self.process.wait()
        self.process = self.player = None

    def ask(self, line):
        """The answer to one line. Without one in time deno is stopped."""
        try:
            self.process.stdin.write(json.dumps(line) + '\n')
            self.process.stdin.flush()
            ready = select.select([self.process.stdout], [], [], TIMEOUT)[0]
            answer = self.process.stdout.readline() if ready else ''
        except OSError:
            answer = ''
        with contextlib.suppress(FileNotFoundError):
            os.remove(self.script)      # it has read that by now
        if not answer:
            self.stop()
            raise JsChallengeProviderError('deno gave no answer')
        return json.loads(answer)

    def solve(self, provider, url, requests):
        solver = provider._lib_script.hash + provider._core_script.hash
        line = {'url': url, 'requests': [{'type': r.type.value, 'challenges': r.input.challenges} for r in requests]}
        with self.lock:
            if self.broken == solver:
                raise JsChallengeProviderRejectedRequest('deno cannot keep this solver running')
            if not self.process or self.process.poll() is not None or self.solver != solver:
                self.start(provider, solver)
            if self.player != url:
                line['player'] = provider._get_player(requests[0].video_id, url)
            try:
                out = self.ask(line)
                if out['type'] == 'unknown':
                    line['player'] = provider._get_player(requests[0].video_id, url)
                    out = self.ask(line)
                if out['type'] != 'result' or len(out.get('responses') or ()) != len(requests):
                    raise JsChallengeProviderError(out.get('error') or 'an answer of another shape')
            except JsChallengeProviderError:
                self.stop()
                self.failed += 1
                if self.failed >= 2:
                    self.broken = solver
                raise
            self.failed = 0
            self.player = url
            return out


SOLVER = Solver()


@register_provider
class HyperLinkDenoJCP(DenoJCP):
    PROVIDER_NAME = 'hyperlink-deno'

    def _real_bulk_solve(self, /, requests):
        if self._lib_script.variant is ScriptVariant.DENO_NPM:
            raise JsChallengeProviderRejectedRequest('this solver needs npm, which is not loaded here')
        grouped = collections.defaultdict(list)
        for request in requests:
            grouped[request.input.player_url].append(request)
        for url, asked in grouped.items():
            self.logger.info('Solving JS challenges in the deno that keeps running')
            out = SOLVER.solve(self, url, asked)
            for request, answer in zip(asked, out['responses']):
                if answer['type'] == 'error':
                    yield JsChallengeProviderResponse(request, None, answer['error'])
                else:
                    yield JsChallengeProviderResponse(request, JsChallengeResponse(request.type, (
                        NChallengeOutput(answer['data']) if request.type is JsChallengeType.N
                        else SigChallengeOutput(answer['data']))))


@register_preference(HyperLinkDenoJCP)
def preference(provider, requests):
    return 2000                         # before yt-dlp's own deno (1000)
