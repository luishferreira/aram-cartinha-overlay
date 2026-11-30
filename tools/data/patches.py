"""Patch maintenance journal. Only check/notes access the network; never activates app data."""
import argparse
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import unicodedata
import urllib.parse
import urllib.request

from tools.data.mayhem_data.common import ROOT, atomic_json, digest, file_digest, now, read

INDEX = 'https://www.leagueoflegends.com/pt-br/news/tags/patch-notes/'


def patch_key(value):
    if not re.fullmatch(r'\d{2}\.\d{1,2}', value):
        raise ValueError('Use a patch such as 26.23')
    result = tuple(map(int, value.split('.')))
    if result[1] < 1:
        raise ValueError('Patch number must be positive')
    return result


def official_url(url):
    value = urllib.parse.urlsplit(url)
    if (value.scheme != 'https' or value.hostname != 'www.leagueoflegends.com'
            or value.username or value.password or value.port or value.query or value.fragment):
        raise ValueError('Use a direct HTTPS Riot patch-notes URL')
    if not re.fullmatch(r'/[a-z]{2}-[a-z]{2}/news/(?:game-updates/(?:league-of-legends-)?patch-\d+-\d+-notes|tags/patch-notes)/?', value.path):
        raise ValueError('Unexpected Riot patch-notes path')
    return urllib.parse.urlunsplit((value.scheme,value.netloc,value.path.rstrip('/')+'/', '', ''))


class RiotRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, url):
        official_url(url)
        return super().redirect_request(request, fp, code, message, headers, url)


def download(url):
    request = urllib.request.Request(official_url(url), headers={'User-Agent':'AramCartinhaPatchResearch/1.0'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), RiotRedirect())
    with opener.open(request, timeout=30) as response:
        official_url(response.url)
        if 'text/html' not in response.headers.get('Content-Type', ''):
            raise ValueError('Expected an HTML patch-notes page')
        data = response.read(8*1024*1024+1)
        if len(data) > 8*1024*1024:
            raise ValueError('Patch page exceeds size limit')
        return data


class NoteHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks, self.text = [], []
        self.tag, self.depth, self.hidden = None, 0, 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script','style'):
            self.hidden += 1
        if self.hidden:
            return
        if self.tag:
            if tag == self.tag:
                self.depth += 1
            if tag == 'br':
                self.text.append(' ')
        elif tag in ('h1','h2','h3','h4','h5','h6','p','li'):
            self.tag, self.depth, self.text = tag, 1, []

    def handle_endtag(self, tag):
        if tag in ('script','style'):
            self.hidden = max(0, self.hidden-1)
            return
        if not self.hidden and tag == self.tag:
            self.depth -= 1
            if self.depth == 0:
                text = re.sub(r'\s+', ' ', ''.join(self.text)).strip()
                if text:
                    self.blocks.append({'tag':self.tag, 'text':text})
                self.tag = None

    def handle_data(self, value):
        if self.tag and not self.hidden:
            self.text.append(value)


def mayhem_section(data, expected_patch=None):
    parser = NoteHTML()
    parser.feed(data.decode('utf-8-sig'))
    if expected_patch and not any(b['tag'] == 'h1' and any(patch_key(m) == patch_key(expected_patch)
        for m in re.findall(r'\b\d{2}\.\d{1,2}\b',b['text'])) for b in parser.blocks):
        raise ValueError('Article title does not match the patch URL')
    blocks, active = [], False
    for block in parser.blocks:
        normalized = ''.join(c for c in unicodedata.normalize('NFKD', block['text']).casefold() if c.isalnum())
        if block['tag'] in ('h1','h2'):
            if active:
                break
            active = normalized in ('arammayhem','aramdesordem')
        if active:
            blocks.append(block)
    if len(blocks) < 2:
        raise ValueError('Mayhem section was not found; keep the previous notes and inspect the HTML parser')
    return blocks


class PatchLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.patches = set()

    def handle_starttag(self, tag, attrs):
        if tag != 'a':
            return
        href = dict(attrs).get('href','')
        url = urllib.parse.urljoin(INDEX, href)
        try:
            url = official_url(url)
        except ValueError:
            return
        match = re.search(r'patch-(\d{2})-(\d{1,2})-notes/$', url)
        if match:
            self.patches.add(f'{match[1]}.{int(match[2])}')


def discover():
    parser = PatchLinks()
    parser.feed(download(INDEX).decode('utf-8-sig'))
    patches = sorted(parser.patches, key=patch_key, reverse=True)
    if not patches:
        raise ValueError('No official patch links found; inspect the Riot index')
    return {'latest_published':patches[0], 'published_patches':patches, 'index':INDEX,
            'meaning':'Published notes, not a probe of the installed game or a guarantee of live rollout.'}


class Workflow:
    def __init__(self, root=ROOT):
        self.root = Path(root).resolve()
        self.policy_path = self.root/'data/config/patch-workflow.json'
        self.policy = read(self.policy_path)

    def directory(self, patch):
        patch_key(patch)
        return self.root/'data/patches'/patch

    def load(self, patch):
        state = read(self.directory(patch)/'workflow.json')
        if state['patch'] != patch or state['schema_version'] != 1:
            raise ValueError('Patch workflow identity mismatch')
        return state

    def save(self, state):
        atomic_json(self.directory(state['patch'])/'workflow.json', state)

    def local_file(self, path):
        path = Path(path)
        path = (self.root/path).resolve() if not path.is_absolute() else path.resolve()
        if not path.is_relative_to(self.root) or not path.is_file():
            raise ValueError('Evidence must be an existing file inside the project')
        return {'path':path.relative_to(self.root).as_posix(), 'sha256':file_digest(path)}

    def intact(self, reference):
        try:
            return self.local_file(reference['path']) == reference
        except (OSError, ValueError):
            return False

    def start(self, patch, previous):
        if patch_key(previous) >= patch_key(patch):
            raise ValueError('Previous patch must precede target patch')
        folder = self.directory(patch)
        if (folder/'workflow.json').exists():
            if self.load(patch)['previous_patch'] != previous:
                raise ValueError('This workflow already has another previous patch')
            return self.status(patch)
        pointer = read(self.root/'data/pipeline/current.json')
        manifest_path = self.root/'data/pipeline/runs'/pointer['run']/'manifest.json'
        manifest = read(manifest_path)
        before, target = patch_key(previous), patch_key(patch)
        required_notes = [f'{target[0]}.{number}' for number in range(before[1]+1, target[1]+1)] if before[0] == target[0] else [patch]
        state = {'schema_version':1, 'patch':patch, 'previous_patch':previous, 'created_at':now(),
            'baseline':self.local_file(manifest_path), 'baseline_run':manifest['run'],
            'baseline_sources':manifest['sources'], 'notes':[], 'history':[], 'candidate':None,
            'reviews':{}, 'deferred_items':[], 'required_note_patches':required_notes}
        self.save(state)
        return self.status(patch)

    def signature(self, state):
        return digest({'patch':state['patch'], 'policy':file_digest(self.policy_path),
                       'baseline':state['baseline'],
                       'deferred_items':sorted((d['topic'],d['reason']) for d in state['deferred_items']),
                       'notes':sorted((n['url'],n['section']['sha256']) for n in state['notes']),
                       'candidate':state['candidate']})

    def capture(self, patch, url, data=None):
        state = self.load(patch)
        url = official_url(url)
        match = re.search(r'patch-(\d{2})-(\d{1,2})-notes/', url)
        if not match:
            raise ValueError('Use a patch article, not the index')
        article_patch = f'{match[1]}.{int(match[2])}'
        if not patch_key(state['previous_patch']) < patch_key(article_patch) <= patch_key(patch):
            raise ValueError('Article is outside this update interval')
        data = download(url) if data is None else data
        blocks = mayhem_section(data, article_patch)
        folder = self.directory(patch)
        raw = folder/'notes'/('raw-'+digest(data)+'.html')
        section = folder/'notes'/('mayhem-'+digest(blocks)+'.json')
        raw.parent.mkdir(parents=True, exist_ok=True)
        if not raw.exists():
            raw.write_bytes(data)
        if file_digest(raw) != digest(data):
            raise ValueError('Immutable raw notes were modified')
        if not section.exists():
            atomic_json(section, {'blocks':blocks})
        if read(section) != {'blocks':blocks}:
            raise ValueError('Immutable Mayhem section was modified')
        entry = {'url':url, 'article_patch':article_patch, 'checked_at':now(),
                 'raw':self.local_file(raw), 'section':self.local_file(section),
                 'authority':'riot_official', 'interpretation':'announced_changes_not_statistical_rankings'}
        old = next((n for n in state['notes'] if n['url'] == url), None)
        change = 'baseline' if old is None else 'mayhem_text_changed' if old['section'] != entry['section'] else 'unchanged'
        state['history'].append({'event':'notes_checked', 'at':entry['checked_at'], 'change':change,
                                 'url':url, 'before':old, 'after':entry})
        state['notes'] = [n for n in state['notes'] if n['url'] != url]+[entry]
        self.save(state)
        return {'change':change, 'note':entry, 'blocks':len(blocks),
                'hotfix_confirmed':False, 'needs_review':change != 'unchanged'}

    def candidate(self, patch, manifest_path):
        state = self.load(patch)
        reference = self.local_file(manifest_path)
        manifest = read(self.root/reference['path'])
        if reference == state['baseline'] or manifest.get('run') == state['baseline_run']:
            raise ValueError('The active baseline is not a new patch candidate')
        self.verify_candidate(reference)
        state['candidate'] = reference
        state['history'].append({'event':'candidate_attached', 'at':now(), 'manifest':reference})
        self.save(state)
        return self.status(patch)

    def verify_candidate(self, reference):
        if not self.intact(reference):
            raise ValueError('Candidate manifest changed')
        manifest = read(self.root/reference['path'])
        folder = (self.root/reference['path']).parent
        required = {'mayhem.sqlite3','report.json','changes.json','review-queue.json','catalog-state.json'}
        if (manifest.get('schema_version') != 1 or not required <= manifest.get('outputs',{}).keys()
                or not manifest.get('sources') or not re.fullmatch(r'[0-9a-f]{24}', manifest.get('run',''))):
            raise ValueError('Expected a pipeline manifest')
        for name, sha in manifest['outputs'].items():
            if Path(name).name != name or file_digest(folder/name) != sha:
                raise ValueError('Candidate output changed: '+name)
        if not read(folder/'report.json').get('publishable'):
            raise ValueError('Pipeline validation did not accept the candidate')
        return manifest

    def review(self, patch, step, evidence, reason):
        state = self.load(patch)
        if step not in self.policy['steps'] or not reason.strip():
            raise ValueError('Choose a policy step and provide a review reason')
        if not state['candidate'] or not state['notes']:
            raise ValueError('Attach official notes and a candidate before completing reviews')
        reference = self.local_file(evidence)
        state['reviews'][step] = {'at':now(), 'input_signature':self.signature(state),
                                  'evidence':reference, 'reason':reason}
        state['history'].append({'event':'step_reviewed', 'step':step, **state['reviews'][step]})
        self.save(state)
        return self.status(patch)

    def defer(self, patch, topic, reason):
        state = self.load(patch)
        if not re.fullmatch(r'[a-z][a-z0-9_]{1,80}', topic) or not reason.strip():
            raise ValueError('Provide an explicit topic and reason')
        if topic in self.policy['steps']:
            raise ValueError('Deferral records scope; it cannot bypass required validation steps')
        entry = {'topic':topic, 'reason':reason, 'recorded_at':now(), 'blocking':False}
        state['deferred_items'] = [v for v in state['deferred_items'] if v['topic'] != topic]+[entry]
        self.save(state)
        return self.status(patch)

    def status(self, patch):
        state = self.load(patch)
        signature = self.signature(state)
        missing_notes = sorted(set(state['required_note_patches'])-{n['article_patch'] for n in state['notes']},key=patch_key)
        notes_ok = bool(state['notes']) and not missing_notes and all(self.intact(n['raw']) and self.intact(n['section']) for n in state['notes'])
        baseline_ok = self.intact(state['baseline'])
        steps = {}
        for step in self.policy['steps']:
            review = state['reviews'].get(step)
            steps[step] = ('done' if review and review['input_signature'] == signature and self.intact(review['evidence'])
                           else 'invalidated' if review else 'pending')
        candidate, error = None, None
        if state['candidate']:
            try:
                candidate = self.verify_candidate(state['candidate'])
            except (ValueError, OSError) as failure:
                error = str(failure)
        sources = (candidate or {}).get('sources', state['baseline_sources'])
        freshness = {}
        for source in self.policy['sources']:
            meta = sources.get(source, {})
            labels = meta.get('patches', [])
            freshness[source] = {'published_patches':labels, 'stats_patch':meta.get('stats_patch'),
                'catalog_patch':meta.get('catalog_patch'), 'stats_dates':meta.get('stats_dates', []),
                'assessment':'declared_target' if (meta.get('stats_patch') == patch if source == 'opgg' else patch in labels)
                             else 'needs_freshness_or_alias_review'}
        ready = baseline_ok and notes_ok and candidate is not None and all(v == 'done' for v in steps.values())
        return {'patch':patch, 'previous_patch':state['previous_patch'], 'baseline_run':state['baseline_run'],
                'official_notes_archived':len(state['notes']), 'notes_integrity':notes_ok,
                'missing_note_patches':missing_notes, 'baseline_integrity':baseline_ok,
                'candidate_run':candidate.get('run') if candidate else None, 'candidate_error':error,
                'steps':steps, 'source_freshness':freshness, 'deferred_items':state['deferred_items'],
                'ready_for_packaging_review':ready, 'activates_data':False,
                'scope':'Maintenance journal; manual reviews are evidence receipts, not automatic semantic validation.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('check', help='List notes published by Riot; no background schedule')
    p = sub.add_parser('start');p.add_argument('patch');p.add_argument('--previous', required=True)
    p = sub.add_parser('notes');p.add_argument('patch');p.add_argument('--url', required=True)
    p = sub.add_parser('status');p.add_argument('patch')
    p = sub.add_parser('candidate');p.add_argument('patch');p.add_argument('--manifest', required=True)
    p = sub.add_parser('review');p.add_argument('patch');p.add_argument('step');p.add_argument('--evidence', required=True);p.add_argument('--reason', required=True)
    p = sub.add_parser('defer');p.add_argument('patch');p.add_argument('topic');p.add_argument('--reason', required=True)
    args = parser.parse_args()
    try:
        workflow = Workflow()
        if args.command == 'check':result = discover()
        elif args.command == 'start':result = workflow.start(args.patch, args.previous)
        elif args.command == 'notes':result = workflow.capture(args.patch, args.url)
        elif args.command == 'status':result = workflow.status(args.patch)
        elif args.command == 'candidate':result = workflow.candidate(args.patch, args.manifest)
        elif args.command == 'review':result = workflow.review(args.patch, args.step, args.evidence, args.reason)
        else:result = workflow.defer(args.patch, args.topic, args.reason)
    except (ValueError, OSError, KeyError) as error:
        parser.exit(1, str(error)+'\n')
    print(json.dumps(result, ensure_ascii=True, indent=2))


if __name__ == '__main__':
    main()
