#!/usr/bin/env python3
"""Reconcile public native GitHub lists with the reviewed catalog via gh."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import gzip
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

API_HOST = 'api.github.com'
INVENTORY_WORKERS = 6
STAR_PAGE_WORKERS = 8
LAST_PAGE_LINK = re.compile(r'<[^>]*[?&]page=(\d+)[^>]*>;\s*rel="last"')
_HTTP_LOCAL = threading.local()
_GH_TOKEN_LOCK = threading.Lock()
_GH_CLI_TOKEN: str | None = None

# One-time adoption keeps existing list IDs and their private memberships.
LEGACY_SLUGS = {
    'category_01': 'ai-coding-agents',
    'category_02': 'agent-platforms-orchestration',
    'category_03': 'agent-skills-workflows',
    'category_04': 'agent-interfaces-mcp-computer-use',
    'category_05': 'ai-memory-rag-retrieval',
    'category_06': 'ai-models-training-inference',
    'category_08': 'ai-evaluation-observability',
    'category_10': 'creative-media-content-tools',
    'category_11': 'ui-components-design-systems',
    'category_12': 'apple-mobile-desktop',
    'category_13': 'developer-tools-cli',
    'category_14': 'testing-qa-code-quality',
    'category_15': 'cloud-devops-self-hosting',
    'category_16': 'data-platforms-databases',
    'category_17': 'automation-scraping-integrations',
    'category_18': 'security-privacy-identity',
    'category_19': 'knowledge-productivity-collaboration',
    'category_20': 'business-growth-careers',
    'category_23': 'games-3d-robotics-hardware',
    'category_25': 'web-engineering-browsers',
    'category_26': 'languages-frameworks-sdks',
}


_HTTP_CONNS_LOCK = threading.Lock()
_HTTP_CONNS: list[http.client.HTTPSConnection] = []


def _gh_auth_token():
    global _GH_CLI_TOKEN
    with _GH_TOKEN_LOCK:
        if _GH_CLI_TOKEN is None:
            result = subprocess.run(
                ['gh', 'auth', 'token'],
                text=True, capture_output=True, check=True, timeout=30,
            )
            token = result.stdout.strip()
            if not token:
                raise RuntimeError('Empty token from gh auth token')
            _GH_CLI_TOKEN = token
        return _GH_CLI_TOKEN


def _resolve_token(token=None, *, for_mutation=False):
    if token is None and for_mutation:
        token = os.environ.get('GH_LISTS_TOKEN')
    if token:
        return token
    env_token = os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN')
    if env_token:
        return env_token
    return _gh_auth_token()


def _get_https_connection(bucket):
    conns = getattr(_HTTP_LOCAL, 'conns', None)
    if conns is None:
        conns = {}
        _HTTP_LOCAL.conns = conns
    conn = conns.get(bucket)
    if conn is None:
        conn = http.client.HTTPSConnection(API_HOST, timeout=180)
        conns[bucket] = conn
        with _HTTP_CONNS_LOCK:
            _HTTP_CONNS.append(conn)
    return conn


def _reset_https_connection(bucket):
    conns = getattr(_HTTP_LOCAL, 'conns', None)
    if not conns:
        return
    conn = conns.pop(bucket, None)
    if conn is not None:
        try:
            conn.close()
        except OSError:
            pass


def _close_http_connections():
    with _HTTP_CONNS_LOCK:
        conns = list(_HTTP_CONNS)
        _HTTP_CONNS.clear()
    for conn in conns:
        try:
            conn.close()
        except OSError:
            pass
    conns_map = getattr(_HTTP_LOCAL, 'conns', None)
    if isinstance(conns_map, dict):
        conns_map.clear()


def _https_json(method, path, *, token, headers=None, body=None, retryable=True):
    request_headers = {
        'Accept': 'application/vnd.github+json',
        'Accept-Encoding': 'gzip',
        'Authorization': f'Bearer {token}',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': 'ardjo-s-native-star-lists',
    }
    if headers:
        request_headers.update(headers)
    if not retryable:
        conn = http.client.HTTPSConnection(API_HOST, timeout=180)
        try:
            conn.request(method, path, body=body, headers=request_headers)
            response = conn.getresponse()
            raw = response.read()
            resp_headers = {k.lower(): v for k, v in response.getheaders()}
            status = response.status
        except (http.client.HTTPException, OSError, TimeoutError) as error:
            raise RuntimeError(f'GitHub API transport error on {path}') from error
        finally:
            try:
                conn.close()
            except OSError:
                pass
        if status < 200 or status >= 300:
            raise RuntimeError(f'GitHub API HTTP {status} on {path}')
        if resp_headers.get('content-encoding') == 'gzip':
            raw = gzip.decompress(raw)
        if not raw.strip():
            raise RuntimeError(f'Empty GitHub API response on {path}')
        return json.loads(raw.decode('utf-8')), resp_headers

    bucket = (False, hash(token))
    attempts = 3
    for attempt in range(attempts):
        try:
            conn = _get_https_connection(bucket)
            conn.request(method, path, body=body, headers=request_headers)
            response = conn.getresponse()
            raw = response.read()
            resp_headers = {k.lower(): v for k, v in response.getheaders()}
            status = response.status
        except (http.client.HTTPException, OSError, TimeoutError) as error:
            _reset_https_connection(bucket)
            if attempt < attempts - 1:
                time.sleep(2 ** attempt if attempt else 0.1)
                continue
            raise RuntimeError(f'GitHub API transport error on {path}') from error
        if status in {502, 503, 504} and attempt < attempts - 1:
            time.sleep(2 ** attempt)
            continue
        if status < 200 or status >= 300:
            raise RuntimeError(f'GitHub API HTTP {status} on {path}')
        if resp_headers.get('content-encoding') == 'gzip':
            raw = gzip.decompress(raw)
        if not raw.strip():
            _reset_https_connection(bucket)
            if attempt < attempts - 1:
                time.sleep(2 ** attempt if attempt else 0.2)
                continue
            raise RuntimeError(f'Empty GitHub API response on {path}')
        return json.loads(raw.decode('utf-8')), resp_headers
    raise RuntimeError(f'GitHub API request failed on {path}')


def graphql(query, variables=None, *, token=None):
    is_mutation = query.lstrip().startswith('mutation')
    resolved = _resolve_token(token, for_mutation=is_mutation)
    payload, _headers = _https_json(
        'POST',
        '/graphql',
        token=resolved,
        headers={'Content-Type': 'application/json'},
        body=json.dumps({'query': query, 'variables': variables or {}}).encode('utf-8'),
        retryable=not is_mutation,
    )
    if payload.get('errors'):
        raise ValueError('; '.join(error['message'] for error in payload['errors']))
    return payload['data']


def _fetch_list_items(item):
    items, cursor = [], None
    while True:
        connection = graphql('''query($id:ID!,$cursor:String){node(id:$id){... on UserList{
          items(first:100,after:$cursor){pageInfo{hasNextPage endCursor}
            nodes{... on Repository{id isPrivate}}}
        }}}''', {'id': item['id'], 'cursor': cursor})['node']['items']
        if any(not repo.get('id') for repo in connection['nodes']):
            raise ValueError('Incomplete native list inventory; refusing to alter memberships')
        items.extend(connection['nodes'])
        if not connection['pageInfo']['hasNextPage']:
            break
        cursor = connection['pageInfo']['endCursor']
    item['items'] = items


def inventory(account, *, exclude_items_for=()):
    lists, cursor = [], None
    while True:
        data = graphql('''query($cursor:String){viewer{login lists(first:100,after:$cursor){
          pageInfo{hasNextPage endCursor} nodes{id name slug description isPrivate}
        }}}''', {'cursor': cursor})['viewer']
        if data['login'].casefold() != account.casefold():
            raise ValueError('gh must authenticate as the catalog owner')
        connection = data['lists']
        lists.extend(connection['nodes'])
        if not connection['pageInfo']['hasNextPage']:
            break
        cursor = connection['pageInfo']['endCursor']
    pending = []
    for item in lists:
        item['items'] = []
        if item['id'] not in exclude_items_for:
            pending.append(item)
    if len(pending) > 1:
        with ThreadPoolExecutor(max_workers=min(INVENTORY_WORKERS, len(pending))) as pool:
            list(pool.map(_fetch_list_items, pending))
    elif len(pending) == 1:
        _fetch_list_items(pending[0])
    return lists


def _parse_last_page(link_header):
    match = LAST_PAGE_LINK.search(link_header or '')
    return int(match.group(1)) if match else None


def _paginate_live_public_stars(token):
    headers = {'Accept': 'application/vnd.github.star+json'}
    first_page, first_headers = _https_json(
        'GET', '/user/starred?per_page=100&page=1', token=token, headers=headers, retryable=True,
    )
    if not first_page:
        return {}, False
    pages = {1: first_page}
    last_page = _parse_last_page(first_headers.get('link', ''))
    if last_page and last_page > 1:
        def fetch_page(page_num):
            rows, _hdrs = _https_json(
                'GET', f'/user/starred?per_page=100&page={page_num}',
                token=token, headers=headers, retryable=True,
            )
            return page_num, rows

        with ThreadPoolExecutor(max_workers=min(STAR_PAGE_WORKERS, last_page - 1)) as pool:
            for page_num, rows in pool.map(fetch_page, range(2, last_page + 1)):
                pages[page_num] = rows
        next_page = last_page + 1
        while len(pages.get(next_page - 1) or []) == 100:
            rows, _hdrs = _https_json(
                'GET', f'/user/starred?per_page=100&page={next_page}',
                token=token, headers=headers, retryable=True,
            )
            if not rows:
                break
            pages[next_page] = rows
            next_page += 1
    elif len(first_page) == 100:
        page_num = 2
        while True:
            rows, _hdrs = _https_json(
                'GET', f'/user/starred?per_page=100&page={page_num}',
                token=token, headers=headers, retryable=True,
            )
            if not rows:
                break
            pages[page_num] = rows
            page_num += 1
    result = {}
    saw_duplicate = False
    for page_num in sorted(pages):
        for star in pages[page_num]:
            if star['repo']['private']:
                continue
            node_id = star['repo']['node_id']
            if node_id in result:
                saw_duplicate = True
                continue
            result[node_id] = datetime.fromisoformat(star['starred_at'].replace('Z', '+00:00'))
    return result, saw_duplicate


def live_public_stars():
    token = _resolve_token()
    stars, saw_duplicate = _paginate_live_public_stars(token)
    if saw_duplicate:
        stars, _ = _paginate_live_public_stars(token)
    return stars


def assignments(catalog, live):
    known = {repo['id']: repo['category'] for repo in catalog['repositories']}
    if not live or live - known.keys():
        raise ValueError('Public stars are empty or not all classified; refresh the export and classify first')
    return {repo_id: known[repo_id] for repo_id in live}


def select_lists(categories, lists, adopt_legacy=False):
    selected, used = {}, set()
    for category in categories:
        name = f"{category['emoji']} {category['name']}"
        matches = [item for item in lists if item['slug'] == category['slug'] or item.get('name') == name]
        if not matches and adopt_legacy:
            matches = [item for item in lists if item['slug'] == LEGACY_SLUGS.get(category['id'])]
        if len(matches) > 1:
            raise ValueError('Ambiguous native list match')
        if matches:
            item = matches[0]
            if item['isPrivate'] or item['id'] in used:
                raise ValueError('Refusing to adopt a private list or reuse a list for two categories')
            selected[category['id']] = item
            used.add(item['id'])
    return selected


def membership_changes(desired, selected, lists):
    managed = {item['id'] for item in selected.values()}
    memberships, private = {}, set()
    for item in lists:
        for repo in item['items']:
            memberships.setdefault(repo['id'], set()).add(item['id'])
            if repo['isPrivate']:
                private.add(repo['id'])
    if private & desired.keys():
        raise ValueError('Repository visibility changed during inventory; retry before applying')
    changes = []
    for repo_id in sorted(memberships.keys() | desired.keys()):
        if repo_id in private:
            continue
        before = memberships.get(repo_id, set())
        after = before - managed
        if repo_id in desired:
            target = selected.get(desired[repo_id])
            after = after | {target['id'] if target else 'new:' + desired[repo_id]}
        if before != after:
            changes.append({'itemId': repo_id, 'listIds': sorted(after)})
    return changes


def reconcile(catalog, live, lists, apply=False, adopt_legacy=False):
    desired = assignments(catalog, live)
    selected = select_lists(catalog['categories'], lists, adopt_legacy)
    membership_changes(desired, selected, lists)
    edits = []
    for category in catalog['categories']:
        item = selected.get(category['id'])
        fields = {'name': f"{category['emoji']} {category['name']}", 'description': category['description']}
        if item and all(item.get(key) == value for key, value in fields.items()):
            continue
        edits.append(category['id'])
        if not apply:
            continue
        if item:
            graphql('''mutation($input:UpdateUserListInput!){updateUserList(input:$input){list{id}}}''',
                    {'input': {'listId': item['id'], **fields}})
        else:
            created = graphql('''mutation($input:CreateUserListInput!){createUserList(input:$input){list{id slug}}}''',
                              {'input': {**fields, 'isPrivate': False}})['createUserList']['list']
            selected[category['id']] = {**created, **fields, 'isPrivate': False, 'items': []}
    changes = membership_changes(desired, selected, lists)
    if apply:
        for start in range(0, len(changes), 20):
            batch = changes[start:start + 20]
            managed = {item['id'] for item in selected.values()}
            current = inventory(catalog['account'], exclude_items_for=managed)
            if not managed <= {item['id'] for item in current}:
                raise ValueError('A managed list disappeared during synchronization; retry from a fresh inventory')
            for change in batch:
                memberships = {item['id'] for item in current if item['id'] not in managed
                               and any(repo['id'] == change['itemId'] for repo in item['items'])}
                change['listIds'] = sorted((set(change['listIds']) & managed) | memberships)
            declarations = ','.join(f'$i{n}:UpdateUserListsForItemInput!' for n in range(len(batch)))
            operations = ' '.join(f'm{n}:updateUserListsForItem(input:$i{n}){{clientMutationId}}' for n in range(len(batch)))
            graphql(f'mutation({declarations}){{{operations}}}', {f'i{n}': item for n, item in enumerate(batch)})
            print(f'Applied {min(start + 20, len(changes))}/{len(changes)} public membership updates', flush=True)
    return {'list_edits': len(edits), 'membership_updates': len(changes), 'public_stars': len(live),
            'categories': len(catalog['categories'])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', type=Path, default=Path('docs/stars/catalog.json'))
    parser.add_argument('--apply', action='store_true', help='Apply differences; default only checks')
    parser.add_argument('--adopt-legacy', action='store_true', help='Rename the pre-migration lists, preserving their IDs')
    parser.add_argument('--defer-recent', action='store_true',
                        help='Allow the next export cycle to classify stars younger than 45 minutes')
    args = parser.parse_args()
    catalog = json.loads(args.catalog.read_text())
    spec = importlib.util.spec_from_file_location('stars', Path(__file__).with_name('sync-github-stars.py'))
    exporter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(exporter)
    exporter.validate_catalog(catalog)
    if args.apply and os.environ.get('GH_LISTS_TOKEN'):
        writer = graphql('query{viewer{login}}', token=os.environ['GH_LISTS_TOKEN'])['viewer']['login']
        if writer.casefold() != catalog['account'].casefold():
            raise ValueError('GH_LISTS_TOKEN must belong to the catalog owner')
    if args.defer_recent and not args.apply:
        parser.error('--defer-recent requires --apply')
    return synchronize(catalog, args.apply, args.adopt_legacy, args.defer_recent)


def _fetch_state(account):
    with ThreadPoolExecutor(max_workers=2) as pool:
        lists_future = pool.submit(inventory, account)
        stars_future = pool.submit(live_public_stars)
        return lists_future.result(), stars_future.result()


def synchronize(catalog, apply, adopt_legacy=False, defer_recent=False):
    known = {repo['id'] for repo in catalog['repositories']}
    try:
        for attempt in range(2):
            lists, stars = _fetch_state(catalog['account'])
            live = set(stars)
            missing = live - known
            now = datetime.now(timezone.utc)
            if apply and defer_recent and missing and all(
                    now - timedelta(minutes=45) < stars[key] <= now for key in missing):
                print(f'::warning::{len(missing)} recent public stars await classification. '
                      'Native list sync deferred to the next export cycle.', flush=True)
                return 0
            result = reconcile(catalog, live, lists, apply, adopt_legacy)
            print(json.dumps(result, sort_keys=True), flush=True)
            if apply:
                after, verified_stars = _fetch_state(catalog['account'])
                verified = set(verified_stars)
                if not verified:
                    raise ValueError('Empty public star inventory during verification')
                if verified != live:
                    if attempt:
                        raise ValueError('Stars changed during both synchronization attempts')
                    print('Stars changed during synchronization. Recalculating from fresh inventories.', flush=True)
                    continue
                result = reconcile(catalog, live, after)
                print(json.dumps(result, sort_keys=True), flush=True)
            return int(bool(result['list_edits'] or result['membership_updates']))
    finally:
        _close_http_connections()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, RuntimeError, subprocess.CalledProcessError, subprocess.TimeoutExpired,
            http.client.HTTPException, OSError, TimeoutError) as error:
        print(str(error) if isinstance(error, ValueError) else 'GitHub API request failed; rerun the check before retrying', file=sys.stderr)
        sys.exit(1)
