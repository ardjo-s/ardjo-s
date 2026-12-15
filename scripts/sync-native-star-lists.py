#!/usr/bin/env python3
"""Reconcile public native GitHub lists with the reviewed catalog via gh."""
import argparse
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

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


def graphql(query, variables=None, *, token=None):
    if token is None and query.lstrip().startswith('mutation'):
        token = os.environ.get('GH_LISTS_TOKEN')
    environment = {**os.environ, 'GH_TOKEN': token} if token else None
    result = subprocess.run(
        ['gh', 'api', 'graphql', '--input', '-'],
        input=json.dumps({'query': query, 'variables': variables or {}}),
        text=True, capture_output=True, timeout=180, env=environment,
    )
    payload = json.loads(result.stdout) if result.stdout.strip() else {}
    if payload.get('errors'):
        raise ValueError('; '.join(error['message'] for error in payload['errors']))
    result.check_returncode()
    return payload['data']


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
    for item in lists:
        item['items'], cursor = [], None
        if item['id'] in exclude_items_for:
            continue
        while True:
            connection = graphql('''query($id:ID!,$cursor:String){node(id:$id){... on UserList{
              items(first:100,after:$cursor){pageInfo{hasNextPage endCursor}
                nodes{... on Repository{id isPrivate}}}
            }}}''', {'id': item['id'], 'cursor': cursor})['node']['items']
            if any(not repo.get('id') for repo in connection['nodes']):
                raise ValueError('Incomplete native list inventory; refusing to alter memberships')
            item['items'].extend(connection['nodes'])
            if not connection['pageInfo']['hasNextPage']:
                break
            cursor = connection['pageInfo']['endCursor']
    return lists


def live_public_stars():
    result = subprocess.run(
        ['gh', 'api', '--paginate', '--slurp', '-H', 'Accept: application/vnd.github.star+json',
         'user/starred?per_page=100'],
        text=True, capture_output=True, check=True,
    )
    return {star['repo']['node_id']: datetime.fromisoformat(star['starred_at'].replace('Z', '+00:00'))
            for page in json.loads(result.stdout) for star in page if not star['repo']['private']}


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


def synchronize(catalog, apply, adopt_legacy=False, defer_recent=False):
    known = {repo['id'] for repo in catalog['repositories']}
    for attempt in range(2):
        lists = inventory(catalog['account'])
        stars = live_public_stars()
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
            after = inventory(catalog['account'])
            verified = set(live_public_stars())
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


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        print(str(error) if isinstance(error, ValueError) else 'gh API request failed; rerun the check before retrying', file=sys.stderr)
        sys.exit(1)
