"""Specification tests for tools/data/ci_probe.py (part 0 of the daily data plan).

Expectations come from the task specification for the probe, from CLAUDE.md
("Regras inegociáveis": ARAMGG key never in argv/code/logs/docs; never work around HTTP
blocks) and from .github/workflows/data-probe.yml. No network: urlopen is replaced by a
synthetic fake, sleep/monotonic by a fake clock. All keys and bodies are synthetic.
"""
import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse

from tools.data import ci_probe

ROOT = Path(__file__).resolve().parents[1]
SOURCES = {'riot', 'ddragon', 'aramkit', 'blitz', 'opgg', 'arammayhem', 'lemonnation', 'aramgg'}
SYNTHETIC_KEY = 'hx_live_5e7a1c0ffee0123456789abcdefdeadbeef'   # synthetic, not a real credential
SYNTHETIC_BODY = b'\x00SYNTHETIC_BODY_MARKER_zq9{{<<not-json'   # matches no plausible marker
ROW_KEYS = {'source', 'url', 'status', 'bytes', 'ms', 'outcome'}


class SyntheticResponse:
    def __init__(self, url, body, status=200):
        self.url, self._body, self.status = url, body, status
        self.headers = {'Content-Type': 'application/octet-stream'}

    def read(self, *args):
        return self._body

    def getcode(self):
        return self.status

    def geturl(self):
        return self.url

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(0, seconds)


class SyntheticNetwork:
    """Records every request; `respond(url, request)` returns bytes or raises."""

    def __init__(self, clock, respond):
        self.clock, self.respond, self.calls = clock, respond, []

    def __call__(self, request, *args, **kwargs):
        url = request.full_url if hasattr(request, 'full_url') else str(request)
        self.calls.append({'url': url, 'request': request, 'at': self.clock.now,
                           'data': getattr(request, 'data', None)})
        body = self.respond(url, request)
        return SyntheticResponse(url, body)


def http_error(code):
    def respond(url, request):
        raise HTTPError(url, code, 'synthetic', {}, io.BytesIO(b''))
    return respond


def run_probe(respond, key_stdin=None, patch_imports=True):
    """Runs ci_probe.main() offline. Returns (exit, stdout, stderr, report_text|None, network, exc)."""
    clock = FakeClock()
    network = SyntheticNetwork(clock, respond)
    fake_time = mock.MagicMock(wraps=clock)
    fake_time.monotonic.side_effect = clock.monotonic
    fake_time.sleep.side_effect = clock.sleep
    fake_time.time.side_effect = clock.time
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp)/'synthetic-probe-report.json'
        argv = ['ci_probe.py', '--report', str(report)]
        stdin = io.StringIO('')
        if key_stdin is not None:
            argv.append('--aramgg-key-stdin')
            stdin = io.StringIO(key_stdin + '\n')
        out, err = io.StringIO(), io.StringIO()
        patches = [mock.patch.object(ci_probe, 'urlopen', network),
                   mock.patch.object(ci_probe, 'time', fake_time),
                   mock.patch.object(sys, 'argv', argv),
                   mock.patch.object(sys, 'stdin', stdin)]
        if patch_imports:
            patches.append(mock.patch.object(ci_probe, 'linux_imports',
                                             return_value={'failures': [], 'ok': ['synthetic']}))
        code, exc = None, None
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            try:
                code = ci_probe.main()
            except BaseException as e:  # SystemExit or any stop is a valid outcome to inspect
                exc = e
        text = report.read_text(encoding='utf-8') if report.exists() else None
    return code, out.getvalue(), err.getvalue(), text, network, exc


def aramgg_json_respond(credited=b'{"synthetic": true}'):
    # Synthetic: public config.json parses as JSON (so the credited request is attempted);
    # credited endpoint returns `credited`; every other source gets a garbage body.
    def respond(url, req):
        if urlparse(url).hostname == 'data.dtodo.cn':
            if url.endswith('config.json'):
                return b'{"dataVersion": "synthetic", "gamePatch": "synthetic"}'
            return credited
        return SYNTHETIC_BODY
    return respond


def run_with_rows(rows, failures=()):
    """Runs main() with probe_sources replaced by synthetic result rows."""
    def fake_sources(probe, key=None):
        probe.results.extend(dict(r) for r in rows)
    with mock.patch.object(ci_probe, 'probe_sources', fake_sources), \
         mock.patch.object(ci_probe, 'linux_imports',
                           return_value={'failures': list(failures), 'ok': []}):
        return run_probe(lambda url, req: SYNTHETIC_BODY, patch_imports=False)


def synthetic_row(source, outcome, n=0):
    status = {'ok': 200, 'blocked': 403, 'http_error': 500, 'network_error': None,
              'format_changed': 200}[outcome]
    return {'source': source, 'url': f'https://synthetic.invalid/{source}/{n}', 'status': status,
            'bytes': 10, 'ms': 5, 'outcome': outcome}


class BlockedIsRecordedAndNeverRetried(unittest.TestCase):
    """403/429/401 -> 'blocked', one attempt per URL, source verdict 'blocked', exit 1."""

    def check_code(self, code):
        exit_code, out, err, report, net, exc = run_probe(http_error(code))
        self.assertIsNone(exc, f'probe raised on HTTP {code}: {exc!r}')
        self.assertTrue(net.calls, 'no request was made')
        attempts = [(c['url'], c['data']) for c in net.calls]
        self.assertEqual(len(attempts), len(set(attempts)), f'HTTP {code} was retried: {attempts}')
        data = json.loads(report)
        self.assertTrue(data['requests'])
        for row in data['requests']:
            self.assertEqual(row['outcome'], 'blocked', row)
            self.assertEqual(row['status'], code, row)
        for source, verdict in data['sources'].items():
            self.assertEqual(verdict, 'blocked', source)
        self.assertEqual(exit_code, 1)

    def test_http_403_is_blocked_without_retry(self):
        self.check_code(403)

    def test_http_429_is_blocked_without_retry(self):
        self.check_code(429)

    def test_http_401_is_blocked_without_retry(self):
        self.check_code(401)

    def test_every_source_is_probed_even_when_blocked(self):
        # The 8 sources of the daily job must all appear in the verdict.
        _, _, _, report, net, exc = run_probe(http_error(403))
        self.assertIsNone(exc)
        self.assertEqual(set(json.loads(report)['sources']), SOURCES)


class OtherFailuresAreClassified(unittest.TestCase):

    def test_other_http_error_is_http_error_and_failed(self):
        exit_code, _, _, report, net, exc = run_probe(http_error(500))
        self.assertIsNone(exc)
        data = json.loads(report)
        for row in data['requests']:
            self.assertEqual(row['outcome'], 'http_error', row)
        for source, verdict in data['sources'].items():
            self.assertEqual(verdict, 'failed', source)
        self.assertEqual(exit_code, 1)

    def test_network_failure_is_network_error_and_failed(self):
        def respond(url, req):
            raise URLError('synthetic network failure')
        exit_code, _, _, report, net, exc = run_probe(respond)
        self.assertIsNone(exc)
        data = json.loads(report)
        for row in data['requests']:
            self.assertEqual(row['outcome'], 'network_error', row)
        for source, verdict in data['sources'].items():
            self.assertEqual(verdict, 'failed', source)
        self.assertEqual(exit_code, 1)

    def test_unexpected_200_body_is_format_changed_and_does_not_crash(self):
        # Garbage 200 body: invalid JSON, no marker, no ARAMKit release literal.
        exit_code, _, _, report, net, exc = run_probe(lambda url, req: SYNTHETIC_BODY)
        self.assertIsNone(exc, f'probe crashed on unexpected format: {exc!r}')
        data = json.loads(report)
        self.assertTrue(data['requests'])
        for row in data['requests']:
            self.assertEqual(row['outcome'], 'format_changed', row)
        self.assertEqual(set(data['sources']), SOURCES)
        for source, verdict in data['sources'].items():
            self.assertEqual(verdict, 'failed', source)
        self.assertEqual(exit_code, 1)


class SameHeadersAndPacingAsCollectors(unittest.TestCase):

    def test_every_request_uses_collector_user_agent(self):
        _, _, _, _, net, exc = run_probe(http_error(403))
        self.assertIsNone(exc)
        for call in net.calls:
            self.assertEqual(call['request'].get_header('User-agent'), 'MayhemResearch/0.2', call['url'])

    def test_requests_are_spaced_at_least_1_2_seconds(self):
        # Fake clock only advances through sleep(); spacing must come from the probe itself.
        _, _, _, _, net, exc = run_probe(lambda url, req: SYNTHETIC_BODY)
        self.assertIsNone(exc)
        times = [c['at'] for c in net.calls]
        self.assertGreater(len(times), 1)
        for a, b in zip(times, times[1:]):
            self.assertGreaterEqual(b - a, 1.2 - 1e-9)


class ReportContents(unittest.TestCase):

    def test_report_has_required_fields_and_no_bodies(self):
        _, out, err, report, net, exc = run_probe(lambda url, req: SYNTHETIC_BODY)
        self.assertIsNone(exc)
        data = json.loads(report)
        for field in ('platform', 'python', 'sources', 'estimated_full_collection_minutes',
                      'imports', 'requests'):
            self.assertIn(field, data)
        self.assertIsInstance(data['estimated_full_collection_minutes'], (int, float))
        self.assertEqual(len(data['requests']), len(net.calls))
        for row in data['requests']:
            self.assertTrue(ROW_KEYS <= set(row), row)
            self.assertIn(row['source'], SOURCES)
        self.assertNotIn('SYNTHETIC_BODY_MARKER', report)
        self.assertNotIn('SYNTHETIC_BODY_MARKER', out + err)

    def test_no_body_saved_to_disk_besides_report(self):
        writes = []
        real_open, real_wt, real_wb = open, Path.write_text, Path.write_bytes

        def tracking_open(file, mode='r', *a, **k):
            if any(m in mode for m in 'wax+'):
                writes.append(str(file))
            return real_open(file, mode, *a, **k)

        def tracking_wt(self_, *a, **k):
            writes.append(str(self_))
            return real_wt(self_, *a, **k)

        def tracking_wb(self_, *a, **k):
            writes.append(str(self_))
            return real_wb(self_, *a, **k)

        with mock.patch('builtins.open', tracking_open), \
             mock.patch.object(Path, 'write_text', tracking_wt), \
             mock.patch.object(Path, 'write_bytes', tracking_wb):
            run_probe(lambda url, req: SYNTHETIC_BODY)
        self.assertEqual(len(writes), 1, writes)
        self.assertTrue(writes[0].endswith('synthetic-probe-report.json'), writes)


class SourceVerdictAndExitCode(unittest.TestCase):
    """ok only if every request ok; blocked if any blocked; else failed. Exit 0 only all ok + imports ok."""

    def verdicts(self, rows, failures=()):
        code, out, err, report, net, exc = run_with_rows(rows, failures)
        self.assertIsNone(exc)
        return json.loads(report)['sources'], code

    def all_ok_rows(self):
        return [synthetic_row(s, 'ok', i) for s in sorted(SOURCES) for i in range(2)]

    def test_all_ok_and_imports_ok_exits_zero(self):
        sources, code = self.verdicts(self.all_ok_rows())
        self.assertEqual(sources, {s: 'ok' for s in SOURCES})
        self.assertEqual(code, 0)

    def test_import_failure_exits_one_even_if_sources_ok(self):
        sources, code = self.verdicts(self.all_ok_rows(), failures=['synthetic.module'])
        self.assertEqual(sources, {s: 'ok' for s in SOURCES})
        self.assertEqual(code, 1)

    def test_one_blocked_request_makes_source_blocked(self):
        rows = self.all_ok_rows() + [synthetic_row('opgg', 'blocked', 9)]
        sources, code = self.verdicts(rows)
        self.assertEqual(sources['opgg'], 'blocked')
        self.assertEqual(code, 1)

    def test_blocked_wins_over_other_failures(self):
        rows = self.all_ok_rows() + [synthetic_row('blitz', 'http_error', 8),
                                     synthetic_row('blitz', 'blocked', 9)]
        sources, _ = self.verdicts(rows)
        self.assertEqual(sources['blitz'], 'blocked')

    def test_non_blocked_failure_makes_source_failed(self):
        for outcome in ('http_error', 'network_error', 'format_changed'):
            with self.subTest(outcome=outcome):
                rows = self.all_ok_rows() + [synthetic_row('aramkit', outcome, 9)]
                sources, code = self.verdicts(rows)
                self.assertEqual(sources['aramkit'], 'failed')
                self.assertEqual(sources['riot'], 'ok')
                self.assertEqual(code, 1)


class AramggKeyHandling(unittest.TestCase):

    def assert_key_absent(self, *texts):
        for text in texts:
            if text:
                self.assertNotIn(SYNTHETIC_KEY, text)
                self.assertNotIn(SYNTHETIC_KEY[len('hx_live_'):], text)

    def test_invalid_key_format_exits_without_showing_key(self):
        bad = 'hx_test_SYNTHETICnotHEXzz'
        code, out, err, report, net, exc = run_probe(lambda u, r: SYNTHETIC_BODY, key_stdin=bad)
        self.assertIsInstance(exc, SystemExit)
        self.assertNotEqual(exc.code, 0)
        self.assertNotIn(bad, str(exc.code) + out + err)
        self.assertEqual(net.calls, [], 'requests made with an invalid key')
        self.assertIsNone(report)

    def test_key_only_in_authorization_header_to_aramgg_api(self):
        code, out, err, report, net, exc = run_probe(aramgg_json_respond(), key_stdin=SYNTHETIC_KEY)
        self.assertIsNone(exc)
        credited = []
        for call in net.calls:
            req = call['request']
            host = urlparse(call['url']).hostname
            self.assertNotIn(SYNTHETIC_KEY, call['url'])
            data = call['data'] or b''
            self.assertNotIn(SYNTHETIC_KEY.encode(), data if isinstance(data, bytes) else str(data).encode())
            for name, value in req.header_items():
                if SYNTHETIC_KEY in str(value):
                    self.assertEqual(name.lower(), 'authorization', call['url'])
                    self.assertEqual(host, 'data.dtodo.cn', call['url'])
                    credited.append(call['url'])
        self.assertTrue(credited, 'no credited request reached the ARAMGG API')

    def test_key_never_in_report_or_output(self):
        code, out, err, report, net, exc = run_probe(aramgg_json_respond(), key_stdin=SYNTHETIC_KEY)
        self.assertIsNone(exc)
        self.assertIsNotNone(report)
        self.assert_key_absent(report, out, err)

    def test_response_echoing_key_stops_without_saving(self):
        def respond(url, req):
            if urlparse(url).hostname == 'data.dtodo.cn':
                return b'{"synthetic_echo": "' + SYNTHETIC_KEY.encode() + b'"}'
            raise HTTPError(url, 403, 'synthetic', {}, io.BytesIO(b''))
        code, out, err, report, net, exc = run_probe(respond, key_stdin=SYNTHETIC_KEY)
        self.assertTrue(any(urlparse(c['url']).hostname == 'data.dtodo.cn' for c in net.calls))
        self.assertIsNone(report, 'report saved after the response echoed the key')
        self.assertTrue(exc is not None or code not in (0, None), 'program did not stop')
        self.assert_key_absent(out, err, str(exc) if exc else '',
                               str(getattr(exc, 'code', '')) if exc else '')

    def test_non_json_response_echoing_key_also_stops_without_saving(self):
        # Spec: "se a resposta contiver a chave, o programa para sem salvar nada" -- regardless of format.
        echo = b'<html>synthetic error page ' + SYNTHETIC_KEY.encode() + b'</html>'
        code, out, err, report, net, exc = run_probe(aramgg_json_respond(credited=echo), key_stdin=SYNTHETIC_KEY)
        self.assertTrue(any('Authorization' in dict(c['request'].header_items()) for c in net.calls),
                        'credited request was not made')
        self.assertIsNone(report, 'report saved after the response echoed the key')
        self.assertTrue(exc is not None or code not in (0, None), 'program did not stop')
        self.assert_key_absent(out, err, str(exc) if exc else '')

    def test_without_key_aramgg_tests_only_public_config(self):
        code, out, err, report, net, exc = run_probe(lambda u, r: SYNTHETIC_BODY)
        self.assertIsNone(exc)
        data = json.loads(report)
        rows = [r for r in data['requests'] if r['source'] == 'aramgg']
        self.assertTrue(rows)
        for row in rows:
            self.assertTrue(urlparse(row['url']).path.endswith('config.json'), row['url'])
        for call in net.calls:
            self.assertIsNone(call['request'].get_header('Authorization'), call['url'])


class StaticKeyRules(unittest.TestCase):
    """CLAUDE.md: never put the ARAMGG key in arguments, code, logs or docs."""

    def test_probe_source_has_no_literal_key(self):
        text = (ROOT/'tools/data/ci_probe.py').read_text(encoding='utf-8')
        self.assertIsNone(re.search(r'hx_live_[0-9a-fA-F]{6,}', text))

    def test_workflow_never_passes_key_as_argument(self):
        workflow = ROOT/'.github/workflows/data-probe.yml'
        text = workflow.read_text(encoding='utf-8')
        self.assertIsNone(re.search(r'hx_live_[0-9a-fA-F]{6,}', text))
        lines = [l for l in text.splitlines() if 'ci_probe.py' in l]
        self.assertTrue(lines)
        for line in lines:
            after = line.split('ci_probe.py', 1)[1]
            self.assertNotIn('ARAMGG_API_KEY', after, line)
            self.assertNotIn('secrets.', after, line)

    def test_probe_has_no_key_argument_option(self):
        # Only a boolean --aramgg-key-stdin; no option that takes the key value.
        text = (ROOT/'tools/data/ci_probe.py').read_text(encoding='utf-8')
        for option in re.findall(r"add_argument\('(--[a-z-]+)'([^)]*)\)", text):
            if 'key' in option[0]:
                self.assertIn("action='store_true'", option[1], option[0])


if __name__ == '__main__':
    unittest.main()
