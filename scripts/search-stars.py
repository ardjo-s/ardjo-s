#!/usr/bin/env python3
"""Find starred repositories in docs/stars/stars.json (French or English, accents optional)."""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path

DEFAULT_STARS = Path(__file__).resolve().parents[1] / 'docs/stars/stars.json'
EXACT_NAME = 100
ALL_TERMS = 10
# Points per query term found in a field; a term can score in several fields.
FIELD_WEIGHTS = (('name', 8), ('keywords', 5), ('purpose', 3), ('description', 2), ('category', 1))
JSON_FIELDS = ('name', 'url', 'category', 'category_id', 'description', 'purpose', 'keywords', 'archived', 'fork', 'score')


def load_stars(path: Path | str) -> dict:
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(data, dict) or not isinstance(data.get('categories'), list) or not isinstance(data.get('repositories'), list):
        raise ValueError('invalid stars.json structure')
    for category in data['categories']:
        count = category.get('count') if isinstance(category, dict) else None
        if not isinstance(category, dict) or not all(isinstance(category.get(k), str) for k in ('id', 'slug', 'name')) or not isinstance(count, int) or isinstance(count, bool):
            raise ValueError('invalid category row in stars.json')
    for repo in data['repositories']:
        if not isinstance(repo, dict) or not all(isinstance(repo.get(k), str) for k in ('name', 'url', 'category', 'category_id')):
            raise ValueError('invalid repository row in stars.json')
        for opt in ('description', 'purpose'):
            if opt in repo and repo[opt] is not None and not isinstance(repo[opt], str):
                raise ValueError('invalid repository row in stars.json')
        if 'keywords' in repo and repo['keywords'] is not None and (
            not isinstance(repo['keywords'], list) or not all(isinstance(item, str) for item in repo['keywords'])
        ):
            raise ValueError('invalid repository row in stars.json')
    return data


def normalize(text: str) -> str:
    folded = text.replace('œ', 'oe').replace('Œ', 'oe').replace('æ', 'ae').replace('Æ', 'ae')
    decomposed = unicodedata.normalize('NFKD', folded)
    return ''.join(char for char in decomposed if not unicodedata.combining(char)).casefold()


def tokens(text: str) -> list[str]:
    return re.findall(r'[a-z0-9]+(?:\+\+|#)?', normalize(text))


def _token_matches(term: str, token: str) -> bool:
    if len(term) == 1 or term.endswith(('+', '#')):
        return token == term
    return token.startswith(term)


def score_repo(repo: dict, terms: list[str], raw_query: str) -> int:
    """Rank one repo: exact name > name token > keyword > purpose > description > category.

    Multi-character alphanumeric terms match token prefixes (`agent` finds `agents`);
    single-character and symbol-suffixed terms (`c`, `c++`, `c#`) match exact tokens.
    """
    query = normalize(raw_query).strip()
    name = normalize(repo['name'])
    score = EXACT_NAME if query and query in (name, name.split('/')[-1]) else 0
    fields = {
        'name': tokens(repo['name']),
        'keywords': tokens(' '.join(repo.get('keywords') or [])),
        'purpose': tokens(repo.get('purpose') or ''),
        'description': tokens(repo.get('description') or ''),
        'category': tokens(repo.get('category') or ''),
    }
    matched = 0
    for term in terms:
        hits = [weight for field, weight in FIELD_WEIGHTS if any(_token_matches(term, token) for token in fields[field])]
        score += sum(hits)
        matched += bool(hits)
    if terms and matched == len(terms):
        score += ALL_TERMS
    return score


def category_ids(data: dict, needle: str) -> set[str]:
    """Match a category by id, slug, or a case-insensitive substring of its name."""
    wanted = normalize(needle).strip()
    if not wanted:
        raise ValueError('category must not be empty (see --categories)')
    ids = {
        category['id'] for category in data['categories']
        if wanted in (normalize(category['id']), normalize(category['slug'])) or wanted in normalize(category['name'])
    }
    if not ids:
        raise ValueError(f'unknown category: {needle} (see --categories)')
    return ids


def search_stars(
    data: dict,
    query: str,
    category: str | None = None,
    limit: int = 10,
    include_archived: bool = True,
) -> list[dict]:
    if limit < 0:
        raise ValueError('limit must be >= 0')
    terms = tokens(query)
    repos = data['repositories']
    if category is not None:
        wanted = category_ids(data, category)
        repos = [repo for repo in repos if repo['category_id'] in wanted]
    if not include_archived:
        repos = [repo for repo in repos if not repo.get('archived')]
    matches = []
    for repo in repos:
        score = score_repo(repo, terms, query) if terms else 0
        if terms and score == 0:
            continue
        matches.append({**repo, 'score': score})
    matches.sort(key=lambda repo: (-repo['score'], repo['name'].casefold()))
    return matches[:limit] if limit else matches


def format_match(repo: dict) -> str:
    flags = (' · archived' if repo.get('archived') else '') + (' · fork' if repo.get('fork') else '')
    summary = repo.get('purpose') or repo.get('description') or ''
    return f"{repo['name']} [{repo['category']}]{flags} | {summary} | {repo['url']}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('query', nargs='*', help='words to find; empty is allowed with --category')
    parser.add_argument('--stars', type=Path, default=DEFAULT_STARS, help='path to stars.json')
    parser.add_argument('--category', help='category id, slug, or part of its name')
    parser.add_argument('--limit', type=int, default=10, help='maximum matches (0 = unlimited)')
    parser.add_argument('--no-archived', action='store_true', help='exclude archived repositories')
    parser.add_argument('--json', action='store_true', help='print matches as a JSON array')
    parser.add_argument('--categories', action='store_true', help='list categories and exit')
    args = parser.parse_args(argv)
    if args.limit < 0:
        parser.error('--limit must be >= 0')
    try:
        data = load_stars(args.stars)
    except (OSError, json.JSONDecodeError, ValueError) as error:
        parser.error(f'cannot load {args.stars}: {error}')
    if args.categories:
        for category in data['categories']:
            print(f"{category['slug']} | {category['id']} | {category['count']} | {category['name']}")
        return 0
    query = ' '.join(args.query)
    if not tokens(query) and args.category is None:
        parser.error('give a query, --category, or --categories')
    try:
        matches = search_stars(data, query, args.category, args.limit, not args.no_archived)
    except ValueError as error:
        parser.error(str(error))
    if args.json:
        rows = [
            {field: repo.get(field, [] if field == 'keywords' else '') for field in JSON_FIELDS}
            for repo in matches
        ]
        print(json.dumps(rows, ensure_ascii=False, separators=(',', ':')))
    else:
        for repo in matches:
            print(format_match(repo))
    return 0


if __name__ == '__main__':
    sys.exit(main())
