#!/usr/bin/env python3
"""Render public GitHub stars using the reviewed Sol taxonomy, never legacy lists."""
from __future__ import annotations

import argparse
import gzip
import html
import http.client
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

API = 'https://api.github.com'
STAR_PAGE_WORKERS = 8
LAST_PAGE_LINK = re.compile(r'<[^>]*[?&]page=(\d+)[^>]*>;\s*rel="last"')
_HTTP_LOCAL = threading.local()
_HTTP_CONNS_LOCK = threading.Lock()
_HTTP_CONNS: list[http.client.HTTPSConnection] = []
START = '<!-- starred-repos-start -->'
END = '<!-- starred-repos-end -->'
GENERATED = '<!-- generated: sol-star-catalog -->'
UNSORTED_ID = 'unsorted'
UNSORTED_CATEGORY = {
    'id': UNSORTED_ID,
    'name': 'Unsorted / to classify',
    'slug': 'unsorted',
    'emoji': '❔',
    'family': 'Unsorted',
    'description': 'Public stars not yet classified in catalog.json.',
}
FAMILY_ORDER = (
    'AI & Agents',
    'Creative Tools & Interfaces',
    'Development, Infrastructure & Data',
    'Knowledge, Research & Business',
    'Hardware & Devices',
    'Unsorted',
)
STALE_MARKERS = (
    'additions-2026-11-05',
    'anthropics/anthropic-cookbook',
    'Agent note: generated from the authenticated GitHub stars list',
)
REPO_ROW = re.compile(r'^- \[([^\]]+)\]\((https://github\.com/[^)]+)\)(.*)$', re.M)


def _get_https_connection(netloc: str) -> http.client.HTTPSConnection:
    conns: dict[str, http.client.HTTPSConnection] = getattr(_HTTP_LOCAL, 'conns', None)
    if conns is None:
        conns = {}
        _HTTP_LOCAL.conns = conns
    conn = conns.get(netloc)
    if conn is None:
        conn = http.client.HTTPSConnection(netloc, timeout=60)
        conns[netloc] = conn
        with _HTTP_CONNS_LOCK:
            _HTTP_CONNS.append(conn)
    return conn


def _reset_https_connection(netloc: str) -> None:
    conns: dict[str, http.client.HTTPSConnection] | None = getattr(_HTTP_LOCAL, 'conns', None)
    if not conns:
        return
    conn = conns.pop(netloc, None)
    if conn is not None:
        try:
            conn.close()
        except OSError:
            pass


def _close_http_connections() -> None:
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


def _request_json_with_headers(url: str, token: str, *, _redirects: int = 5) -> tuple[dict | list, dict[str, str]]:
    parsed = urllib.parse.urlsplit(url)
    headers = {
        'Accept': 'application/vnd.github+json',
        'Accept-Encoding': 'gzip',
        'Authorization': f'Bearer {token}',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': 'ardjo-s-star-sync',
    }
    if parsed.scheme != 'https':
        request = urllib.request.Request(url, headers=headers)
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    raw = response.read()
                    if response.headers.get('Content-Encoding') == 'gzip':
                        raw = gzip.decompress(raw)
                    resp_headers = {k.lower(): v for k, v in response.headers.items()}
                    return json.loads(raw.decode('utf-8')), resp_headers
            except urllib.error.HTTPError as error:
                if error.code in {502, 503, 504} and attempt < 2:
                    time.sleep(2 ** attempt)
                    continue
                raise RuntimeError(f'GitHub API {error.code} for {url}') from error

    path = parsed.path or '/'
    if parsed.query:
        path = f'{path}?{parsed.query}'
    for attempt in range(3):
        try:
            conn = _get_https_connection(parsed.netloc)
            conn.request('GET', path, headers=headers)
            response = conn.getresponse()
            raw = response.read()
            resp_headers = {k.lower(): v for k, v in response.getheaders()}
            status = response.status
        except (http.client.HTTPException, OSError, TimeoutError) as error:
            _reset_https_connection(parsed.netloc)
            if attempt < 2:
                time.sleep(2 ** attempt if attempt else 0.1)
                continue
            raise RuntimeError(f'GitHub API transport error for {url}') from error
        if status in {301, 302, 303, 307, 308} and resp_headers.get('location') and _redirects > 0:
            next_url = urllib.parse.urljoin(url, resp_headers['location'])
            next_parsed = urllib.parse.urlsplit(next_url)
            if next_parsed.scheme != 'https' or next_parsed.netloc != parsed.netloc:
                raise RuntimeError(f'GitHub API {status} cross-host redirect for {url}')
            return _request_json_with_headers(next_url, token, _redirects=_redirects - 1)
        if status in {502, 503, 504} and attempt < 2:
            time.sleep(2 ** attempt)
            continue
        if status >= 400 or status < 200 or status >= 300:
            raise RuntimeError(f'GitHub API {status} for {url}')
        if resp_headers.get('content-encoding') == 'gzip':
            raw = gzip.decompress(raw)
        return json.loads(raw.decode('utf-8')), resp_headers
    raise RuntimeError(f'GitHub API request failed for {url}')


def request_json(url: str, token: str) -> dict | list:
    return _request_json_with_headers(url, token)[0]


_DEFAULT_REQUEST_JSON = request_json


def _star_record(repo: dict) -> dict:
    return {
        'id': repo['node_id'],
        'name': repo['full_name'],
        'url': repo['html_url'],
        'description': repo.get('description') or '',
        'archived': bool(repo.get('archived')),
        'fork': bool(repo.get('fork')),
    }


def _parse_last_page(link_header: str) -> int | None:
    match = LAST_PAGE_LINK.search(link_header or '')
    return int(match.group(1)) if match else None


def _consume_starred_page(rows: object, stars: list[dict], seen: dict[str, bool], duplicates: list[str]) -> None:
    if not isinstance(rows, list):
        raise ValueError('Invalid public star inventory from GitHub')
    for row in rows:
        repo = row.get('repo', row)
        if repo.get('private'):
            continue
        record = _star_record(repo)
        repo_id = record['id']
        if repo_id in seen:
            duplicates.append(record['name'])
            continue
        seen[repo_id] = True
        stars.append(record)


def paginate_starred(token: str) -> tuple[list[dict], list[str]]:
    """Walk /user/starred pages and keep the first record per repository node id.

    GitHub returns stars newest-first. A star added while page N is in flight can
    shift later pages so the same repo appears twice (and another is skipped).
    """
    stars, seen, duplicates = [], {}, []
    if request_json is not _DEFAULT_REQUEST_JSON:
        page = 1
        while True:
            rows = request_json(f'{API}/user/starred?per_page=100&page={page}', token)
            if not rows:
                return stars, duplicates
            _consume_starred_page(rows, stars, seen, duplicates)
            page += 1

    first_rows, first_headers = _request_json_with_headers(f'{API}/user/starred?per_page=100&page=1', token)
    if not first_rows:
        return stars, duplicates
    if not isinstance(first_rows, list):
        raise ValueError('Invalid public star inventory from GitHub')
    pages: dict[int, list] = {1: first_rows}
    last_page = _parse_last_page(first_headers.get('link', ''))
    if last_page and last_page > 1:
        def fetch_page(page_num: int) -> tuple[int, dict | list]:
            rows, _headers = _request_json_with_headers(
                f'{API}/user/starred?per_page=100&page={page_num}', token,
            )
            return page_num, rows

        workers = min(STAR_PAGE_WORKERS, last_page - 1)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for page_num, rows in pool.map(fetch_page, range(2, last_page + 1)):
                if not isinstance(rows, list):
                    raise ValueError('Invalid public star inventory from GitHub')
                pages[page_num] = rows
        next_page = last_page + 1
        while len(pages.get(next_page - 1) or []) == 100:
            rows, _headers = _request_json_with_headers(
                f'{API}/user/starred?per_page=100&page={next_page}', token,
            )
            if not rows:
                break
            if not isinstance(rows, list):
                raise ValueError('Invalid public star inventory from GitHub')
            pages[next_page] = rows
            next_page += 1
    elif len(first_rows) == 100:
        page = 2
        while True:
            rows, _headers = _request_json_with_headers(
                f'{API}/user/starred?per_page=100&page={page}', token,
            )
            if not rows:
                break
            if not isinstance(rows, list):
                raise ValueError('Invalid public star inventory from GitHub')
            pages[page] = rows
            page += 1

    for page_num in sorted(pages):
        _consume_starred_page(pages[page_num], stars, seen, duplicates)
    return stars, duplicates


def fetch_stars(token: str, account: str) -> list[dict]:
    try:
        if request_json(f'{API}/user', token)['login'].casefold() != account.casefold():
            raise ValueError('The token must belong to the catalog owner')
        stars, duplicates = paginate_starred(token)
        if duplicates:
            names = ', '.join(dict.fromkeys(duplicates))
            print(
                f'Duplicate starred-list items skipped (pagination shifted): {names}',
                file=sys.stderr,
            )
            print('Re-fetching starred list once after pagination duplicates.', file=sys.stderr)
            stars, duplicates = paginate_starred(token)
            if duplicates:
                names = ', '.join(dict.fromkeys(duplicates))
                print(
                    f'Still saw duplicate starred-list items after re-fetch; using unique set: {names}',
                    file=sys.stderr,
                )
        return stars
    finally:
        _close_http_connections()


def category_sort_key(category: dict) -> tuple[int, int]:
    try:
        family_index = FAMILY_ORDER.index(category['family'])
    except ValueError as error:
        raise ValueError(f"Unknown category family: {category['family']}") from error
    if category['id'] == UNSORTED_ID:
        return (family_index, 10**9)
    suffix = category['id'].removeprefix('category_')
    if not suffix.isdigit():
        raise ValueError(f"Unexpected category id: {category['id']}")
    return (family_index, int(suffix))


def ordered_categories(catalog: dict, groups: dict[str, list[dict]] | None = None) -> list[dict]:
    categories = list(catalog['categories'])
    if groups is not None and groups.get(UNSORTED_ID):
        categories.append(UNSORTED_CATEGORY)
    return sorted(categories, key=category_sort_key)


def validate_catalog(catalog: dict) -> None:
    if catalog.get('schema_version') != 1:
        raise ValueError('Unsupported catalog version')
    categories = catalog['categories']
    ids = {c['id'] for c in categories}
    slugs = {c['slug'] for c in categories}
    if len(ids) != len(categories) or len(slugs) != len(categories):
        raise ValueError('Duplicate category ID or slug')
    if UNSORTED_ID in ids or UNSORTED_CATEGORY['slug'] in slugs:
        raise ValueError('unsorted is reserved for unclassified live stars')
    if any(not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', slug) or slug == 'readme' for slug in slugs):
        raise ValueError('Unsafe category slug')
    for category in categories:
        if category['family'] not in FAMILY_ORDER or category['family'] == 'Unsorted':
            raise ValueError(f"Unknown category family: {category['family']}")
        category_sort_key(category)
    expected_ids = [c['id'] for c in ordered_categories(catalog)]
    actual_ids = [c['id'] for c in categories]
    if actual_ids != expected_ids:
        raise ValueError('catalog categories must be in family order')
    seen_ids, seen_names = set(), set()
    for repo in catalog['repositories']:
        if repo['category'] not in ids:
            raise ValueError(f"Unknown category for {repo['name']}")
        name = repo['name'].casefold()
        if repo['id'] in seen_ids or name in seen_names:
            raise ValueError(f"Duplicate repository: {repo['name']}")
        if not re.fullmatch(r'[\w.-]+/[\w.-]+', repo['name']) or repo['url'] != f"https://github.com/{repo['name']}":
            raise ValueError(f"Invalid repository URL: {repo['name']}")
        seen_ids.add(repo['id'])
        seen_names.add(name)


def refresh_catalog_metadata(catalog: dict, stars: list[dict]) -> None:
    live = {repo['id']: repo for repo in stars}
    names = [live.get(row['id'], row)['name'].casefold() for row in catalog['repositories']]
    can_rename = len(names) == len(set(names))
    fields = ('name', 'url', 'description', 'archived', 'fork') if can_rename else ('description', 'archived', 'fork')
    for row in catalog['repositories']:
        current = live.get(row['id'])
        if current is None:
            continue
        changes = {key: current[key] for key in fields
                   if row.get(key) != current[key]}
        if not changes:
            continue
        audit = row.setdefault('metadata_refresh', {'previous': {}})
        for key in changes:
            audit['previous'].setdefault(key, row[key])
        audit['date'] = date.today().isoformat()
        row.update(changes)
    catalog['repositories'].sort(key=lambda row: row['name'].casefold())
    validate_catalog(catalog)


def group_stars(stars: list[dict], catalog: dict) -> dict[str, list[dict]]:
    validate_catalog(catalog)
    by_id = {r['id']: r for r in catalog['repositories']}
    groups = defaultdict(list)
    unknown, seen = [], set()
    for repo in stars:
        if repo.get('private'):
            continue
        if repo['id'] in seen:
            print(
                f"Duplicate live repository skipped: {repo['name']}",
                file=sys.stderr,
            )
            continue
        seen.add(repo['id'])
        classified = by_id.get(repo['id'])
        if classified is None:
            item = {
                'id': repo['id'],
                'name': repo['name'],
                'url': repo['url'],
                'description': repo.get('description') or '',
                'archived': bool(repo.get('archived')),
                'fork': bool(repo.get('fork')),
                'category': UNSORTED_ID,
                'review_required': True,
            }
            if repo.get('review_candidate_names'):
                item['review_candidate_names'] = list(repo['review_candidate_names'])
            unknown.append(item)
        else:
            item = {**classified, **repo}
            for key in (
                'classification_confidence',
                'classification_rounds',
                'review_required',
                'review_candidates',
                'classification_source',
            ):
                if key in classified:
                    item[key] = classified[key]
                else:
                    item.pop(key, None)
            if item.get('review_candidates') and item.get('review_required'):
                id_to_name = {category['id']: category['name'] for category in catalog['categories']}
                item['review_candidate_names'] = [
                    id_to_name[cid] for cid in item['review_candidates'] if cid in id_to_name
                ]
            elif not item.get('review_required'):
                item.pop('review_candidate_names', None)
            groups[classified['category']].append(item)
    if not seen:
        raise ValueError('Empty public star inventory; retaining the last good export')
    if unknown:
        unknown.sort(key=lambda r: r['name'].casefold())
        groups[UNSORTED_ID] = unknown
        names = ', '.join(r['name'] for r in unknown)
        print(
            f'Unclassified public stars exported to Unsorted / to classify: {names}',
            file=sys.stderr,
        )
    return groups


def visible_categories(catalog: dict, groups: dict[str, list[dict]]) -> list[dict]:
    return ordered_categories(catalog, groups)


def mini_description(value: str) -> str:
    value = html.escape(value.replace('\n', ' ').strip(), quote=False)
    if not value:
        return 'Starred repository.'
    sentence = value.split('. ', 1)[0].rstrip('.')
    return f'{sentence}.'


def repo_list_flags(repo: dict) -> str:
    flags = ''.join([
        ' · archived' if repo.get('archived') else '',
        ' · fork' if repo.get('fork') else '',
        ' · review needed' if repo.get('review_required') else '',
        ' · low confidence' if repo.get('classification_confidence') == 'low' else '',
    ])
    return flags


def render_list(category: dict, repos: list[dict]) -> str:
    lines = [
        f"# {category['emoji']} {category['name']}", '', f"> {category['description']}", '',
        f'**{len(repos)} repositories.** [All categories](README.md) · [stars.json](stars.json)', '',
        GENERATED, '', '## Stars', '',
    ]
    for repo in sorted(repos, key=lambda r: r['name'].casefold()):
        lines.append(
            f"- [{repo['name']}]({repo['url']}){repo_list_flags(repo)}: {mini_description(repo['description'])}"
        )
    return '\n'.join(lines).rstrip() + '\n'


def render_readme(catalog: dict, groups: dict[str, list[dict]]) -> str:
    total = sum(len(v) for v in groups.values())
    unsorted_n = len(groups.get(UNSORTED_ID, []))
    summary = f"{total:,} public repositories · {len(catalog['categories'])} categories"
    if unsorted_n:
        summary += f' · {unsorted_n} unsorted'
    summary += (
        f" · [All stars](https://github.com/{catalog['account']}?tab=stars)"
        ' · [Catalog](docs/stars/README.md) · [llms.txt](llms.txt)'
    )
    lines = [
        '## ⭐ Starred Repos', '', summary, '',
        'For agents: read [docs/stars/stars.json](docs/stars/stars.json) or run `python3 scripts/search-stars.py "<query>"`.', '',
        '| Category | Repos | Focus |', '| --- | ---: | --- |',
    ]
    for c in visible_categories(catalog, groups):
        name = c['name'].replace('|', r'\|')
        desc = c['description'].replace('|', r'\|')
        lines.append(
            f"| [{c['emoji']} {name}](docs/stars/{c['slug']}.md) | {len(groups.get(c['id'], []))} | {desc} |"
        )
    return '\n'.join(lines) + '\n'


def replace_readme_section(readme: str, section: str) -> str:
    if START in readme or END in readme:
        if readme.count(START) != 1 or readme.count(END) != 1 or readme.index(START) > readme.index(END):
            raise ValueError('Invalid starred-repos markers')
        before, rest = readme.split(START, 1)
        _, after = rest.split(END, 1)
        return before + START + '\n' + section + END + after
    before, rest = readme.split('## ⭐ Starred Repos\n', 1)
    next_heading = re.search(r'^## ', rest, flags=re.M)
    after = rest[next_heading.start():] if next_heading else ''
    return before + START + '\n' + section + END + '\n' + ('\n' + after if after else '')


def render_index(catalog: dict, groups: dict[str, list[dict]]) -> str:
    categories = visible_categories(catalog, groups)
    total = sum(len(v) for v in groups.values())
    unsorted_n = len(groups.get(UNSORTED_ID, []))
    heading = f"**{total:,} public repositories across {len(catalog['categories'])} categories"
    heading += f' plus {unsorted_n} unsorted.**' if unsorted_n else '.**'
    lines = ['# Starred repositories by primary use', '', GENERATED, '',
        heading, '',
        'For agents: search [stars.json](stars.json) (purpose, keywords, category per repo) or run '
        '`python3 scripts/search-stars.py "<query>"`. Evidence lives in [catalog.json](catalog.json); '
        'fields in [schema.md](schema.md).', '']
    families = dict.fromkeys(c['family'] for c in categories)
    for family in families:
        lines.extend([f'## {family}', ''])
        for c in categories:
            if c['family'] == family:
                lines.append(
                    f"- [{c['emoji']} {c['name']}]({c['slug']}.md) · {len(groups.get(c['id'], []))} · {c['description']}"
                )
        lines.append('')
    return '\n'.join(lines).rstrip() + '\n'


def render_stars_json(catalog: dict, groups: dict[str, list[dict]]) -> str:
    categories = visible_categories(catalog, groups)
    repositories = []
    for category in categories:
        for repo in groups.get(category['id'], []):
            row = {
                'id': repo['id'],
                'name': repo['name'],
                'url': repo['url'],
                'description': repo.get('description') or '',
                'category': category['name'],
                'category_id': category['id'],
                'archived': bool(repo.get('archived')),
                'fork': bool(repo.get('fork')),
            }
            purpose = (repo.get('purpose') or '').strip()
            if purpose:
                row['purpose'] = purpose
            keywords = [k.strip() for k in repo.get('keywords') or [] if isinstance(k, str) and k.strip()]
            if keywords:
                row['keywords'] = keywords
            if repo.get('review_candidate_names'):
                row['review_candidate_names'] = list(repo['review_candidate_names'])
            if repo.get('classification_confidence'):
                row['classification_confidence'] = repo['classification_confidence']
            if repo.get('classification_rounds'):
                row['classification_rounds'] = repo['classification_rounds']
            repositories.append(row)
    repositories.sort(key=lambda row: row['name'].casefold())
    payload = {
        'schema_version': 1,
        'account': catalog['account'],
        'repository_count': len(repositories),
        'categories': [
            {
                'id': category['id'],
                'name': category['name'],
                'slug': category['slug'],
                'count': len(groups.get(category['id'], [])),
            }
            for category in categories
        ],
        'repositories': repositories,
    }
    return dump_rows_json(payload)


def dump_rows_json(payload: dict) -> str:
    """Valid JSON with one compact line per list item, so each repo is one grep hit and one diff line."""
    def compact(value) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'))

    parts = []
    for key, value in payload.items():
        if isinstance(value, list) and value:
            rows = ',\n'.join(f'    {compact(item)}' for item in value)
            parts.append(f'  {compact(key)}: [\n{rows}\n  ]')
        else:
            parts.append(f'  {compact(key)}: {compact(value)}')
    return '{\n' + ',\n'.join(parts) + '\n}\n'


def _page_repo_names(text: str) -> list[str]:
    return [match.group(1) for match in REPO_ROW.finditer(text)]


def _collect_errors(errors: list[str], condition: bool, message: str) -> None:
    if condition:
        errors.append(message)


def validate_export(catalog: dict, groups: dict[str, list[dict]], output_dir: Path, readme: Path) -> None:
    validate_catalog(catalog)
    categories = ordered_categories(catalog, groups)
    errors: list[str] = []
    inventory_by_name: dict[str, dict] = {}
    for category in categories:
        for repo in groups.get(category['id'], []):
            name = repo['name']
            if name in inventory_by_name:
                errors.append(f'duplicate inventory name {name}')
            inventory_by_name[name] = category
    inventory_set = set(inventory_by_name)
    page_names: list[str] = []
    seen_page_names: set[str] = set()

    for category in categories:
        path = output_dir / f"{category['slug']}.md"
        if not path.is_file():
            errors.append(f"missing category page {path.name}")
            continue
        text = path.read_text(encoding='utf-8')
        expected = render_list(category, groups.get(category['id'], []))
        heading_count = re.search(r'\*\*(\d+) repositories\.\*\*', text)
        count = int(heading_count.group(1)) if heading_count else -1
        names = _page_repo_names(text)
        expected_names = sorted((repo['name'] for repo in groups.get(category['id'], [])), key=str.casefold)
        _collect_errors(errors, count != len(expected_names), f"{path.name}: count {count} != {len(expected_names)}")
        missing = [name for name in expected_names if name not in names]
        extra = [name for name in names if name not in expected_names]
        dupes = sorted({name for name in names if names.count(name) > 1})
        _collect_errors(errors, bool(missing), f"{path.name}: missing {missing[:8]}")
        _collect_errors(errors, bool(extra), f"{path.name}: extra {extra[:8]}")
        _collect_errors(errors, bool(dupes), f"{path.name}: duplicate rows {dupes[:8]}")
        _collect_errors(errors, text != expected, f"{path.name} does not match render_list")
        for name in names:
            if name in seen_page_names:
                errors.append(f'duplicate across categories: {name}')
            seen_page_names.add(name)
            page_names.append(name)

    expected_generated = {f"{category['slug']}.md" for category in categories} | {'README.md', f"{UNSORTED_CATEGORY['slug']}.md"}
    for path in sorted(output_dir.glob('*.md')):
        text = path.read_text(encoding='utf-8')
        generated = GENERATED in text or 'Agent note: generated from the authenticated GitHub stars list' in text
        if generated and path.name not in expected_generated:
            errors.append(f'stale generated file {path.name}')
        for marker in STALE_MARKERS:
            if marker in text:
                errors.append(f'{path.name} contains stale marker {marker}')

    unsorted_page = output_dir / f"{UNSORTED_CATEGORY['slug']}.md"
    if not groups.get(UNSORTED_ID):
        expected_unsorted = render_list(UNSORTED_CATEGORY, [])
        if not unsorted_page.is_file():
            errors.append('missing empty unsorted.md')
        elif unsorted_page.read_text(encoding='utf-8') != expected_unsorted:
            errors.append('unsorted.md does not match empty render_list')

    missing_pages = sorted(inventory_set - seen_page_names)
    extra_pages = sorted(seen_page_names - inventory_set)
    _collect_errors(errors, bool(missing_pages), f'missing from category pages: {missing_pages[:12]}')
    _collect_errors(errors, bool(extra_pages), f'orphans on category pages: {extra_pages[:12]}')
    _collect_errors(errors, len(page_names) != len(inventory_set), f'page row count {len(page_names)} != inventory {len(inventory_set)}')

    snapshot_path = output_dir / 'stars.json'
    if not snapshot_path.is_file():
        errors.append('missing stars.json')
    else:
        snapshot_text = snapshot_path.read_text(encoding='utf-8')
        snapshot = json.loads(snapshot_text)
        _collect_errors(errors, snapshot_text != render_stars_json(catalog, groups), 'stars.json does not match render_stars_json')
        _collect_errors(
            errors,
            snapshot.get('repository_count') != len(inventory_set),
            f"stars.json count {snapshot.get('repository_count')} != inventory {len(inventory_set)}",
        )
        star_ids = [row['id'] for row in snapshot.get('categories', [])]
        expected_ids = [category['id'] for category in categories]
        _collect_errors(errors, star_ids != expected_ids, 'stars.json category order mismatch')
        for row, category in zip(snapshot.get('categories', []), categories):
            expected_count = len(groups.get(category['id'], []))
            if row.get('name') != category['name'] or row.get('slug') != category['slug'] or row.get('count') != expected_count:
                errors.append(f"stars.json category mismatch {row.get('id')}")
        star_names = [row['name'] for row in snapshot.get('repositories', [])]
        _collect_errors(errors, star_names != sorted(star_names, key=str.casefold), 'stars.json repositories are not sorted')
        _collect_errors(errors, set(star_names) != inventory_set or len(star_names) != len(inventory_set), 'stars.json name set mismatch')
        for row in snapshot.get('repositories', []):
            category = inventory_by_name.get(row['name'])
            if category is None:
                continue
            if row.get('category_id') != category['id'] or row.get('category') != category['name'] or row.get('url') != f"https://github.com/{row['name']}":
                errors.append(f"stars.json row mismatch {row['name']}")

    index_path = output_dir / 'README.md'
    if not index_path.is_file():
        errors.append('missing docs/stars/README.md')
    else:
        _collect_errors(
            errors,
            index_path.read_text(encoding='utf-8') != render_index(catalog, groups),
            'docs/stars/README.md does not match render_index',
        )

    readme_text = readme.read_text(encoding='utf-8')
    if START not in readme_text or END not in readme_text:
        errors.append('missing starred-repos markers in README.md')
    else:
        section = readme_text.split(START, 1)[1].split(END, 1)[0]
        _collect_errors(
            errors,
            section != '\n' + render_readme(catalog, groups),
            'README starred block does not match render_readme',
        )
        block = section
        for href in re.findall(r'(?:href="|\]\()(docs/stars/[^"#)]+)', block):
            if not (readme.parent / href).is_file():
                errors.append(f'dead README link {href}')
        for marker in STALE_MARKERS:
            if marker in block:
                errors.append(f'README starred block contains stale marker {marker}')

    total = sum(len(repos) for repos in groups.values())
    _collect_errors(errors, total != len(inventory_set), f'group total {total} != inventory {len(inventory_set)}')

    if errors:
        raise ValueError('Export is inconsistent:\n- ' + '\n- '.join(errors))


def load_unsorted_notes(snapshot_path: Path) -> dict[str, list[str]]:
    """Keep candidate labels on still-unclassified live stars across a sync."""
    if not snapshot_path.is_file():
        return {}
    snapshot = json.loads(snapshot_path.read_text(encoding='utf-8'))
    notes: dict[str, list[str]] = {}
    for row in snapshot.get('repositories', []):
        if row.get('category_id') != UNSORTED_ID:
            continue
        names = [str(item) for item in (row.get('review_candidate_names') or []) if item]
        if names and row.get('name'):
            notes[row['name']] = names
    return notes


def snapshot_stars(catalog: dict, snapshot: dict) -> list[dict]:
    """Rebuild the live inventory from stars.json so --check follows membership, not the full catalog."""
    by_id = {repo['id']: repo for repo in catalog['repositories']}
    by_name = {repo['name']: repo for repo in catalog['repositories']}
    stars = []
    for row in snapshot.get('repositories', []):
        classified = by_id.get(row['id']) if row.get('id') else by_name.get(row.get('name'))
        if classified is None and row.get('category_id') != UNSORTED_ID:
            raise ValueError(f"generated snapshot has repo not in catalog: {row.get('name')}")
        item = {
            'id': classified['id'] if classified else row.get('id') or f"{UNSORTED_ID}:{row['name']}",
            'name': row['name'],
            'url': row['url'],
            'description': row.get('description') or '',
            'archived': bool(row.get('archived')),
            'fork': bool(row.get('fork')),
        }
        if classified is None and row.get('review_candidate_names'):
            item['review_candidate_names'] = list(row['review_candidate_names'])
        stars.append(item)
    return stars


def check_committed_export(output_dir: Path, readme: Path, catalog_path: Path) -> None:
    catalog = json.loads(catalog_path.read_text(encoding='utf-8'))
    snapshot = json.loads((output_dir / 'stars.json').read_text(encoding='utf-8'))
    groups = group_stars(snapshot_stars(catalog, snapshot), catalog)
    validate_export(catalog, groups, output_dir, readme)
    root = readme.resolve().parent
    for relative in ('AGENTS.md', 'llms.txt', 'scripts/README-stars.md', 'docs/stars/schema.md'):
        path = root / relative
        if not path.is_file():
            continue
        text = path.read_text(encoding='utf-8')
        for marker in ('additions-2026-11-05', 'anthropics/anthropic-cookbook'):
            if marker in text:
                raise ValueError(f'{relative} contains stale marker {marker}')
        for match in re.finditer(r'(?:\]\(|href=")([^)"]+\.md)', text):
            target = match.group(1)
            if target.startswith(('http://', 'https://', '#')):
                continue
            resolved = (path.parent / target).resolve()
            if target.startswith('docs/stars/') or 'stars/' in target or resolved.parent == (root / 'docs/stars').resolve():
                if not resolved.is_file():
                    raise ValueError(f'dead link in {relative}: {target}')


def export(
    stars: list[dict],
    catalog: dict,
    output_dir: Path,
    readme: Path,
    unsorted_notes: dict[str, list[str]] | None = None,
) -> None:
    groups = group_stars(stars, catalog)
    if unsorted_notes:
        for repo in groups.get(UNSORTED_ID, []):
            names = unsorted_notes.get(repo['name'])
            if names:
                repo['review_candidate_names'] = list(names)
    categories = visible_categories(catalog, groups)
    outputs = {output_dir / f"{c['slug']}.md": render_list(c, groups.get(c['id'], [])) for c in categories}
    if UNSORTED_ID not in groups:
        outputs[output_dir / f"{UNSORTED_CATEGORY['slug']}.md"] = render_list(UNSORTED_CATEGORY, [])
    outputs[output_dir / 'README.md'] = render_index(catalog, groups)
    outputs[output_dir / 'stars.json'] = render_stars_json(catalog, groups)
    outputs[readme] = replace_readme_section(readme.read_text(encoding='utf-8'), render_readme(catalog, groups))
    output_dir.mkdir(parents=True, exist_ok=True)
    for path in output_dir.glob('*.md'):
        if path not in outputs and (GENERATED in path.read_text() or 'Agent note: generated from the authenticated GitHub stars list' in path.read_text()):
            path.unlink()
    for path, text in outputs.items():
        path.write_text(text, encoding='utf-8')
    validate_export(catalog, groups, output_dir, readme)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--readme', type=Path, default=Path('README.md'))
    parser.add_argument('--catalog', type=Path, default=Path('docs/stars/catalog.json'))
    parser.add_argument('--offline', action='store_true', help='Render the reviewed public snapshot without API calls')
    parser.add_argument('--check', action='store_true', help='Validate committed export without rewriting')
    args = parser.parse_args()
    if args.check:
        check_committed_export(args.output_dir, args.readme, args.catalog)
        return 0
    catalog = json.loads(args.catalog.read_text(encoding='utf-8'))
    if args.offline:
        stars = catalog['repositories']
    else:
        token = os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN')
        if not token:
            parser.error('GH_TOKEN or GITHUB_TOKEN is required unless --offline is used')
        stars = fetch_stars(token, catalog['account'])
        refresh_catalog_metadata(catalog, stars)
    export(
        stars,
        catalog,
        args.output_dir,
        args.readme,
        unsorted_notes=load_unsorted_notes(args.output_dir / 'stars.json') or None,
    )
    if not args.offline:
        args.catalog.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
