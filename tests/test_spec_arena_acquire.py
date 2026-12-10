"""Testes de especificação da aquisição de Arena (tools.arena.acquire).

Expectativas derivadas de docs/arena/design.md ("Divisão Mayhem x Arena", "Aquisição (fase 1)"),
do pedido do coordenador e das regras do CLAUDE.md (não contornar bloqueio HTTP, preservar
respostas brutas com hash). Política de retry do projeto: HANDOFF.md (retry.py repete
rede/timeout/5xx até 3 vezes, nunca 4xx).

Tudo sintético: uma "web sintética" responde no lugar das fontes, pasta temporária como raiz,
sleep falso. Nenhuma requisição de rede.
"""
import email.message
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse
import urllib.request
import urllib.response

from tools.arena import acquire

ROOT = Path(__file__).resolve().parents[1]
SYNTHETIC_DATE = 'Wed, 09 Dec 2026 12:00:00 GMT'


def sha256(data):
    return hashlib.sha256(data).hexdigest()


class SyntheticResponse:
    def __init__(self, body, url, status=200, headers=None):
        self._body = body
        self.url = url
        self.status = status
        self.headers = email.message.Message()
        for key, value in (headers or {}).items():
            self.headers[key] = value

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class SyntheticWeb:
    """Fake opener. Champions 1..n in the OP.GG catalog; only 1 and 2 have Arena games.

    Blitz: champions 1 and 2 return data (patch 16.24), the rest return an empty `data`
    (no_data). ArenaSweats: index with two slugs.
    `overrides` maps a predicate-name -> response: bytes, int (HTTP error) or callable(url).
    """

    def __init__(self, champions=4, blitz_with_data=(1, 2)):
        self.champions = list(range(1, champions + 1))
        self.blitz_with_data = set(blitz_with_data)
        self.calls = []
        self.overrides = []     # list of (predicate(url) -> bool, response)
        self.final_url = {}     # url -> final url reported by the response

    # -- helpers to query the log -------------------------------------------------------
    def blitz_ids(self):
        out = []
        for url in self.calls:
            parsed = urlparse(url)
            if parsed.hostname == 'data.v2.iesdev.com':
                out.append(int(parse_qs(parsed.query)['champion_id'][0]))
        return out

    def host_calls(self, host):
        return [u for u in self.calls if urlparse(u).hostname == host]

    def override(self, predicate, response):
        self.overrides.append((predicate, response))

    # -- routing ------------------------------------------------------------------------
    def default(self, url):
        parsed = urlparse(url)
        host, path = parsed.hostname, parsed.path
        if host == 'lol-api-champion.op.gg':
            if path.endswith('/meta/champions'):
                return json.dumps({'data': [{'id': c, 'key': f'Synthetic{c}', 'name': f'Synthetic {c}'}
                                            for c in self.champions]}).encode()
            if path.endswith('/meta/augments'):
                return json.dumps({'data': [{'id': 1, 'name': 'Synthetic augment'}]}).encode()
            if path.endswith('/meta/items'):   # design.md "Builds de Arena": catálogo de itens en_US/pt_BR
                return json.dumps({'data': [{'id': 223089, 'name': 'Synthetic item'}]}).encode()
            if path.endswith('/champions/arena/versions'):
                return json.dumps({'data': ['16.23', '16.22']}).encode()
            if path.endswith('/champions/arena'):
                rows = [{'id': c, 'average_stats': ({'play': 10} if c in (1, 2) else None)}
                        for c in self.champions]
                return json.dumps({'data': rows}).encode()
            if re.search(r'/champions/arena/\d+$', path):
                return json.dumps({'data': {'synthetic': True}}).encode()
        if host == 'data.v2.iesdev.com':
            cid = int(parse_qs(parsed.query)['champion_id'][0])
            rows = [{'patch': '16.24', 'champion_id': cid}] if cid in self.blitz_with_data else []
            return json.dumps({'data': rows}).encode()
        if host == 'arenasweats.lol':
            if path == '/pages/champions/':
                return (b'<a href="/pages/champions/jax/">Jax</a>'
                        b'<a href="/pages/champions/annie/">Annie</a>')
            if path == '/pages/augments/':
                return b'<html>synthetic augments</html>'
            if path.startswith('/pages/champions/'):
                return b'<html><span>Patch 26.24</span><tr data-kind="gold"></tr></html>'
        return 404

    def __call__(self, request, timeout=None):
        url = request.full_url if hasattr(request, 'full_url') else request
        self.calls.append(url)
        response = None
        for predicate, value in self.overrides:
            if predicate(url):
                response = value(url) if callable(value) else value
                break
        if response is None:
            response = self.default(url)
        if isinstance(response, int):
            raise HTTPError(url, response, 'synthetic', email.message.Message(), io.BytesIO(b''))
        if isinstance(response, Exception):
            raise response
        return SyntheticResponse(response, self.final_url.get(url, url), headers={
            'Date': SYNTHETIC_DATE, 'Content-Type': 'application/json',
            'Last-Modified': SYNTHETIC_DATE, 'ETag': '"synthetic-etag"'})


def blitz_id(cid):
    return lambda url: urlparse(url).hostname == 'data.v2.iesdev.com' and \
        parse_qs(urlparse(url).query).get('champion_id') == [str(cid)]


def opgg_meta_champions(url):
    return urlparse(url).hostname == 'lol-api-champion.op.gg' and urlparse(url).path.endswith('/meta/champions')


def sweats_index(url):
    return urlparse(url).hostname == 'arenasweats.lol' and urlparse(url).path == '/pages/champions/'


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / 'intake'
        self.root.mkdir()
        self.sleeps = []
        self.print_patch = mock.patch('builtins.print')   # retry log noise
        self.print_patch.start()

    def tearDown(self):
        self.print_patch.stop()
        self._tmp.cleanup()

    def fetcher(self, web, round_name='synthetic-round'):
        workspace = acquire.round_workspace(round_name, self.root)
        return acquire.Fetcher(workspace, pause=0, opener=web, sleep=self.sleeps.append)

    def run_round(self, web, sources=acquire.SOURCES, round_name='synthetic-round', limit=None):
        return acquire.run(round_name, sources, limit, root=self.root, fetcher=self.fetcher(web, round_name))

    def manifest(self, round_name='synthetic-round'):
        return json.loads((self.root / round_name / 'manifest.json').read_text(encoding='utf-8'))


# ---------------------------------------------------------------------------------------
# Allowlist de hosts, só https, redirecionamento recusado antes de ser seguido
# ---------------------------------------------------------------------------------------
class AllowlistTests(Base):
    def test_allowed_hosts_are_exactly_the_three_sources(self):
        # design.md "Aquisição": OP.GG, Blitz e ArenaSweats
        self.assertEqual(set(acquire.HOSTS), {'lol-api-champion.op.gg', 'data.v2.iesdev.com', 'arenasweats.lol'})

    def test_plain_http_is_refused_before_any_request(self):
        web = SyntheticWeb()
        with self.assertRaises(Exception):
            self.fetcher(web).get('http://arenasweats.lol/pages/champions/', 'arenasweats/x.html')
        self.assertEqual(web.calls, [])

    def test_unlisted_host_is_refused_before_any_request(self):
        web = SyntheticWeb()
        for url in ('https://www.metasrc.com/lol/arena/champions/jax/build',
                    'https://arena-assistant.com/api/champion/24/build-snapshot/v1',
                    'https://arenasweats.lol.evil.example/pages/',
                    'https://arenasweats.lol@evil.example/pages/'):
            with self.subTest(url=url):
                with self.assertRaises(Exception):
                    self.fetcher(web).get(url, 'arenasweats/x.html')
        self.assertEqual(web.calls, [])

    def test_response_ending_off_allowlist_is_not_stored(self):
        # Opener reports a final URL outside the list (a redirect followed elsewhere): refuse it.
        web = SyntheticWeb()
        url = 'https://arenasweats.lol/pages/augments/'
        web.final_url[url] = 'https://evil.example/pages/augments/'
        fetcher = self.fetcher(web)
        with self.assertRaises(Exception):
            fetcher.get(url, 'arenasweats/augments-index.html')
        stored = list((self.root / 'synthetic-round').rglob('*.gz'))
        self.assertEqual(stored, [])


def _fake_https_open(routes, log):
    """Replacement for HTTPSHandler.https_open/HTTPHandler.http_open: no socket."""
    def https_open(self, req):
        url = req.full_url
        log.append(url)
        code, location = routes.get(url, (200, None))
        headers = email.message.Message()
        if location:
            headers['Location'] = location
        response = urllib.response.addinfourl(io.BytesIO(b'synthetic'), headers, url, code)
        response.msg = 'Found' if location else 'OK'
        return response
    return https_open


class DefaultOpenerRedirectTests(Base):
    """The real opener (acquire.default_opener) with the socket layer replaced."""

    def open_with(self, routes, url):
        log = []
        fake = _fake_https_open(routes, log)
        with mock.patch.object(urllib.request.HTTPSHandler, 'https_open', fake), \
                mock.patch.object(urllib.request.HTTPHandler, 'http_open', fake):
            opener = acquire.default_opener()
            try:
                with opener(urllib.request.Request(url), timeout=5) as response:
                    response.read()
                error = None
            except Exception as exc:   # noqa: BLE001 - any refusal is acceptable
                error = exc
        return log, error

    def test_redirect_to_unlisted_host_is_refused_before_being_followed(self):
        start = 'https://arenasweats.lol/pages/champions/'
        evil = 'https://evil.example/pages/champions/'
        log, error = self.open_with({start: (302, evil)}, start)
        self.assertIsNotNone(error)
        self.assertNotIn(evil, log)

    def test_redirect_to_plain_http_is_refused_before_being_followed(self):
        start = 'https://arenasweats.lol/pages/champions/'
        downgrade = 'http://arenasweats.lol/pages/champions/'
        log, error = self.open_with({start: (301, downgrade)}, start)
        self.assertIsNotNone(error)
        self.assertNotIn(downgrade, log)

    def test_redirect_inside_allowlist_is_followed(self):
        # controle positivo: a allowlist não pode bloquear tudo
        start = 'https://arenasweats.lol/pages/champions'
        target = 'https://arenasweats.lol/pages/champions/'
        log, error = self.open_with({start: (301, target)}, start)
        self.assertIsNone(error)
        self.assertEqual(log, [start, target])


# ---------------------------------------------------------------------------------------
# Resposta bruta byte a byte, gzip em disco, .meta.json com URL e SHA-256
# ---------------------------------------------------------------------------------------
class RawStorageTests(Base):
    URL = 'https://arenasweats.lol/pages/augments/'
    # bytes que não são UTF-8 válido, CRLF e NUL: precisam voltar idênticos
    BODY = b'\xff\xfe<html>\r\nsynthetic\x00\xc3\x28 bytes\r\n</html>'

    def fetch_once(self):
        web = SyntheticWeb()
        web.override(lambda url: url == self.URL, self.BODY)
        self.fetcher(web).get(self.URL, 'arenasweats/augments-index.html')
        raw = self.root / 'synthetic-round' / 'raw' / 'arenasweats'
        return raw / 'augments-index.html.gz', raw / 'augments-index.html.meta.json'

    def test_body_is_stored_gzip_byte_for_byte(self):
        body_path, _ = self.fetch_once()
        self.assertEqual(gzip.decompress(body_path.read_bytes()), self.BODY)

    def test_meta_has_url(self):
        _, meta_path = self.fetch_once()
        meta = json.loads(meta_path.read_text(encoding='utf-8'))
        self.assertEqual(meta['url'], self.URL)

    def test_meta_sha256_is_of_original_bytes_not_gzip(self):
        body_path, meta_path = self.fetch_once()
        meta = json.loads(meta_path.read_text(encoding='utf-8'))
        self.assertEqual(meta['sha256'], sha256(self.BODY))
        self.assertNotEqual(meta['sha256'], sha256(body_path.read_bytes()))

    def test_meta_has_size_status_and_kept_headers(self):
        # design.md: status, data, cabeçalhos Date/Content-Type/Last-Modified/ETag, tamanho
        _, meta_path = self.fetch_once()
        meta = json.loads(meta_path.read_text(encoding='utf-8'))
        self.assertEqual(meta['bytes'], len(self.BODY))
        self.assertEqual(meta['status'], 200)
        for header, value in (('Date', SYNTHETIC_DATE), ('Content-Type', 'application/json'),
                              ('Last-Modified', SYNTHETIC_DATE), ('ETag', '"synthetic-etag"')):
            with self.subTest(header=header):
                self.assertEqual(meta['headers'][header], value)

    def test_full_round_keeps_every_response_under_raw_source_with_receipt(self):
        web = SyntheticWeb()
        self.run_round(web)
        workspace = self.root / 'synthetic-round'
        bodies = sorted(workspace.rglob('*.gz'))
        # uma resposta guardada por requisição feita
        self.assertEqual(len(bodies), len(web.calls))
        for body in bodies:
            with self.subTest(body=body.name):
                source = body.relative_to(workspace / 'raw').parts[0]
                self.assertIn(source, acquire.SOURCES)
                meta = body.with_name(body.name[:-3] + '.meta.json')
                self.assertTrue(meta.exists())
                receipt = json.loads(meta.read_text(encoding='utf-8'))
                self.assertEqual(receipt['sha256'], sha256(gzip.decompress(body.read_bytes())))
                self.assertIn(receipt['url'], web.calls)


# ---------------------------------------------------------------------------------------
# Retomada: reaproveita o que está em disco quando URL e hash batem; histórico no manifesto
# ---------------------------------------------------------------------------------------
class ResumeTests(Base):
    def test_rerun_same_round_reuses_disk_without_new_requests(self):
        self.run_round(SyntheticWeb())
        second = SyntheticWeb()
        self.run_round(second)
        self.assertEqual(second.calls, [])

    def test_rerun_refetches_when_stored_hash_does_not_match(self):
        self.run_round(SyntheticWeb())
        meta_path = self.root / 'synthetic-round' / 'raw' / 'blitz' / 'champion-1.json.meta.json'
        if not meta_path.exists():   # nome do arquivo é detalhe; achar o recibo da Blitz para o campeão 1
            metas = [p for p in (self.root / 'synthetic-round' / 'raw' / 'blitz').glob('*.meta.json')
                     if 'champion_id=1' in json.loads(p.read_text(encoding='utf-8'))['url']]
            self.assertEqual(len(metas), 1)
            meta_path = metas[0]
        meta = json.loads(meta_path.read_text(encoding='utf-8'))
        meta['sha256'] = '0' * 64
        meta_path.write_text(json.dumps(meta), encoding='utf-8')
        second = SyntheticWeb()
        self.run_round(second)
        self.assertEqual(second.blitz_ids(), [1])
        self.assertEqual(len(second.calls), 1)

    def test_same_name_with_different_url_is_refetched(self):
        web = SyntheticWeb()
        fetcher = self.fetcher(web)
        fetcher.get('https://arenasweats.lol/pages/champions/jax/', 'arenasweats/page.html')
        fetcher.get('https://arenasweats.lol/pages/champions/annie/', 'arenasweats/page.html')
        self.assertEqual(len(web.calls), 2)

    def test_same_url_and_hash_is_reused_by_fetcher(self):
        web = SyntheticWeb()
        url = 'https://arenasweats.lol/pages/champions/jax/'
        first, _ = self.fetcher(web).get(url, 'arenasweats/champion-jax.html')
        second, _ = self.fetcher(web).get(url, 'arenasweats/champion-jax.html')
        self.assertEqual(len(web.calls), 1)
        self.assertEqual(first, second)

    def test_manifest_keeps_history_of_previous_attempts(self):
        for _ in range(3):
            self.run_round(SyntheticWeb())
        manifest = self.manifest()
        # 3 execuções -> 2 anteriores no histórico
        self.assertEqual(len(manifest['previous_attempts']), 2)

    def test_previous_attempt_records_earlier_block(self):
        blocked = SyntheticWeb()
        blocked.override(blitz_id(1), 403)
        self.run_round(blocked)
        self.run_round(SyntheticWeb())
        history = self.manifest()['previous_attempts']
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]['blitz']['status'], 'blocked')


# ---------------------------------------------------------------------------------------
# Nome da rodada validado; pasta dentro de data/arena/intake/
# ---------------------------------------------------------------------------------------
class RoundNameTests(Base):
    def test_default_intake_is_data_arena_intake(self):
        self.assertEqual(acquire.round_workspace('2026-12-09').resolve(),
                         (ROOT / 'data' / 'arena' / 'intake' / '2026-12-09').resolve())

    def test_valid_date_round_stays_inside_root(self):
        workspace = acquire.round_workspace('2026-12-09', self.root)
        self.assertEqual(workspace.resolve().parent, self.root.resolve())

    def test_escaping_round_names_are_refused(self):
        outside = Path(self._tmp.name) / 'escaped'
        for name in ('../x', '..', '.', '', '../../x', 'a/../../x', str(outside), '..\\x',
                     'C:\\Windows\\Temp\\x'):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    acquire.round_workspace(name, self.root)

    def test_refused_round_creates_nothing_and_makes_no_request(self):
        web = SyntheticWeb()
        with self.assertRaises(ValueError):
            acquire.run('../x', acquire.SOURCES, None, root=self.root,
                        fetcher=acquire.Fetcher(self.root, pause=0, opener=web, sleep=self.sleeps.append))
        self.assertFalse((Path(self._tmp.name) / 'x').exists())
        self.assertEqual(web.calls, [])


# ---------------------------------------------------------------------------------------
# Catálogo e Blitz para todo o catálogo; sem dados = no_data
# ---------------------------------------------------------------------------------------
class CatalogCoverageTests(Base):
    def test_blitz_is_asked_for_every_catalog_champion(self):
        # catálogo 1..6; só 1 e 2 têm jogos na OP.GG -> Blitz ainda pergunta pelos 6
        web = SyntheticWeb(champions=6)
        self.run_round(web)
        self.assertEqual(sorted(web.blitz_ids()), [1, 2, 3, 4, 5, 6])

    def test_blitz_empty_answer_counts_as_no_data_not_error(self):
        # 1 e 2 com dados, 3 e 4 vazios -> ok=2, no_data=2, errors=[]
        self.run_round(SyntheticWeb(champions=4))
        blitz = self.manifest()['blitz']
        self.assertEqual(blitz['ok'], 2)
        self.assertEqual(blitz['no_data'], 2)
        self.assertEqual(blitz['errors'], [])

    def test_blitz_only_empty_answers_is_not_a_failure(self):
        self.run_round(SyntheticWeb(champions=7, blitz_with_data=()))
        blitz = self.manifest()['blitz']
        self.assertEqual(blitz['no_data'], 7)
        self.assertEqual(blitz['errors'], [])
        self.assertNotIn(blitz['status'], ('failed', 'blocked', 'skipped'))

    def test_manifest_records_patches_seen(self):
        # design.md: manifesto com "patches vistos"; Blitz 16.24 e ArenaSweats 26.24 sintéticos
        self.run_round(SyntheticWeb())
        text = json.dumps(self.manifest())
        self.assertIn('16.24', text)
        self.assertIn('26.24', text)

    def test_all_three_sources_reach_their_hosts(self):
        web = SyntheticWeb()
        self.run_round(web)
        for host in acquire.HOSTS:
            with self.subTest(host=host):
                self.assertTrue(web.host_calls(host))


# ---------------------------------------------------------------------------------------
# 401/403/429: fonte bloqueada, sem nova tentativa, as outras seguem; nunca "skipped"
# ---------------------------------------------------------------------------------------
class SourceBlockedTests(Base):
    CODES = (401, 403, 429)

    def test_blitz_block_stops_blitz_without_retry(self):
        for code in self.CODES:
            with self.subTest(code=code):
                web = SyntheticWeb(champions=4)
                web.override(blitz_id(2), code)
                self.run_round(web, round_name=f'blitz-{code}')
                blitz = self.manifest(f'blitz-{code}')['blitz']
                self.assertEqual(blitz['status'], 'blocked')
                self.assertTrue(blitz.get('reason'))
                # pediu 1, bloqueou no 2 (uma vez só), não pediu 3 e 4
                self.assertEqual(web.blitz_ids(), [1, 2])

    def test_blitz_block_does_not_stop_other_sources(self):
        for code in self.CODES:
            with self.subTest(code=code):
                web = SyntheticWeb(champions=4)
                web.override(blitz_id(1), code)
                self.run_round(web, round_name=f'others-{code}')
                manifest = self.manifest(f'others-{code}')
                self.assertNotIn(manifest['opgg']['status'], ('blocked', 'failed', 'skipped'))
                self.assertNotIn(manifest['arenasweats']['status'], ('blocked', 'failed', 'skipped'))
                self.assertIn('https://arenasweats.lol/pages/champions/jax/', web.calls)

    def test_block_is_not_retried_and_no_sleep_for_retry(self):
        web = SyntheticWeb()
        web.override(sweats_index, 429)
        fetcher = self.fetcher(web)
        with self.assertRaises(Exception):
            fetcher.get('https://arenasweats.lol/pages/champions/', 'arenasweats/champions-index.html')
        self.assertEqual(len(web.calls), 1)
        self.assertTrue(all(s == 0 for s in self.sleeps), self.sleeps)

    def test_opgg_catalog_block_is_blocked_not_skipped_and_arenasweats_runs(self):
        for code in self.CODES:
            with self.subTest(code=code):
                web = SyntheticWeb()
                web.override(opgg_meta_champions, code)
                self.run_round(web, round_name=f'catalog-{code}')
                manifest = self.manifest(f'catalog-{code}')
                self.assertEqual(manifest['opgg']['status'], 'blocked')
                self.assertTrue(manifest['opgg'].get('reason'))
                self.assertEqual(len(web.host_calls('lol-api-champion.op.gg')), 1)
                self.assertEqual(web.blitz_ids(), [])
                self.assertIn('https://arenasweats.lol/pages/champions/jax/', web.calls)

    def test_opgg_catalog_block_is_recorded_even_when_only_blitz_requested(self):
        # --sources blitz ainda consulta o catálogo da OP.GG; o 403 dela precisa aparecer
        # como bloqueio no manifesto (regra: bloqueio com status "blocked" e motivo, nunca
        # escondido como "skipped").
        web = SyntheticWeb()
        web.override(opgg_meta_champions, 403)
        self.run_round(web, sources=('blitz',))
        manifest = self.manifest()
        self.assertEqual(manifest['opgg']['status'], 'blocked')
        self.assertTrue(manifest['opgg'].get('reason'))

    def test_arenasweats_block_marks_it_blocked_and_others_complete(self):
        web = SyntheticWeb()
        web.override(sweats_index, 403)
        self.run_round(web)
        manifest = self.manifest()
        self.assertEqual(manifest['arenasweats']['status'], 'blocked')
        self.assertEqual(len(web.host_calls('arenasweats.lol')), 1)
        self.assertNotIn(manifest['blitz']['status'], ('blocked', 'failed', 'skipped'))

    def test_opgg_champion_block_stops_opgg_but_blitz_and_arenasweats_run(self):
        web = SyntheticWeb(champions=4)
        web.override(lambda url: re.search(r'/champions/arena/1\?', url) is not None, 403)
        self.run_round(web)
        manifest = self.manifest()
        self.assertEqual(manifest['opgg']['status'], 'blocked')
        self.assertEqual(sorted(web.blitz_ids()), [1, 2, 3, 4])
        self.assertNotIn(manifest['arenasweats']['status'], ('blocked', 'failed', 'skipped'))


# ---------------------------------------------------------------------------------------
# Falha de formato/erro inesperado: "failed", sem impedir as outras
# ---------------------------------------------------------------------------------------
class SourceFailureTests(Base):
    def test_opgg_catalog_bad_format_fails_opgg_and_arenasweats_still_runs(self):
        web = SyntheticWeb()
        web.override(opgg_meta_champions, b'<html>not json</html>')
        self.run_round(web)
        manifest = self.manifest()
        self.assertEqual(manifest['opgg']['status'], 'failed')
        self.assertTrue(manifest['opgg'].get('reason'))
        self.assertEqual(web.blitz_ids(), [])   # sem catálogo, Blitz fica sem lista
        self.assertNotIn(manifest['arenasweats']['status'], ('blocked', 'failed', 'skipped'))
        self.assertIn('https://arenasweats.lol/pages/champions/annie/', web.calls)

    def test_opgg_catalog_failure_does_not_mark_blitz_blocked(self):
        web = SyntheticWeb()
        web.override(opgg_meta_champions, b'{"unexpected": 1}')
        self.run_round(web)
        self.assertNotEqual(self.manifest()['blitz']['status'], 'blocked')

    def test_arenasweats_index_without_links_fails_only_arenasweats(self):
        web = SyntheticWeb()
        web.override(sweats_index, b'<html>synthetic page without champion links</html>')
        self.run_round(web)
        manifest = self.manifest()
        self.assertEqual(manifest['arenasweats']['status'], 'failed')
        self.assertTrue(manifest['arenasweats'].get('reason'))
        self.assertNotIn(manifest['opgg']['status'], ('blocked', 'failed', 'skipped'))
        self.assertNotIn(manifest['blitz']['status'], ('blocked', 'failed', 'skipped'))

    def test_unexpected_exception_in_first_source_does_not_stop_later_ones(self):
        # erro não HTTP (ex.: RuntimeError) no catálogo da OP.GG
        web = SyntheticWeb()
        web.override(opgg_meta_champions, lambda url: RuntimeError('synthetic unexpected'))
        self.run_round(web)
        manifest = self.manifest()
        self.assertEqual(manifest['opgg']['status'], 'failed')
        self.assertIn('https://arenasweats.lol/pages/champions/jax/', web.calls)


# ---------------------------------------------------------------------------------------
# Erro por campeão registrado; 5 erros consecutivos param a fonte
# ---------------------------------------------------------------------------------------
class PerChampionErrorTests(Base):
    def test_champion_404_is_recorded_and_others_continue(self):
        web = SyntheticWeb(champions=4)
        web.override(blitz_id(2), 404)
        self.run_round(web)
        blitz = self.manifest()['blitz']
        self.assertEqual(sorted(web.blitz_ids()), [1, 2, 3, 4])
        self.assertEqual(len(blitz['errors']), 1)
        self.assertEqual(blitz['errors'][0]['champion'], 2)
        # 1 com dados -> ok; 3 e 4 vazios -> no_data
        self.assertEqual((blitz['ok'], blitz['no_data']), (1, 2))
        self.assertNotIn(blitz['status'], ('failed', 'blocked'))

    def test_champion_404_is_not_retried(self):
        web = SyntheticWeb(champions=4)
        web.override(blitz_id(2), 404)
        self.run_round(web)
        self.assertEqual(web.blitz_ids().count(2), 1)

    def test_five_consecutive_errors_stop_the_source_as_failed(self):
        web = SyntheticWeb(champions=8)
        web.override(lambda url: urlparse(url).hostname == 'data.v2.iesdev.com', 404)
        self.run_round(web)
        manifest = self.manifest()
        self.assertEqual(manifest['blitz']['status'], 'failed')
        self.assertEqual(len(manifest['blitz']['errors']), 5)
        self.assertEqual(len(web.blitz_ids()), 5)     # 6º em diante não é pedido
        self.assertIn('https://arenasweats.lol/pages/champions/jax/', web.calls)

    def test_four_consecutive_errors_do_not_stop_the_source(self):
        web = SyntheticWeb(champions=5)
        web.override(lambda url: blitz_id(5)(url) is False and
                     urlparse(url).hostname == 'data.v2.iesdev.com', 404)
        self.run_round(web)
        blitz = self.manifest()['blitz']
        self.assertEqual(sorted(web.blitz_ids()), [1, 2, 3, 4, 5])
        self.assertEqual(len(blitz['errors']), 4)
        self.assertNotEqual(blitz['status'], 'failed')

    def test_success_resets_the_consecutive_count(self):
        # 1-4 erro, 5 ok, 6-9 erro -> 8 erros não consecutivos (máx. 4 seguidos), todos pedidos
        web = SyntheticWeb(champions=9, blitz_with_data=(5,))
        web.override(lambda url: urlparse(url).hostname == 'data.v2.iesdev.com' and not blitz_id(5)(url), 404)
        self.run_round(web)
        blitz = self.manifest()['blitz']
        self.assertEqual(sorted(web.blitz_ids()), list(range(1, 10)))
        self.assertEqual(len(blitz['errors']), 8)
        self.assertEqual(blitz['ok'], 1)
        self.assertNotEqual(blitz['status'], 'failed')

    def test_arenasweats_champion_error_is_recorded_and_others_continue(self):
        web = SyntheticWeb()
        web.override(lambda url: url == 'https://arenasweats.lol/pages/champions/annie/', 404)
        self.run_round(web)
        sweats = self.manifest()['arenasweats']
        self.assertIn('https://arenasweats.lol/pages/champions/jax/', web.calls)
        self.assertEqual(len(sweats['errors']), 1)
        self.assertNotIn(sweats['status'], ('failed', 'blocked'))


# ---------------------------------------------------------------------------------------
# 5xx/rede seguem a política de retry do projeto (até 3 tentativas)
# ---------------------------------------------------------------------------------------
class TransientRetryTests(Base):
    def test_5xx_is_retried_and_success_is_kept(self):
        web = SyntheticWeb()
        answers = iter([503, 502])
        url = 'https://arenasweats.lol/pages/augments/'
        web.override(lambda u: u == url, lambda u: next(answers, b'<html>synthetic ok</html>'))
        payload, _ = self.fetcher(web).get(url, 'arenasweats/augments-index.html')
        self.assertEqual(payload, b'<html>synthetic ok</html>')
        self.assertEqual(web.calls.count(url), 3)

    def test_persistent_5xx_champion_is_recorded_after_three_attempts(self):
        web = SyntheticWeb(champions=4)
        web.override(blitz_id(3), 503)
        self.run_round(web)
        blitz = self.manifest()['blitz']
        self.assertEqual(web.blitz_ids().count(3), 3)
        self.assertEqual([e['champion'] for e in blitz['errors']], [3])
        self.assertIn(4, web.blitz_ids())


# ---------------------------------------------------------------------------------------
# Ritmo: uma requisição por vez, 1,2 s entre elas
# ---------------------------------------------------------------------------------------
class PaceTests(Base):
    def test_default_pause_is_one_point_two_seconds(self):
        self.assertAlmostEqual(acquire.PAUSE, 1.2)

    def test_consecutive_requests_wait_for_the_pause(self):
        web = SyntheticWeb()
        workspace = acquire.round_workspace('pace', self.root)
        fetcher = acquire.Fetcher(workspace, opener=web, sleep=self.sleeps.append)   # pausa padrão
        fetcher.get('https://arenasweats.lol/pages/champions/jax/', 'arenasweats/a.html')
        fetcher.get('https://arenasweats.lol/pages/champions/annie/', 'arenasweats/b.html')
        # entre a 1ª e a 2ª requisição (sleep falso, sem tempo real decorrido) espera ~1,2 s
        self.assertTrue(any(1.0 < s <= 1.2 for s in self.sleeps), self.sleeps)


if __name__ == '__main__':
    unittest.main()
