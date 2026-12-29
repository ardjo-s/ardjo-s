#!/usr/bin/env python3
"""Assign unsorted public stars to existing catalog categories. Never create a category."""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import importlib.util
import json
import math
import os
import re
import sys
import threading
import unicodedata
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOKEN = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')
STOP = {
    'a', 'an', 'the', 'and', 'or', 'of', 'to', 'for', 'in', 'on', 'with', 'from', 'by',
    'as', 'is', 'are', 'was', 'were', 'be', 'been', 'being', 'this', 'that', 'these',
    'those', 'it', 'its', 'at', 'into', 'over', 'under', 'than', 'then', 'so', 'if',
    'not', 'no', 'nor', 'your', 'you', 'we', 'our', 'their', 'they', 'them', 'he',
    'she', 'his', 'her', 'i', 'me', 'my', 'open', 'source', 'opensource', 'repo',
    'repository', 'github', 'project', 'tool', 'tools', 'using', 'used', 'use',
    'based', 'powered', 'built', 'build', 'building', 'make', 'making', 'app', 'apps',
    'application', 'applications', 'platform', 'platforms', 'library', 'libraries',
    'framework', 'frameworks', 'simple', 'easy', 'new', 'le', 'la', 'les', 'un',
    'une', 'des', 'de', 'du', 'et', 'ou', 'pour', 'dans', 'avec', 'sur', 'par',
    'ce', 'cette', 'ces', 'license', 'mit', 'badge', 'img', 'svg', 'png', 'jpg',
    'jpeg', 'html', 'http', 'https', 'www', 'com', 'org', 'div', 'align', 'center',
    'width', 'height', 'src', 'href', 'alt', 'blank', 'target', 'rel',
}
NEIGHBOUR_WEIGHT = 0.55
NEIGHBOUR_K = 5
REVIEW_GAP = 0.12
REVIEW_MIN_SCORE = 0.2
README_CHARS = 1800
CLASSIFIER_ID = 'star-catalog-nn-v2'
JEV_URL = 'https://api.typesafe.ai/v1/systemone'
JEV_MODEL = 'jev-latest'
JEV_TIMEOUT = 30
JEV_CONCURRENCY = 3
JEV_MAX_CALLS = 100
JEV_AGREE_MIN = 0.65
JEV_OVERRIDE_MIN = 0.8
JEV_DUEL_MIN = 0.7
JEV_README_CHARS = 800
JEV_DUEL_README_CHARS = 4000
JEV_ENRICHED_README_CHARS = 3000
ENRICHED_README_CHARS = 3000
JEV_FEW_SHOT = 3
JEV_VOTE_COUNT = 3
CLASSIFY_MAX_ROUNDS = 3
DEFAULT_JEV_CACHE = Path('docs/stars/.classify-jev-cache.json')
HUMAN_MEMBER_WEIGHT = 3.0
HUMAN_CORRECTION_WEIGHT = 4.0
BOT_MEMBER_WEIGHT = 1.0
LOW_CONFIDENCE_MEMBER_WEIGHT = 0.0
VERIFY_RULE_IDS = frozenset({'mobile-sim', 'generic-agent-skills'})
JEV_RULE_VERIFY_MIN = JEV_AGREE_MIN
JEV_CATEGORY_INSTRUCTIONS = (
    'Which existing catalog category is the primary useful outcome of this repository? '
    'Domain-specific skills follow their domain. '
    'Generic agent skills packs not tied to a specific domain go to Agent Methods, Skills & Configuration.'
)
JEV_CONFIDENT_INSTRUCTIONS = 'the chosen category clearly fits this repository'
JEV_DUEL_INSTRUCTIONS = (
    'Choose only between these two classifier finalists. Which one is the primary useful outcome? '
    'Domain-specific skills follow their domain. '
    'Generic agent skills packs not tied to a specific domain go to Agent Methods, Skills & Configuration.'
)

# Domain rules from catalog definitions and AGENTS.md (domain skills follow their domain; generic agent skills packs go to Agent Methods).
# Match name + description + topics only — README noise must not fire a reason.
DOMAIN_RULES = (
    {
        'id': 'agent-phone-control',
        'any': {'phone_control', 'phone_use', 'iphone_automation', 'android_remote', 'mobile_control'},
        'also': {'mcp', 'agent', 'agents'},
        'category': 'category_04',
        'boost': 0.35,
        'down': {'category_10': 0.2, 'category_18': 0.2},
        'reason': 'phone control exposed to agents; video and privacy are supporting features',
    },
    {
        'id': 'games-3d-skill',
        'any': {'blender', 'unreal', 'unity', 'godot', 'game_development', '3d_models', 'gaussian_splat'},
        'also': {'skill', 'skills', 'addon', 'mcp'},
        'category': 'category_23',
        'boost': 0.28,
        'down': {'category_03': 0.08},
        'reason': 'domain-specific 3D/game skill follows Games & 3D',
    },
    {
        'id': 'games-3d',
        'any': {'blender', 'unreal', 'unity', 'godot', 'game_development', '3d_models'},
        'category': 'category_23',
        'boost': 0.18,
        'reason': 'Blender/Unreal/game-pipeline terms',
    },
    {
        'id': 'mail',
        'any': {'email', 'inbox', 'mailbox', 'messagerie', 'courrier'},
        'category': 'category_19',
        'boost': 0.2,
        'reason': 'mail/inbox is Knowledge & Productivity, not the host',
    },
    {
        'id': 'mail-name',
        'any': {'mail', 'cloud-mail', 'cloud_mail'},
        'also': {'email', 'inbox', 'mailbox', 'cloudflare_email'},
        'category': 'category_19',
        'boost': 0.2,
        'reason': 'mail/inbox is Knowledge & Productivity, not the host',
    },
    {
        'id': 'cloudflare-host',
        'any': {'email', 'inbox', 'mailbox'},
        'also': {'cloudflare', 'workers', 'cloudflare_workers'},
        'category': 'category_19',
        'boost': 0.1,
        'down': {'category_15': 0.12},
        'reason': 'Cloudflare is the host, not the purpose',
    },
    {
        'id': 'mobile-sim',
        'any': {'simulator', 'simulators', 'emulator', 'emulators', 'simslim', 'simctl'},
        'also': {
            'ios', 'android', 'iphone', 'ipad', 'mobile', 'react_native', 'expo',
            'xcode', 'tvos', 'watchos', 'visionos', 'apple',
        },
        'category': 'category_12',
        'boost': 0.22,
        'down': {'category_25': 0.08},
        'reason': 'mobile/simulator development environment',
    },
    {
        'id': 'mobile-native',
        'any': {'ios', 'android', 'tvos', 'watchos', 'visionos'},
        'also': {'simulator', 'simulators', 'react_native', 'expo', 'xcode'},
        'category': 'category_12',
        'boost': 0.22,
        'down': {'category_25': 0.08},
        'reason': 'mobile/simulator development environment',
    },
    {
        'id': 'ui-blocks',
        'any': {'ui_components', 'design_system', 'tailwind', 'tailwindcss', 'figma', 'typography'},
        'category': 'category_11',
        'boost': 0.2,
        'down': {'category_12': 0.06},
        'reason': 'UI components/blocks, not an application framework',
    },
    {
        'id': 'ui-react-blocks',
        'any': {'components', 'blocks'},
        'also': {'react', 'motion', 'tailwind', 'tailwindcss'},
        'category': 'category_11',
        'boost': 0.2,
        'down': {'category_12': 0.06},
        'reason': 'copy-source UI blocks rather than an app runtime',
    },
    {
        'id': 'video-studio',
        'any': {'video', 'screen_recording', 'mp4', 'webm', 'recording_studio', 'video_editor'},
        'category': 'category_10',
        'boost': 0.22,
        'down': {'category_09': 0.08},
        'reason': 'primary deliverable is video/image, not voice-only capture',
    },
    {
        'id': 'recording-video',
        'any': {'recording', 'studio', 'podcast'},
        'also': {'video', 'screen', '4k', 'mp4', 'webm'},
        'category': 'category_10',
        'boost': 0.22,
        'down': {'category_09': 0.08},
        'reason': 'recording studio whose output is video',
    },
    {
        'id': 'agent-spec',
        'any': {'specification', 'spec', 'standard', 'standards'},
        'also': {'agent', 'agents'},
        'category': 'category_03',
        'boost': 0.2,
        'down': {'category_02': 0.05, 'category_13': 0.06},
        'reason': 'agent specification/methods, not a runtime',
    },
    {
        'id': 'security-domain',
        'any': {'pentest', 'pentesters', 'hacking', 'privacy', 'vulnerability', 'authn', 'secrets', '1password', 'password_manager'},
        'category': 'category_18',
        'boost': 0.2,
        'reason': 'security, privacy and identity follow that domain',
    },
    {
        'id': 'image-video-skill',
        'any': {'video', 'image', 'presentation', 'slides'},
        'also': {'skill', 'skills'},
        'category': 'category_10',
        'boost': 0.2,
        'down': {'category_03': 0.08},
        'reason': 'domain-specific video/image skill follows Image, Video & Presentations',
    },
    {
        'id': 'inference-gateway',
        'any': {
            'gateway', 'inference', 'vllm', 'llamacpp', 'llama_cpp', 'model_server',
            'inference_engine', 'llm_gateway', 'agentgateway', 'agentic_proxy',
            'llm_apis', 'geforce',
        },
        'category': 'category_07',
        'boost': 0.3,
        'down': {'category_23': 0.12, 'category_12': 0.08},
        'reason': 'inference runtime, API gateway or model proxy',
    },
    {
        'id': 'linter',
        'any': {'linter', 'lints', 'clippy', 'eslint', 'static_analysis'},
        'category': 'category_14',
        'boost': 0.24,
        'down': {'category_03': 0.1},
        'reason': 'linters and static analysis are Testing, Debugging & Code Quality',
    },
    {
        'id': 'dictation',
        'any': {'dictation', 'wispr', 'speech_to_text', 'voice_dictation', 'superwhisper'},
        'category': 'category_09',
        'boost': 0.24,
        'down': {'category_19': 0.1},
        'reason': 'dictation/speech-to-text follows Voice, Audio & Music',
    },
    {
        'id': 'memory-rag',
        'any': {'memory_layer', 'long_term_memory', 'rag'},
        'also': {'agent', 'agents', 'ai'},
        'category': 'category_05',
        'boost': 0.24,
        'down': {'category_03': 0.08, 'category_10': 0.08},
        'reason': 'memory/RAG for agents follows AI Memory, Context & RAG',
    },
    {
        'id': 'models-on-device',
        'any': {'coreml', 'coreai', 'coreai-models', 'model_export'},
        'category': 'category_06',
        'boost': 0.24,
        'down': {'category_12': 0.12},
        'reason': 'model export/training artifacts, not an app or simulator runtime',
    },
    {
        'id': 'generic-agent-skills',
        'any': {
            'agent_skills', 'agent-skills', 'claude_skills', 'claude-skills',
            'codex_skills', 'cursor_skills', 'generic_agent',
        },
        'also': {'pack', 'packs', 'generic', 'reusable', 'collection', 'catalog'},
        'name_any': {'skills', 'agent-skills', 'claude-skills', 'codex-skills', 'cursor-skills'},
        'forbid': {
            'blender', 'unreal', 'unity', 'godot', 'game_development', '3d_models', 'gaussian_splat',
            'video', 'image', 'presentation', 'slides', 'deck', 'poster', 'magazine', 'motion',
            'animation', 'audio', 'music', 'voice', 'voices',
            'seo', 'ads', 'advertising', 'marketing', 'lighthouse', 'evals', 'swiftui', 'threejs',
        },
        'category': 'category_03',
        'boost': 0.24,
        'reason': 'generic agent skills pack not tied to a specific domain follows Agent Methods, Skills & Configuration',
    },
)

# awesome-* lists follow their subject, not the generic software-directory bucket.
AWESOME_SUBJECTS = (
    ({'sysadmin', 'devops', 'scalability', 'system-design', 'distributed-systems'}, 'category_15', 'awesome list subject is Systems, Cloud & DevOps'),
    ({'tailwind', 'tailwindcss', 'react-components', 'android-ui', 'ui'}, 'category_11', 'awesome list subject is UI & Product Design'),
    ({'godot', 'unity', 'unreal', 'blender'}, 'category_23', 'awesome list subject is Games & 3D'),
    ({'hacking', 'pentest', 'pentesters', 'privacy', 'security', 'web-security'}, 'category_18', 'awesome list subject is Security, Privacy & Identity'),
    ({'pytorch', 'tensorflow'}, 'category_06', 'awesome list subject is AI Models & Training'),
    ({'skills', 'subagents', 'claude-skills', 'ai-software-engineering', 'awesome-ai-software-engineering'}, 'category_03', 'awesome list subject is Agent Methods, Skills & Configuration'),
    ({'creative-coding', 'creative'}, 'category_10', 'awesome list subject is Image, Video & Presentations'),
    ({'generative-ai'}, 'category_26', 'awesome list subject is AI Engineering & Learning'),
    ({'llm', 'llm-apis'}, 'category_07', 'awesome list subject is AI Inference & Gateways'),
    ({'remote-job', 'cv', 'seo'}, 'category_20', 'awesome list subject is Marketing, Sales & Careers'),
    ({'raspberry-pi', 'raspberry', 'flipperzero', 'flipper'}, 'category_24', 'awesome list subject is Robotics, Hardware & CAD'),
    ({'go', 'golang', 'ruby', 'nodejs', 'node', 'swift', 'rust', 'vite', 'readme', 'guidelines', 'ddd', 'interview', 'patterns', 'competitive'}, 'category_13', 'awesome list subject is Developer Tools & Languages'),
    ({'mac'}, 'category_19', 'awesome list of macOS software is a transversal directory'),
)


def load_stars_module():
    spec = importlib.util.spec_from_file_location('stars', Path(__file__).with_name('sync-github-stars.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


stars = load_stars_module()


_RE_CODE_BLOCK = re.compile(r'```.*?```', re.S)
_RE_INLINE_CODE = re.compile(r'`[^`]+`')
_RE_IMAGE = re.compile(r'!\[[^\]]*\]\([^)]*\)')
_RE_LINK = re.compile(r'\[([^\]]*)\]\([^)]*\)')
_RE_HTML_TAG = re.compile(r'<[^>]+>')
_RE_URL = re.compile(r'https?://\S+')
_RE_ENTITY = re.compile(r'&[a-z]+;', re.I)


def fold(text: str) -> str:
    if not text:
        return ''
    if text.isascii():
        return text.lower()
    text = unicodedata.normalize('NFKD', text)
    return ''.join(ch for ch in text if not unicodedata.combining(ch)).lower()


def strip_markup(text: str) -> str:
    if not text:
        return ''
    if '`' in text:
        if '```' in text:
            text = _RE_CODE_BLOCK.sub(' ', text)
        if '`' in text:
            text = _RE_INLINE_CODE.sub(' ', text)
    if '[' in text:
        if '![' in text:
            text = _RE_IMAGE.sub(' ', text)
        text = _RE_LINK.sub(r' \1 ', text)
    if '<' in text:
        text = _RE_HTML_TAG.sub(' ', text)
    if 'http' in text:
        text = _RE_URL.sub(' ', text)
    if '&' in text:
        text = _RE_ENTITY.sub(' ', text)
    return text


def tokens(text: str) -> list[str]:
    words = []
    compounds = []
    for match in TOKEN.finditer(fold(strip_markup(text))):
        parts = match.group(0).split('-')
        kept = [word for word in parts if len(word) >= 2 and word not in STOP and not word.isdigit()]
        words.extend(kept)
        # Two retained words already form a bigram. Preserve other hyphenated names.
        if len(parts) > 2 or (len(parts) == 2 and len(kept) < 2):
            compounds.append('_'.join(parts))
    bigrams = [f'{left}_{right}' for left, right in zip(words, words[1:])]
    return words + bigrams + compounds


def _unit_vector(vec: dict[str, float]) -> dict[str, float]:
    norm = math.sqrt(sum(value * value for value in vec.values())) or 1.0
    inv = 1.0 / norm
    return {key: value * inv for key, value in vec.items()}


def cosine(left: dict[str, float], right: dict[str, float]) -> float:
    if not left or not right:
        return 0.0
    smaller, larger = (left, right) if len(left) <= len(right) else (right, left)
    numerator = sum(val * larger[key] for key, val in smaller.items() if key in larger)
    if not numerator:
        return 0.0
    norm_l = math.sqrt(sum(value * value for value in left.values())) or 1.0
    norm_r = math.sqrt(sum(value * value for value in right.values())) or 1.0
    return numerator / (norm_l * norm_r)


def weighted(bag: list[str], idf: dict[str, float]) -> dict[str, float]:
    counts = Counter(bag)
    return {token: (1 + math.log(count)) * idf.get(token, 1.0) for token, count in counts.items()}


def category_map(catalog: dict) -> dict[str, dict]:
    return {category['id']: category for category in catalog['categories']}


def repo_document(repo: dict) -> list[str]:
    parts = [
        repo.get('name', '').split('/')[-1],
        repo.get('description') or '',
        repo.get('purpose') or '',
        repo.get('evidence_quote') or '',
        ' '.join(repo.get('keywords') or []),
    ]
    return tokens(' '.join(parts))


def query_document(name: str, features: dict) -> list[str]:
    repo = name.split('/')[-1]
    bag = []
    bag.extend(tokens(repo.replace('-', ' ').replace('_', ' ')) * 4)
    bag.extend(tokens(features.get('description') or '') * 5)
    bag.extend(tokens(' '.join(features.get('topics') or [])) * 6)
    bag.extend(tokens(features.get('language') or ''))
    readme_limit = int(features.get('readme_limit') or ENRICHED_README_CHARS)
    bag.extend(tokens(strip_markup(features.get('readme') or '')[:readme_limit]))
    homepage = features.get('homepage') or ''
    if homepage:
        bag.extend(tokens(homepage.replace('https://', ' ').replace('http://', ' ').replace('/', ' ')))
    return bag


def title_token_set(name: str, features: dict) -> set[str]:
    """Tokens that may fire domain-rule reasons: name, description, topics, language."""
    repo = name.split('/')[-1].replace('_', '-')
    bag = []
    bag.extend(tokens(repo.replace('-', ' ')))
    bag.extend(tokens(repo))
    bag.extend(tokens(features.get('description') or ''))
    bag.extend(tokens(' '.join(features.get('topics') or [])))
    bag.extend(tokens(features.get('language') or ''))
    return set(bag)


def rule_matches(rule: dict, token_set: set[str], name: str | None = None) -> bool:
    if rule.get('forbid') and (rule['forbid'] & token_set):
        return False
    if name and rule.get('name_any'):
        repo = fold(name.split('/')[-1]).replace('_', '-')
        aliases = {fold(item).replace('_', '-') for item in rule['name_any']}
        if repo in aliases and ({'agent', 'agents'} & token_set):
            return True
    if not (rule['any'] & token_set):
        return False
    if 'also' in rule and not (rule['also'] & token_set):
        return False
    return True


def is_awesome_list(name: str) -> bool:
    repo = fold(name.split('/')[-1]).replace('_', '-')
    return repo.startswith('awesome') or '-awesome' in repo or repo.endswith('awesome')


def expand_needles(needles: set[str]) -> set[str]:
    """Match token() hyphen/underscore forms so awesome-remote-job hits remote_job."""
    expanded = set()
    for needle in needles:
        expanded.add(needle)
        expanded.add(needle.replace('-', '_'))
        expanded.add(needle.replace('_', '-'))
    return expanded


def awesome_subject(name: str, title: set[str]) -> tuple[str, str] | None:
    if not is_awesome_list(name):
        return None
    repo = fold(name.split('/')[-1]).replace('_', '-')
    subject = set(tokens(repo.replace('-', ' '))) | set(tokens(repo)) | title | {repo, repo.replace('-', '_')}
    for needles, category, reason in AWESOME_SUBJECTS:
        if expand_needles(needles) & subject:
            return category, reason
    return None


class CatalogIndex:
    def __init__(self, catalog: dict, hold_out: set[str] | None = None):
        hold_out = hold_out or set()
        self.categories = category_map(catalog)
        if not self.categories:
            raise ValueError('catalog has no categories')
        members: dict[str, list[dict]] = defaultdict(list)
        for repo in catalog['repositories']:
            if repo['name'] in hold_out or repo['id'] in hold_out:
                continue
            members[repo['category']].append(repo)
        self.members = members
        bags = {cid: self._category_bag(cid) for cid in self.categories}
        document_frequency: Counter[str] = Counter()
        for bag in bags.values():
            document_frequency.update(set(bag))
        n_docs = len(bags)
        self.idf = {
            token: math.log((n_docs + 1) / (count + 1)) + 1
            for token, count in document_frequency.items()
        }
        self.category_vectors = {cid: weighted(bag, self.idf) for cid, bag in bags.items()}
        self.member_vectors = [
            (cid, repo['name'], weighted(repo_document(repo), self.idf), member_weight(repo), repo)
            for cid, repos in members.items()
            for repo in repos
        ]
        self.human_members = [
            item for item in self.member_vectors if is_human_label(item[4])
        ]
        self._unit_category_vectors = {
            cid: _unit_vector(vector) for cid, vector in self.category_vectors.items()
        }
        self._positive_members: list[tuple[str, str, float, int]] = []
        self._member_postings: dict[str, list[tuple[int, float]]] = defaultdict(list)
        self._first_k_positive: dict[str, list[tuple[int, str, float]]] = defaultdict(list)
        cat_pos: Counter[str] = Counter()
        for cid, repo_name, vector, weight, _repo in self.member_vectors:
            if weight <= 0:
                continue
            member_idx = len(self._positive_members)
            pos = cat_pos[cid]
            cat_pos[cid] = pos + 1
            self._positive_members.append((cid, repo_name, weight, pos))
            if pos < NEIGHBOUR_K:
                self._first_k_positive[cid].append((member_idx, repo_name, weight))
            unit = _unit_vector(vector)
            for tok, uval in unit.items():
                self._member_postings[tok].append((member_idx, uval))
        self._human_unit_vectors = [
            (cid, repo_name, _unit_vector(vector), repo)
            for cid, repo_name, vector, _weight, repo in self.human_members
        ]
        self._human_unit_by_cat: dict[str, list[tuple[str, str, dict[str, float], dict]]] = defaultdict(list)
        for item in self._human_unit_vectors:
            self._human_unit_by_cat[item[0]].append(item)

    def _category_bag(self, category_id: str) -> list[str]:
        category = self.categories[category_id]
        bag: list[str] = []
        bag.extend(tokens(category['name']) * 6)
        bag.extend(tokens(category['description']) * 4)
        bag.extend(tokens(category['definition']) * 5)
        bag.extend(tokens(category['slug'].replace('-', ' ')) * 3)
        keywords = []
        for repo in self.members.get(category_id, []):
            keywords.extend(repo.get('keywords') or [])
            repeat = max(1, int(round(member_weight(repo))))
            bag.extend(tokens(repo.get('description') or '') * repeat)
            bag.extend(tokens(repo.get('purpose') or '') * repeat)
            bag.extend(tokens((repo.get('evidence_quote') or '')[:400]) * repeat)
            bag.extend(tokens(repo['name'].split('/')[-1]) * repeat)
        bag.extend(tokens(' '.join(keywords)) * 2)
        return bag

    def score(self, name: str, features: dict) -> list[dict]:
        query = query_document(name, features)
        query_vec = weighted(query, self.idf)
        query_unit = _unit_vector(query_vec)
        title = title_token_set(name, features)
        scores = {
            cid: sum(qval * uvec[tok] for tok, qval in query_unit.items() if tok in uvec)
            for cid, uvec in self._unit_category_vectors.items()
        }
        reasons: dict[str, list[str]] = {cid: [] for cid in scores}
        applied_rules: dict[str, list[str]] = defaultdict(list)
        dots: dict[int, float] = {}
        postings = self._member_postings
        for tok, qval in query_unit.items():
            for member_idx, mval in postings.get(tok, ()):
                dots[member_idx] = dots.get(member_idx, 0.0) + qval * mval
        hits_by_cat: dict[str, list[tuple[float, int, str, float, int]]] = defaultdict(list)
        positive_members = self._positive_members
        for member_idx, sim in dots.items():
            cid, repo_name, weight, pos = positive_members[member_idx]
            hits_by_cat[cid].append((sim, pos, repo_name, weight, member_idx))
        for cid, fallbacks in self._first_k_positive.items():
            cat_hits = hits_by_cat.get(cid)
            if cat_hits:
                cat_hits.sort(key=lambda item: (-item[0], item[1]))
                top = [(item[0], item[2], item[3]) for item in cat_hits[:NEIGHBOUR_K]]
                if len(top) < NEIGHBOUR_K:
                    hit_ids = {item[4] for item in cat_hits}
                    for m_idx, r_name, weight in fallbacks:
                        if m_idx not in hit_ids:
                            top.append((0.0, r_name, weight))
                            if len(top) >= NEIGHBOUR_K:
                                break
            else:
                top = [(0.0, r_name, weight) for _m_idx, r_name, weight in fallbacks]
            total_w = sum(item[2] for item in top) or 1.0
            scores[cid] += NEIGHBOUR_WEIGHT * (sum(item[0] * item[2] for item in top) / total_w)
            reasons[cid].append(f'nearest classified neighbour {top[0][1]}')
        applied = set()
        for rule in DOMAIN_RULES:
            if rule['id'] in applied:
                continue
            if rule['id'] == 'generic-agent-skills' and any(item.endswith('-skill') for item in applied):
                continue
            if not rule_matches(rule, title, name):
                continue
            if rule['category'] not in scores:
                continue
            scores[rule['category']] += rule['boost']
            reasons[rule['category']].append(rule['reason'])
            for cid, penalty in (rule.get('down') or {}).items():
                if cid in scores:
                    scores[cid] -= penalty
            applied.add(rule['id'])
            applied_rules[rule['category']].append(rule['id'])
            # A more specific skill rule replaces the generic same-domain rule.
            if rule['id'].endswith('-skill'):
                applied.add(rule['id'].removesuffix('-skill'))
        awesome = awesome_subject(name, title)
        if awesome:
            category, reason = awesome
            if category in scores:
                scores[category] += 0.32
                reasons[category].append(reason)
                if category != 'category_19' and 'category_19' in scores:
                    scores['category_19'] -= 0.08
        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        return [
            {
                'category': cid,
                'name': self.categories[cid]['name'],
                'score': score,
                'reasons': reasons[cid],
                'applied_rules': list(applied_rules.get(cid, [])),
            }
            for cid, score in ranked
        ]

    def human_examples(self, name: str, features: dict, k: int = JEV_FEW_SHOT) -> list[dict]:
        """Closest human-labelled rows, preferring human corrections when they are near."""
        if not self._human_unit_vectors:
            return []
        query_unit = _unit_vector(weighted(query_document(name, features), self.idf))
        ranked = []
        for cid, repo_name, uvec, repo in self._human_unit_vectors:
            sim = sum(qval * uvec[tok] for tok, qval in query_unit.items() if tok in uvec)
            ranked.append((sim, repo_name, cid, repo))
        ranked.sort(key=lambda item: (-item[0], item[1]))
        corrections = [item for item in ranked if is_human_correction(item[3])]
        others = [item for item in ranked if not is_human_correction(item[3])]
        out = []
        seen = set()
        for _sim, repo_name, cid, repo in corrections + others:
            if repo_name in seen:
                continue
            seen.add(repo_name)
            out.append({
                'name': repo['name'],
                'category': self.categories[cid]['name'],
                'description': (repo.get('description') or '')[:240],
                'corrected': is_human_correction(repo),
            })
            if len(out) >= k:
                break
        return out

    def human_examples_for_categories(
        self, name: str, features: dict, category_ids: list[str], k: int = JEV_FEW_SHOT,
    ) -> list[dict]:
        """Closest human-labelled rows in each requested category."""
        if not self._human_unit_vectors or not category_ids:
            return []
        query_unit = _unit_vector(weighted(query_document(name, features), self.idf))
        out = []
        for cid in category_ids:
            ranked = []
            for member_cid, repo_name, uvec, repo in self._human_unit_by_cat.get(cid, ()):
                sim = sum(qval * uvec[tok] for tok, qval in query_unit.items() if tok in uvec)
                ranked.append((sim, repo_name, member_cid, repo))
            ranked.sort(key=lambda item: (-item[0], item[1]))
            taken = 0
            for _sim, repo_name, member_cid, repo in ranked:
                out.append({
                    'name': repo['name'],
                    'category': self.categories[member_cid]['name'],
                    'description': (repo.get('description') or '')[:240],
                    'corrected': is_human_correction(repo),
                })
                taken += 1
                if taken >= k:
                    break
        return out


def is_human_label(repo: dict) -> bool:
    source = repo.get('classification_source') or ''
    return source.startswith('human:')


def is_human_correction(repo: dict) -> bool:
    if not is_human_label(repo):
        return False
    candidates = repo.get('review_candidates') or []
    return bool(candidates) and candidates[0] != repo.get('category')


def member_weight(repo: dict) -> float:
    if is_human_correction(repo):
        return HUMAN_CORRECTION_WEIGHT
    if is_human_label(repo):
        return HUMAN_MEMBER_WEIGHT
    if repo.get('classification_confidence') == 'low':
        return LOW_CONFIDENCE_MEMBER_WEIGHT
    return BOT_MEMBER_WEIGHT


def classify_repo(index: CatalogIndex, name: str, features: dict) -> dict:
    ranked = index.score(name, features)
    if not ranked:
        raise ValueError(f'no category scores for {name}')
    top, runner_up = ranked[0], ranked[1] if len(ranked) > 1 else ranked[0]
    gap = top['score'] - runner_up['score'] if runner_up is not top else top['score']
    review_required = gap < REVIEW_GAP or top['score'] < REVIEW_MIN_SCORE
    reason_parts = list(top['reasons'][:3])
    if not reason_parts:
        reason_parts.append(f"nearest existing category by catalog text ({top['score']:.3f})")
    if review_required:
        reason_parts.append(f"runner-up {runner_up['name']}")
    return {
        'name': name,
        'category': top['category'],
        'category_name': top['name'],
        'score': top['score'],
        'gap': gap,
        'confidence': 'low' if review_required else 'high',
        'review_required': review_required,
        'review_candidates': [top['category'], runner_up['category']] if review_required else [],
        'review_candidate_names': [top['name'], runner_up['name']] if review_required else [],
        'reason': '; '.join(reason_parts),
        'neighbour_reason': next((part for part in top['reasons'] if part.startswith('nearest')), ''),
        'applied_rules': list(top.get('applied_rules') or []),
        'ranked': [
            {'category': row['category'], 'name': row['name'], 'score': row['score']}
            for row in ranked[:3]
        ],
    }


def category_choice_criteria(categories: list[dict]) -> dict[str, str]:
    """Choice names are the catalog headings; values are the one-line descriptions."""
    return {category['name']: category['description'] for category in categories}


def jev_questions(categories: list[dict], *, instructions: str | None = None) -> dict:
    return {
        'category': {
            'type': 'choice',
            'instructions': instructions or JEV_CATEGORY_INSTRUCTIONS,
            'criteria': category_choice_criteria(categories),
        },
    }


def jev_confident_questions(category_name: str, description: str) -> dict:
    """Noul about one already-chosen category. Questions are independent, so this is a follow-up call."""
    return {
        'confident': {
            'type': 'noul',
            'instructions': JEV_CONFIDENT_INSTRUCTIONS,
            'criteria': {
                'true': f'{category_name} clearly fits this repository. {description}',
                'false': f'{category_name} is not a clear fit for this repository.',
            },
        },
    }


def readme_excerpt(features: dict, limit: int) -> str:
    return re.sub(r'\s+', ' ', strip_markup(features.get('readme') or '')).strip()[:limit]


def jev_state(
    name: str,
    features: dict,
    decision: dict,
    *,
    readme_limit: int = JEV_README_CHARS,
    examples: list[dict] | None = None,
    chosen: dict | None = None,
) -> dict:
    state = {
        'name': name,
        'description': features.get('description') or '',
        'topics': list(features.get('topics') or []),
        'language': features.get('language') or '',
        'homepage': features.get('homepage') or '',
        'readme_excerpt': readme_excerpt(features, readme_limit),
        'classifier_top3': [
            {'name': row['name'], 'score': round(float(row['score']), 4)}
            for row in decision.get('ranked') or []
        ],
        'human_examples': examples or [],
    }
    if chosen:
        state['chosen_category'] = chosen['name']
        state['chosen_category_description'] = chosen.get('description') or ''
    return state


def _as_probability(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0 or number > 1:
        return None
    return number


def _choice_name(answer) -> str | None:
    if isinstance(answer, str):
        name = answer.strip()
        return name or None
    if not isinstance(answer, dict):
        return None
    raw = answer.get('choice', answer.get('value', answer.get('answer')))
    if not isinstance(raw, str):
        return None
    name = raw.strip()
    return name or None


def _noul_value(answer) -> float | None:
    if isinstance(answer, (int, float)) and not isinstance(answer, bool):
        return _as_probability(answer)
    if not isinstance(answer, dict):
        return None
    for key in ('noul', 'value', 'probability', 'confident'):
        parsed = _as_probability(answer.get(key))
        if parsed is not None:
            return parsed
    return None


def _jev_answers(payload: object) -> dict | None:
    if not isinstance(payload, dict):
        return None
    answers = payload.get('answers')
    return answers if isinstance(answers, dict) else None


def parse_jev_choice(payload: object) -> str | None:
    answers = _jev_answers(payload)
    if answers is None:
        return None
    return _choice_name(answers.get('category'))


def parse_jev_noul(payload: object) -> float | None:
    answers = _jev_answers(payload)
    if answers is None:
        return None
    return _noul_value(answers.get('confident'))


def parse_jev_response(payload: object) -> dict | None:
    """Return {category_name, noul} or None when a combined payload cannot be trusted."""
    category_name = parse_jev_choice(payload)
    noul = parse_jev_noul(payload)
    if not category_name or noul is None:
        return None
    return {'category_name': category_name, 'noul': noul}


def request_jev(payload: dict, api_key: str, *, timeout: float = JEV_TIMEOUT) -> dict | None:
    """POST one System One question set. Never log the key; errors return None."""
    if not api_key:
        return None
    body = json.dumps(payload).encode('utf-8')
    request = urllib.request.Request(
        JEV_URL,
        data=body,
        method='POST',
        headers={
            'Accept': 'application/json',
            'Authorization': f'Bearer {api_key}',
            'Content-Type': 'application/json',
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None
    try:
        data = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
        return None
    return data if isinstance(data, dict) else None


def accept_jev_pick(decision: dict, jev_id: str, jev_name: str, noul: float, *, evidence_date: str, how: str) -> None:
    classifier_name = decision['category_name']
    comparison = f"classifier {classifier_name} vs jev {jev_name} (confident {noul:.2f})"
    decision['category'] = jev_id
    decision['category_name'] = jev_name
    decision['review_required'] = False
    decision['confidence'] = 'high'
    decision['review_candidates'] = []
    decision['review_candidate_names'] = []
    decision['jev'] = 'decided'
    decision['classification_source'] = f'jev:{evidence_date}'
    decision['classification_confidence'] = 'high'
    decision['reason'] = f"{how}; {comparison}"


def valid_jev_category(verdict: dict | None, name_to_id: dict[str, str] | None) -> tuple[str, str] | None:
    if not verdict or not name_to_id:
        return None
    name = verdict.get('category_name')
    if not isinstance(name, str) or not name:
        return None
    jev_id = name_to_id.get(name)
    if jev_id is None:
        return None
    return jev_id, name


def publish_best_available(
    decision: dict,
    extra: str = '',
    *,
    verdict: dict | None = None,
    name_to_id: dict[str, str] | None = None,
) -> None:
    """Publish the best available existing category at low confidence. Never leaves a public star unsorted."""
    pick = valid_jev_category(verdict, name_to_id)
    if pick:
        jev_id, jev_name = pick
        decision['category'] = jev_id
        decision['category_name'] = jev_name
        if verdict and verdict.get('noul') is not None:
            extra_bit = f"best available jev pick {jev_name} (confident {verdict['noul']:.2f})"
        else:
            extra_bit = f'best available jev pick {jev_name}'
        extra = f'{extra}; {extra_bit}' if extra else extra_bit
    else:
        fallback = 'classifier top-1 published at low confidence'
        extra = f'{extra}; {fallback}' if extra else fallback
    decision['jev'] = decision.get('jev') or 'review'
    decision['review_required'] = True
    decision['confidence'] = 'low'
    decision['classification_confidence'] = 'low'
    if extra:
        decision['reason'] = f"{decision['reason']}; {extra}"


def jev_agreement_accepts(decision: dict, verdict: dict | None, name_to_id: dict[str, str]) -> bool:
    if not verdict or verdict.get('noul') is None:
        return False
    jev_id = name_to_id.get(verdict['category_name'])
    if jev_id is None:
        return False
    noul = verdict['noul']
    if jev_id == decision['category'] and noul >= JEV_AGREE_MIN:
        return True
    if noul >= JEV_OVERRIDE_MIN:
        return True
    return False


def jev_duel_accepts(decision: dict, verdict: dict | None, name_to_id: dict[str, str]) -> bool:
    if not verdict or verdict.get('noul') is None:
        return False
    jev_id = name_to_id.get(verdict['category_name'])
    allowed = set(decision.get('review_candidates') or [])
    if jev_id is None or jev_id not in allowed:
        return False
    return verdict['noul'] >= JEV_DUEL_MIN


def _run_jev_calls(jobs: list[tuple[str, dict]], *, api_key: str, post) -> dict[str, dict | None]:
    replies: dict[str, dict | None] = {}
    if not jobs:
        return replies

    def evaluate(job: tuple[str, dict]) -> tuple[str, dict | None]:
        name, payload = job
        try:
            return name, post(payload, api_key)
        except Exception:
            return name, None

    workers = max(1, min(JEV_CONCURRENCY, len(jobs)))
    if workers == 1:
        for job in jobs:
            name, payload = evaluate(job)
            replies[name] = payload
        return replies
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(evaluate, job) for job in jobs]
        for future in as_completed(futures):
            try:
                name, payload = future.result()
            except Exception:
                continue
            replies[name] = payload
    return replies


def run_choice_then_noul(
    items: list[tuple[dict, dict]],
    *,
    choice_categories: list[dict] | None,
    instructions: str,
    readme_limit: int,
    budget: int,
    api_key: str,
    post,
    index: CatalogIndex | None,
    name_to_id: dict[str, str],
    id_to_category: dict[str, dict],
    allowed_ids: set[str] | None = None,
) -> tuple[dict[str, dict | None], int, set[str]]:
    """Choice call first, then a Noul that names that pick. TypeSafe questions are independent."""
    verdicts: dict[str, dict | None] = {decision['name']: None for _features, decision in items}
    ran: set[str] = set()
    if not items or budget < 1:
        return verdicts, budget, ran

    def categories_for(decision: dict) -> list[dict]:
        if choice_categories is not None:
            return choice_categories
        return [
            id_to_category[cid]
            for cid in decision.get('review_candidates') or []
            if cid in id_to_category
        ]

    pair_slots = max(0, budget // 2)
    choice_jobs = []
    for features, decision in items:
        if len(choice_jobs) >= pair_slots:
            break
        cats = categories_for(decision)
        if len(cats) < 1:
            continue
        examples = index.human_examples(decision['name'], features) if index else []
        choice_jobs.append((decision['name'], {
            'state': jev_state(
                decision['name'], features, decision,
                readme_limit=readme_limit, examples=examples,
            ),
            'model': JEV_MODEL,
            'questions': jev_questions(cats, instructions=instructions),
        }))
    choice_replies = _run_jev_calls(choice_jobs, api_key=api_key, post=post)
    budget -= len(choice_jobs)
    ran = {name for name, _payload in choice_jobs}

    noul_jobs = []
    picked: dict[str, str] = {}
    for features, decision in items:
        if decision['name'] not in ran:
            continue
        jev_name = parse_jev_choice(choice_replies.get(decision['name']))
        if not jev_name:
            continue
        jev_id = name_to_id.get(jev_name)
        if jev_id is None or (allowed_ids is not None and jev_id not in allowed_ids):
            verdicts[decision['name']] = {'category_name': jev_name, 'noul': None}
            continue
        cat = id_to_category[jev_id]
        picked[decision['name']] = jev_name
        examples = index.human_examples(decision['name'], features) if index else []
        noul_jobs.append((decision['name'], {
            'state': jev_state(
                decision['name'], features, decision,
                readme_limit=readme_limit, examples=examples,
                chosen={'name': cat['name'], 'description': cat['description']},
            ),
            'model': JEV_MODEL,
            'questions': jev_confident_questions(cat['name'], cat['description']),
        }))
    noul_jobs = noul_jobs[: max(0, budget)]
    noul_replies = _run_jev_calls(noul_jobs, api_key=api_key, post=post)
    budget -= len(noul_jobs)
    sent_noul = {name for name, _payload in noul_jobs}
    for name, jev_name in picked.items():
        if name not in sent_noul:
            verdicts[name] = {'category_name': jev_name, 'noul': None}
            continue
        noul = parse_jev_noul(noul_replies.get(name))
        verdicts[name] = {'category_name': jev_name, 'noul': noul}
    return verdicts, budget, ran


def apply_jev_second_pass(
    rows: list[tuple[dict, dict, dict]],
    *,
    categories: list[dict],
    api_key: str,
    evidence_date: str,
    request=None,
    index: CatalogIndex | None = None,
    finalize: bool = True,
    readme_limit: int | None = None,
    include_examples: bool = True,
    how_prefix: str = '',
) -> None:
    """Second-pass only low-confidence first-pass rows. Never creates a category.

    When finalize is False, a rejection leaves the row low-confidence for a later
    enrichment round instead of publishing the fallback immediately.
    """
    low = [
        (features, decision)
        for _, features, decision in rows
        if decision.get('review_required') and not decision.get('skipped')
    ]
    if not api_key:
        if finalize:
            for _, decision in low:
                publish_best_available(decision)
        return
    pending = low
    if not pending:
        return
    name_to_id = {category['name']: category['id'] for category in categories}
    id_to_category = {category['id']: category for category in categories}
    post = request or request_jev
    budget = JEV_MAX_CALLS
    example_index = index if include_examples else None
    first_limit = JEV_README_CHARS if readme_limit is None else readme_limit
    first_verdicts, budget, ran = run_choice_then_noul(
        pending,
        choice_categories=categories,
        instructions=JEV_CATEGORY_INSTRUCTIONS,
        readme_limit=first_limit,
        budget=budget,
        api_key=api_key,
        post=post,
        index=example_index,
        name_to_id=name_to_id,
        id_to_category=id_to_category,
    )
    duels: list[tuple[dict, dict]] = []
    for features, decision in pending:
        if decision['name'] not in ran:
            if finalize:
                publish_best_available(decision, 'Jev call cap reached; published at low confidence')
            else:
                decision['reason'] = f"{decision['reason']}; Jev call cap reached"
            continue
        verdict = first_verdicts.get(decision['name'])
        if verdict:
            decision['jev_verdict'] = verdict
        if jev_agreement_accepts(decision, verdict, name_to_id):
            jev_name = verdict['category_name']
            how = (
                'jev agreed with classifier top-1'
                if name_to_id[jev_name] == decision['category']
                else 'jev override'
            )
            accept_jev_pick(
                decision, name_to_id[jev_name], jev_name, verdict['noul'],
                evidence_date=evidence_date, how=(how_prefix + how) if how_prefix else how,
            )
            continue
        extra = 'first Jev pass did not meet agreement'
        if verdict and verdict.get('category_name'):
            noul_txt = 'n/a' if verdict.get('noul') is None else f"{verdict['noul']:.2f}"
            extra = (
                f"classifier {decision['category_name']} vs jev {verdict['category_name']} "
                f"(confident {noul_txt}); first pass not accepted"
            )
        decision['reason'] = f"{decision['reason']}; {extra}"
        duels.append((features, decision))

    if not duels or budget < 2:
        for _, decision in duels:
            if finalize:
                publish_best_available(
                    decision,
                    'published at low confidence',
                    verdict=decision.get('jev_verdict'),
                    name_to_id=name_to_id,
                )
        return
    ready = []
    for features, decision in duels:
        finalists = [
            cid for cid in decision.get('review_candidates') or [] if cid in id_to_category
        ]
        if len(finalists) < 2:
            if finalize:
                publish_best_available(
                    decision,
                    'published at low confidence',
                    verdict=decision.get('jev_verdict'),
                    name_to_id=name_to_id,
                )
            continue
        ready.append((features, decision))
    finalist_ids = {
        cid
        for _, decision in ready
        for cid in decision.get('review_candidates') or []
        if cid in id_to_category
    }
    duel_verdicts, budget, duel_ran = run_choice_then_noul(
        ready,
        choice_categories=None,
        instructions=JEV_DUEL_INSTRUCTIONS,
        readme_limit=first_limit if readme_limit is not None else JEV_DUEL_README_CHARS,
        budget=budget,
        api_key=api_key,
        post=post,
        index=example_index,
        name_to_id=name_to_id,
        id_to_category=id_to_category,
        allowed_ids=finalist_ids or None,
    )
    for features, decision in ready:
        if decision['name'] not in duel_ran:
            if finalize:
                publish_best_available(
                    decision,
                    'Jev call cap reached; published at low confidence',
                    verdict=decision.get('jev_verdict'),
                    name_to_id=name_to_id,
                )
            else:
                decision['reason'] = f"{decision['reason']}; Jev call cap reached"
            continue
        verdict = duel_verdicts.get(decision['name'])
        if verdict:
            decision['jev_verdict'] = verdict
        if jev_duel_accepts(decision, verdict, name_to_id):
            accept_jev_pick(
                decision,
                name_to_id[verdict['category_name']],
                verdict['category_name'],
                verdict['noul'],
                evidence_date=evidence_date,
                how=f"{how_prefix}jev finalists duel" if how_prefix else 'jev finalists duel',
            )
            continue
        extra = 'finalists duel not accepted'
        if verdict and verdict.get('category_name'):
            noul_txt = 'n/a' if verdict.get('noul') is None else f"{verdict['noul']:.2f}"
            extra = f"duel jev {verdict['category_name']} (confident {noul_txt}); {extra}"
        if finalize:
            publish_best_available(
                decision,
                extra + '; published at low confidence',
                verdict=verdict or decision.get('jev_verdict'),
                name_to_id=name_to_id,
            )
        else:
            decision['reason'] = f"{decision['reason']}; {extra}"



def metadata_features(features: dict) -> dict:
    """Round 1: name and description only."""
    out = dict(features)
    out['readme'] = ''
    out['topics'] = []
    out['language'] = ''
    out['homepage'] = ''
    out['readme_limit'] = 0
    return out


def enriched_features(features: dict) -> dict:
    """Round 2+: README excerpt, topics, language and homepage."""
    out = dict(features)
    readme = out.get('readme') or ''
    if len(readme) > ENRICHED_README_CHARS:
        out['readme'] = readme[:ENRICHED_README_CHARS]
    out['readme_limit'] = ENRICHED_README_CHARS
    return out


def jev_cache_key(payload: dict) -> str:
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()


class JevResponseCache:
    """Persist Jev answers so a later re-run does not repeat the same calls."""

    def __init__(self, path: Path | None, post):
        self.path = Path(path) if path else None
        self.post = post
        self.hits = 0
        self.misses = 0
        self.data: dict[str, dict] = {}
        self._lock = threading.Lock()
        if self.path and self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding='utf-8'))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                loaded = {}
            if isinstance(loaded, dict):
                self.data = loaded

    def __call__(self, payload: dict, api_key: str, *, timeout: float = JEV_TIMEOUT):
        key = jev_cache_key(payload)
        with self._lock:
            entry = self.data.get(key)
            if isinstance(entry, dict) and entry.get('response') is not None:
                self.hits += 1
                return entry['response']
            self.misses += 1
        result = self.post(payload, api_key, timeout=timeout)
        if result is None:
            return None
        with self._lock:
            self.data[key] = {
                'response': result,
                'cached_at': dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
            }
            self.save()
        return result

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(f'{self.path.suffix}.{threading.get_ident()}.tmp')
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        tmp.replace(self.path)


def category_definitions(categories: list[dict]) -> list[dict]:
    return [
        {
            'name': category['name'],
            'description': category.get('description') or '',
            'definition': category.get('definition') or '',
        }
        for category in categories
    ]


def agreed_jev_votes(
    votes: list[dict | None], decision: dict, name_to_id: dict[str, str],
) -> dict | None:
    """Accept only when every vote names the same existing category and meets the duel threshold."""
    parsed = []
    for vote in votes:
        pick = valid_jev_category(vote, name_to_id)
        if not pick or vote is None or vote.get('noul') is None:
            return None
        if vote['noul'] < JEV_DUEL_MIN:
            return None
        parsed.append((pick, vote))
    if len(parsed) < JEV_VOTE_COUNT:
        return None
    names = {pick[1] for pick, _vote in parsed}
    if len(names) != 1:
        return None
    return parsed[0][1]


def run_jev_votes(
    features: dict,
    decision: dict,
    *,
    categories: list[dict],
    index: CatalogIndex | None,
    name_to_id: dict[str, str],
    id_to_category: dict[str, dict],
    api_key: str,
    post,
    budget: int,
    evidence_date: str,
) -> int:
    """Three independent finalist votes with human examples and written definitions."""
    finalists = [
        id_to_category[cid]
        for cid in decision.get('review_candidates') or []
        if cid in id_to_category
    ]
    if len(finalists) < 1 or budget < 2 * JEV_VOTE_COUNT:
        decision['reason'] = f"{decision['reason']}; round 3 votes skipped (budget or finalists)"
        return budget
    definitions = category_definitions(finalists)
    examples = []
    if index:
        examples = index.human_examples_for_categories(
            decision['name'], features, [c['id'] for c in finalists], k=JEV_FEW_SHOT,
        )
    allowed_ids = {c['id'] for c in finalists}
    choice_questions = jev_questions(finalists, instructions=JEV_DUEL_INSTRUCTIONS)
    base_state = jev_state(
        decision['name'], features, decision,
        readme_limit=JEV_ENRICHED_README_CHARS, examples=examples,
    )
    base_state['category_definitions'] = definitions
    if examples:
        base_state['human_examples'] = examples
    choice_jobs = []
    for vote_i in range(JEV_VOTE_COUNT):
        state = dict(base_state)
        state['vote'] = vote_i + 1
        choice_jobs.append((f'vote:{vote_i}', {
            'state': state,
            'model': JEV_MODEL,
            'questions': choice_questions,
        }))
    choice_replies = _run_jev_calls(choice_jobs, api_key=api_key, post=post)
    budget -= len(choice_jobs)

    noul_jobs = []
    picked: dict[int, str] = {}
    verdicts: list[dict | None] = [None] * JEV_VOTE_COUNT
    for vote_i in range(JEV_VOTE_COUNT):
        jev_name = parse_jev_choice(choice_replies.get(f'vote:{vote_i}'))
        if not jev_name:
            continue
        jev_id = name_to_id.get(jev_name)
        if jev_id is None or jev_id not in allowed_ids:
            verdicts[vote_i] = {'category_name': jev_name, 'noul': None, 'examples': examples}
            continue
        cat = id_to_category[jev_id]
        picked[vote_i] = jev_name
        state = jev_state(
            decision['name'], features, decision,
            readme_limit=JEV_ENRICHED_README_CHARS, examples=examples,
            chosen={'name': cat['name'], 'description': cat['description']},
        )
        state['vote'] = vote_i + 1
        state['category_definitions'] = definitions
        if examples:
            state['human_examples'] = examples
        noul_jobs.append((f'vote:{vote_i}', {
            'state': state,
            'model': JEV_MODEL,
            'questions': jev_confident_questions(cat['name'], cat['description']),
        }))
    noul_jobs = noul_jobs[: max(0, budget)]
    noul_replies = _run_jev_calls(noul_jobs, api_key=api_key, post=post)
    budget -= len(noul_jobs)
    sent_noul = {key for key, _payload in noul_jobs}
    for vote_i, jev_name in picked.items():
        key = f'vote:{vote_i}'
        noul = parse_jev_noul(noul_replies.get(key)) if key in sent_noul else None
        verdicts[vote_i] = {'category_name': jev_name, 'noul': noul, 'examples': examples}
    votes = verdicts
    accepted = agreed_jev_votes(votes, decision, name_to_id)
    if accepted:
        accept_jev_pick(
            decision,
            name_to_id[accepted['category_name']],
            accepted['category_name'],
            accepted['noul'],
            evidence_date=evidence_date,
            how=f'round 3: {JEV_VOTE_COUNT} Jev votes agreed',
        )
        return budget
    # Prefer a majority Jev category as the best available pick; otherwise the last valid vote.
    valid_votes = [vote for vote in votes if valid_jev_category(vote, name_to_id)]
    if valid_votes:
        counts = Counter(vote['category_name'] for vote in valid_votes)
        top_name, top_n = counts.most_common(1)[0]
        chosen = valid_votes[-1]
        if top_n >= 2:
            chosen = next(vote for vote in reversed(valid_votes) if vote['category_name'] == top_name)
        decision['jev_verdict'] = chosen
    labels = []
    for vote in votes:
        if not vote or not vote.get('category_name'):
            labels.append('n/a')
            continue
        noul = 'n/a' if vote.get('noul') is None else f"{vote['noul']:.2f}"
        labels.append(f"{vote['category_name']} {noul}")
    decision['reason'] = (
        f"{decision['reason']}; round 3 votes did not agree at threshold "
        f"({', '.join(labels)})"
    )
    return budget


def begin_round(index: CatalogIndex, name: str, features: dict, previous: dict | None, round_n: int) -> dict:
    decision = classify_repo(index, name, features)
    decision['classification_rounds'] = round_n
    prefix = f'round {round_n}'
    if previous and previous.get('reason'):
        decision['reason'] = f"{previous['reason']}; {prefix}: {decision['reason']}"
        if previous.get('jev_verdict'):
            decision['jev_verdict'] = previous['jev_verdict']
    else:
        decision['reason'] = f"{prefix}: {decision['reason']}"
    return decision


def mark_accepted(decision: dict, round_n: int) -> None:
    decision['classification_rounds'] = round_n
    decision['classification_confidence'] = 'high'
    if not decision.get('review_required'):
        decision['confidence'] = 'high'


def needs_rule_verify(decision: dict) -> bool:
    return bool(VERIFY_RULE_IDS.intersection(decision.get('applied_rules') or []))


def attach_review_candidates(decision: dict) -> None:
    """Drop a high-confidence rule pick back into the enrichment loop."""
    ranked = decision.get('ranked') or []
    if len(ranked) >= 2:
        decision['review_candidates'] = [ranked[0]['category'], ranked[1]['category']]
        decision['review_candidate_names'] = [ranked[0]['name'], ranked[1]['name']]
    decision['review_required'] = True
    decision['confidence'] = 'low'


def verify_rule_pick_with_jev(
    features: dict,
    decision: dict,
    *,
    id_to_category: dict[str, dict],
    api_key: str,
    post,
) -> bool:
    """One noul about the rule pick. Fail closed so a broad match cannot stay high."""
    cat = id_to_category.get(decision['category'])
    if not cat or not api_key:
        attach_review_candidates(decision)
        return False
    payload = {
        'state': jev_state(
            decision['name'], features, decision,
            readme_limit=0,
            chosen={'name': cat['name'], 'description': cat.get('description') or ''},
        ),
        'model': JEV_MODEL,
        'questions': jev_confident_questions(cat['name'], cat.get('description') or ''),
    }
    replies = _run_jev_calls([(decision['name'], payload)], api_key=api_key, post=post)
    noul = parse_jev_noul(replies.get(decision['name']))
    if noul is not None and noul >= JEV_RULE_VERIFY_MIN:
        decision['reason'] = f"{decision['reason']}; rule verify agreed (confident {noul:.2f})"
        return True
    if noul is None:
        decision['reason'] = f"{decision['reason']}; rule verify skipped (no Jev noul)"
    else:
        decision['reason'] = f"{decision['reason']}; rule verify rejected (confident {noul:.2f})"
    attach_review_candidates(decision)
    return False


def accept_or_verify_rule(
    decision: dict,
    features: dict,
    round_n: int,
    *,
    api_key: str,
    id_to_category: dict[str, dict],
    post,
) -> bool:
    """Accept a high-confidence pick, with a single Jev noul when a broad rule fired."""
    if decision.get('review_required'):
        return False
    if api_key and needs_rule_verify(decision):
        if not verify_rule_pick_with_jev(
            features, decision, id_to_category=id_to_category, api_key=api_key, post=post,
        ):
            return False
    mark_accepted(decision, round_n)
    return True


def classify_with_enrichment(
    index: CatalogIndex,
    row: dict,
    features: dict,
    *,
    categories: list[dict],
    api_key: str,
    evidence_date: str,
    request=None,
    token: str = '',
) -> tuple[dict, dict]:
    """Up to three enrichment rounds. Stop as soon as a gate accepts a pick."""
    name = row['name']
    name_to_id = {category['name']: category['id'] for category in categories}
    id_to_category = {category['id']: category for category in categories}
    post = request or request_jev
    used = features

    # Round 1: name + description.
    decision = begin_round(index, name, metadata_features(features), None, 1)
    if accept_or_verify_rule(
        decision, metadata_features(features), 1,
        api_key=api_key, id_to_category=id_to_category, post=post,
    ):
        return decision, used
    if api_key:
        apply_jev_second_pass(
            [(row, metadata_features(features), decision)],
            categories=categories,
            api_key=api_key,
            evidence_date=evidence_date,
            request=post,
            index=index,
            finalize=False,
            readme_limit=0,
            include_examples=False,
            how_prefix='round 1: ',
        )
        if not decision['review_required']:
            mark_accepted(decision, 1)
            return decision, used

    # Round 2: README excerpt, topics, language, homepage.
    if token:
        features = ensure_enriched_features(name, token, features, row)
    used = enriched_features(features)
    decision = begin_round(index, name, used, decision, 2)
    if accept_or_verify_rule(
        decision, used, 2,
        api_key=api_key, id_to_category=id_to_category, post=post,
    ):
        return decision, used
    if api_key:
        apply_jev_second_pass(
            [(row, used, decision)],
            categories=categories,
            api_key=api_key,
            evidence_date=evidence_date,
            request=post,
            index=index,
            finalize=False,
            readme_limit=JEV_ENRICHED_README_CHARS,
            include_examples=False,
            how_prefix='round 2: ',
        )
        if not decision['review_required']:
            mark_accepted(decision, 2)
            return decision, used

    # Round 3: finalist examples, written definitions, multiple Jev votes.
    decision['classification_rounds'] = 3
    if api_key:
        run_jev_votes(
            used,
            decision,
            categories=categories,
            index=index,
            name_to_id=name_to_id,
            id_to_category=id_to_category,
            api_key=api_key,
            post=post,
            budget=JEV_MAX_CALLS,
            evidence_date=evidence_date,
        )
        if not decision['review_required']:
            mark_accepted(decision, 3)
            return decision, used

    publish_best_available(
        decision,
        'all enrichment rounds exhausted; published at low confidence',
        verdict=decision.get('jev_verdict'),
        name_to_id=name_to_id,
    )
    decision['classification_rounds'] = 3
    decision['classification_confidence'] = 'low'
    return decision, used




def unsorted_rows(
    snapshot: dict, catalog: dict, *, reclassify_names: set[str] | None = None,
) -> list[dict]:
    classified = {repo['id'] for repo in catalog['repositories']}
    by_id = {repo['id']: repo for repo in catalog['repositories']}
    reclassify = {name.casefold() for name in (reclassify_names or [])}
    rows = []
    seen = set()
    for row in snapshot.get('repositories', []):
        category_id = row.get('category_id')
        name = row.get('name') or ''
        existing = by_id.get(row.get('id'))
        force = name.casefold() in reclassify
        if force and existing and (is_human_label(existing) or not existing.get('classification_source')):
            raise ValueError(f'refusing to reclassify human or Sol row {name}')
        if not force and category_id != stars.UNSORTED_ID and row.get('id') in classified:
            continue
        key = row.get('id') or name
        if key in seen:
            continue
        seen.add(key)
        rows.append(row)
    # Reclassify targets that are catalogued but missing from the live snapshot still run.
    snapshot_ids = {row.get('id') for row in snapshot.get('repositories', [])}
    for repo in catalog['repositories']:
        if repo['name'].casefold() not in reclassify:
            continue
        if repo['id'] in snapshot_ids or repo['id'] in seen:
            continue
        if is_human_label(repo) or not repo.get('classification_source'):
            raise ValueError(f"refusing to reclassify human or Sol row {repo['name']}")
        rows.append({
            'id': repo['id'],
            'name': repo['name'],
            'url': repo['url'],
            'description': repo.get('description') or '',
            'category_id': stars.UNSORTED_ID,
            'archived': bool(repo.get('archived')),
            'fork': bool(repo.get('fork')),
        })
        seen.add(repo['id'])
    rows.sort(key=lambda row: row['name'].casefold())
    return rows


def request_optional(url: str, token: str):
    try:
        return stars.request_json(url, token)
    except RuntimeError as error:
        if ' 404 ' in str(error) or str(error).endswith('404'):
            return None
        raise


def fetch_features(name: str, token: str, base: dict | None = None) -> dict:
    features = {
        'name': name,
        'description': (base or {}).get('description') or '',
        'language': '',
        'topics': [],
        'homepage': '',
        'readme': '',
        'readme_url': '',
        'archived': bool((base or {}).get('archived')),
        'fork': bool((base or {}).get('fork')),
        'id': (base or {}).get('id') or '',
        'url': (base or {}).get('url') or f'https://github.com/{name}',
    }
    if not token:
        return features
    data = request_optional(f'{stars.API}/repos/{name}', token)
    if data and data.get('private'):
        print(f'Skipping private repository {name}', file=sys.stderr)
        features['private'] = True
        features['description'] = ''
        features['readme'] = ''
        features['topics'] = []
        return features
    if data:
        features['name'] = data.get('full_name') or name
        features['id'] = data.get('node_id') or features['id']
        features['url'] = data.get('html_url') or features['url']
        features['description'] = data.get('description') or features['description']
        features['language'] = data.get('language') or ''
        features['topics'] = data.get('topics') or []
        features['homepage'] = data.get('homepage') or ''
        features['archived'] = bool(data.get('archived'))
        features['fork'] = bool(data.get('fork'))
    readme = request_optional(f'{stars.API}/repos/{name}/readme', token)
    if readme and readme.get('content'):
        features['readme'] = base64.b64decode(readme['content']).decode('utf-8', 'replace')
        features['readme_url'] = readme.get('html_url') or features['url']
    return features


def ensure_enriched_features(name: str, token: str, features: dict, base: dict | None = None) -> dict:
    """Fill README, topics, language and homepage from GitHub when a later round needs them."""
    out = dict(features)
    needs = (
        not (out.get('readme') or '').strip()
        or not out.get('topics')
        or not (out.get('language') or '').strip()
        or 'homepage' not in out
    )
    if not token or not needs:
        return out
    fetched = fetch_features(name, token, base)
    for key in ('description', 'language', 'topics', 'homepage', 'readme', 'readme_url', 'id', 'url', 'archived', 'fork', 'name'):
        value = fetched.get(key)
        if value not in (None, '', []):
            out[key] = value
    return out


def evidence_quote(features: dict) -> str:
    text = strip_markup(features.get('readme') or '')
    text = re.sub(r'\s+', ' ', text).strip()
    if text:
        sentence = re.split(r'(?<=[.!?])\s+', text, maxsplit=1)[0].strip()
        quote = sentence or text
        return quote[:400]
    description = (features.get('description') or '').strip()
    return description[:400] if description else 'Starred repository with no public description or README excerpt.'


def purpose_text(features: dict, decision: dict) -> str:
    description = re.sub(r'\s+', ' ', (features.get('description') or '').strip())
    if description:
        return description.split('. ', 1)[0].rstrip('.')[:240]
    return f"Auto-classified as {decision['category_name']}."


def keywords_for(features: dict) -> list[str]:
    seen = []
    for item in features.get('topics') or []:
        value = str(item).strip()
        if value and value not in seen:
            seen.append(value)
    language = (features.get('language') or '').strip()
    if language and language.casefold() not in {item.casefold() for item in seen}:
        seen.append(language)
    return seen[:16]


def catalog_record(row: dict, features: dict, decision: dict, *, source: str, evidence_date: str) -> dict:
    name = features.get('name') or row['name']
    record = {
        'id': features.get('id') or row.get('id') or f"{stars.UNSORTED_ID}:{name}",
        'name': name,
        'url': features.get('url') or row.get('url') or f'https://github.com/{name}',
        'description': features.get('description') or row.get('description') or '',
        'category': decision['category'],
        'purpose': purpose_text(features, decision),
        'keywords': keywords_for(features),
        'review_required': decision['review_required'],
        'evidence_quote': evidence_quote(features),
        'evidence_status': 'readme_read_excerpt' if features.get('readme') else 'description_only',
        'archived': bool(features.get('archived', row.get('archived'))),
        'fork': bool(features.get('fork', row.get('fork'))),
        'evidence_url': features.get('readme_url') or features.get('url') or f'https://github.com/{name}',
        'evidence_read_at': evidence_date,
        'classification_source': source,
    }
    if decision.get('classification_rounds'):
        record['classification_rounds'] = int(decision['classification_rounds'])
    low = (
        decision['review_required']
        or decision.get('confidence') == 'low'
        or decision.get('classification_confidence') == 'low'
    )
    if low:
        record['review_required'] = True
        record['classification_confidence'] = 'low'
        if decision.get('review_candidates'):
            record['review_candidates'] = decision['review_candidates']
    elif decision.get('classification_rounds') or decision.get('classification_confidence') == 'high':
        record['classification_confidence'] = 'high'
    return record


def insert_records(
    catalog: dict, records: list[dict], *, replace_ids: set[str] | None = None,
) -> tuple[dict, list[dict]]:
    ids = {category['id'] for category in catalog['categories']}
    by_id = {repo['id']: repo for repo in catalog['repositories']}
    by_name = {repo['name'].casefold(): repo for repo in catalog['repositories']}
    replace_ids = set(replace_ids or [])
    conflicts = []
    for record in records:
        if record['category'] not in ids:
            raise ValueError(f"refusing unknown category {record['category']} for {record['name']}")
        if record['category'] == stars.UNSORTED_ID:
            raise ValueError(f'refusing unsorted category for {record["name"]}')
        if record['id'] in by_id:
            existing = by_id[record['id']]
            if (
                record['id'] in replace_ids
                and not is_human_label(existing)
                and existing.get('classification_source')
            ):
                catalog['repositories'] = [
                    repo for repo in catalog['repositories'] if repo['id'] != record['id']
                ]
                by_id.pop(record['id'], None)
                if existing['name'].casefold() in by_name:
                    by_name.pop(existing['name'].casefold(), None)
            else:
                # Existing catalog labels always win, including human corrections.
                continue
        name_hit = by_name.get(record['name'].casefold())
        if name_hit:
            conflicts.append({
                'name': record['name'],
                'id': record['id'],
                'existing_id': name_hit['id'],
                'reason': (
                    f"{record['name']} is already catalogued as node {name_hit['id']}; "
                    'live star has a different id and needs a human'
                ),
            })
            continue
        catalog['repositories'].append(record)
        by_id[record['id']] = record
        by_name[record['name'].casefold()] = record
    catalog['repositories'].sort(key=lambda repo: repo['name'].casefold())
    stars.validate_catalog(catalog)
    return catalog, conflicts


def jev_cell(decision: dict) -> str:
    if decision.get('skipped'):
        return '—'
    if decision.get('jev') == 'decided':
        return 'decided'
    if decision.get('review_required') or decision.get('confidence') == 'low':
        return 'needs review'
    return '—'


def unsorted_notes(decisions: list[dict]) -> dict[str, list[str]]:
    notes = {}
    for decision in decisions:
        if decision.get('skipped') or not decision.get('review_required'):
            continue
        names = list(decision.get('review_candidate_names') or [])
        if names:
            notes[decision['name']] = names
    return notes


def render_pr_body(decisions: list[dict], *, source: str, conflicts: list[dict] | None = None) -> str:
    lines = [
        '## Classify unsorted GitHub stars',
        '',
        'Deterministic nearest-neighbour classifier against existing `catalog.json` rows and documented domain rules. Rows below the accept thresholds go through up to three enrichment rounds (name and description; then README excerpt, topics, language and homepage; then human examples, category definitions and three Jev votes) and stop as soon as a gate accepts a pick. No new category. The classify workflow squash-merges this rolling PR after validation. It does not turn on GitHub auto merge as a repository setting.',
        '',
        f'Classifier: `{CLASSIFIER_ID}`. Jev model: `{JEV_MODEL}`. Source run: {source}.',
        '',
        '| Repository | Category | Confidence | Rounds | Jev | Reason |',
        '| --- | --- | --- | --- | --- | --- |',
    ]
    for decision in decisions:
        if decision.get('skipped'):
            reason = decision['reason'].replace('|', '/')
            lines.append(f"| `{decision['name']}` | skipped | — | — | — | {reason} |")
            continue
        confidence = decision.get('classification_confidence') or decision['confidence']
        if decision['review_required'] or decision.get('confidence') == 'low':
            names = ' vs '.join(decision.get('review_candidate_names') or [])
            confidence = 'low · needs review'
            if names:
                confidence += f' ({names})'
        rounds = decision.get('classification_rounds') or '—'
        reason = decision['reason'].replace('|', '/')
        category = decision['category_name'] or '—'
        lines.append(
            f"| `{decision['name']}` | {category} | {confidence} | {rounds} | {jev_cell(decision)} | {reason} |"
        )
    decided = [row for row in decisions if row.get('jev') == 'decided']
    needs_review = [row for row in decisions if row.get('review_required') and not row.get('skipped')]
    lines.extend([
        '',
        'Each below-threshold row can use up to three enrichment rounds before a pick is published. Jev auto-accepts on classifier agreement (`confident >= 0.65`) or a high override (`>= 0.8`); otherwise a top-2 finalists duel runs (`>= 0.7`). Round 3 accepts only when three Jev votes agree on an existing category and each meets the duel threshold. High-confidence `mobile-sim` and `generic-agent-skills` rule picks get one extra Jev noul before they stay high. If every round fails, the best available existing category is still published (Jev duel winner if Jev answered, otherwise the classifier top-1) and tagged `classification_confidence: low` for later review. `classification_rounds` records how far the loop ran. Human labels always win over automatic picks. No new category is created. Jev is called only for new or explicitly reclassified unsorted rows; identical successful requests are cached so a later re-run does not repeat them.',
        '',
        '## Enrichment loop',
        '',
        'Below-threshold `star-catalog-nn-v2` rows, plus high-confidence picks from the broad `mobile-sim` and `generic-agent-skills` rules, are sent to TypeSafe System One. Jev cannot create a category. A missing `TYPESAFE_API_KEY` or API error still publishes the best available pick at low confidence after the classifier enrichment rounds.',
        '',
        f'- Jev decided (review cleared): {len(decided)}',
        f'- Published with low confidence (needs review): {len(needs_review)}',
        '',
        '| Repository | Jev | Rounds | Final category |',
        '| --- | --- | --- | --- |',
    ])
    for decision in decisions:
        if decision.get('skipped') or not (decision.get('jev') or decision.get('review_required')):
            continue
        final = decision.get('category_name') or '—'
        lines.append(
            f"| `{decision['name']}` | {jev_cell(decision)} | {decision.get('classification_rounds') or '—'} | {final} |"
        )
    if not decided and not needs_review:
        lines.append('| — | — | — | no low-confidence rows |')
    if needs_review:
        lines.extend([
            '',
            '## Low-confidence rows',
            '',
            'These rows are published in an existing category and tagged `classification_confidence: low` so they can be corrected later. They are not left unsorted.',
            '',
            '| Repository | Category | Rounds | Candidates |',
            '| --- | --- | --- | --- |',
        ])
        for decision in needs_review:
            names = ' vs '.join(decision.get('review_candidate_names') or [])
            lines.append(
                f"| `{decision['name']}` | {decision.get('category_name') or '—'} | {decision.get('classification_rounds') or '—'} | {names or '—'} |"
            )
    lines.extend([
        '',
        '## Loop',
        '',
        '1. `sync-github-stars.yml` exports unknown live stars to `docs/stars/unsorted.md`.',
        '2. This workflow runs after that sync (and when `unsorted.md` changes on `main`).',
        '3. It updates `catalog.json`, regenerates the pages, runs `--check`, and refreshes this rolling PR on `auto/classify-stars`. Every public star is written into exactly one existing category.',
        '4. After a path/SHA guard and another `--check` on that exact head, the workflow squash-merges this PR with `--match-head-commit`.',
        '5. If `unsorted.md` has no repository rows, the job exits without opening a PR.',
        '',
    ])
    if conflicts:
        lines.extend([
            '## Name conflicts',
            '',
            'These live stars reuse a catalogued `owner/repo` with a new GitHub node id. They stay in `docs/stars/unsorted.md` until a human decides, because the node id does not match the existing catalog row. Human labels are not overwritten.',
            '',
        ])
        for conflict in conflicts:
            lines.append(f"- `{conflict['name']}` live `{conflict['id']}` vs catalog `{conflict['existing_id']}`")
        lines.append('')
    return '\n'.join(lines) + '\n'


def classification_source() -> str:
    server = os.environ.get('GITHUB_SERVER_URL', 'https://github.com').rstrip('/')
    repository = os.environ.get('GITHUB_REPOSITORY', 'ardjo-s/ardjo-s')
    run_id = os.environ.get('GITHUB_RUN_ID')
    if run_id:
        return f'{server}/{repository}/actions/runs/{run_id}'
    return CLASSIFIER_ID


def write_catalog(path: Path, catalog: dict) -> None:
    path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def classify_unsorted(
    catalog: dict,
    snapshot: dict,
    *,
    features_by_name: dict[str, dict] | None = None,
    token: str = '',
    hold_out: set[str] | None = None,
    typesafe_api_key: str | None = None,
    jev_request=None,
    jev_cache_path: Path | None = None,
    reclassify_names: set[str] | None = None,
    index: CatalogIndex | None = None,
) -> tuple[list[dict], list[dict]]:
    rows = unsorted_rows(snapshot, catalog, reclassify_names=reclassify_names)
    if not rows:
        return [], []
    held = set(hold_out or [])
    held.update(row['name'] for row in rows)
    held.update(row['id'] for row in rows if row.get('id'))
    if index is not None and any(
        repo['name'] in held or repo['id'] in held
        for repos in index.members.values()
        for repo in repos
    ):
        index = None
    if index is None:
        index = CatalogIndex(catalog, hold_out=held)
    source = classification_source()
    evidence_date = os.environ.get('EVIDENCE_DATE') or dt.date.today().isoformat()
    api_key = typesafe_api_key if typesafe_api_key is not None else (os.environ.get('TYPESAFE_API_KEY') or '')
    post = jev_request or request_jev
    if jev_cache_path is not None:
        post = JevResponseCache(jev_cache_path, post)

    def classify_one(row: dict) -> tuple[dict, tuple[dict, dict, dict] | None]:
        name = row['name']
        features = (features_by_name or {}).get(name)
        if features is None:
            # Round 1 can start from the snapshot; GitHub enrichment happens in round 2.
            features = fetch_features(name, '', row)
            if token and not (features.get('description') or ''):
                features = fetch_features(name, token, row)
        else:
            merged = fetch_features(name, '', row)
            merged.update({key: value for key, value in features.items() if value not in (None, '', [])})
            if not merged.get('description'):
                merged['description'] = row.get('description') or ''
            features = merged
        if features.get('private'):
            return {
                'name': name,
                'category': '',
                'category_name': '',
                'score': 0.0,
                'gap': 0.0,
                'confidence': 'low',
                'review_required': True,
                'review_candidates': [],
                'review_candidate_names': [],
                'reason': 'repository is private; not written to the public catalog',
                'skipped': True,
            }, None
        decision, used_features = classify_with_enrichment(
            index,
            row,
            features,
            categories=catalog['categories'],
            api_key=api_key,
            evidence_date=evidence_date,
            request=post,
            token=token if not features_by_name else '',
        )
        if decision['category'] not in index.categories:
            raise ValueError(f"classifier invented category {decision['category']}")
        return decision, (row, used_features, decision)

    try:
        if len(rows) > 1:
            with ThreadPoolExecutor(max_workers=min(4, len(rows))) as pool:
                outcomes = list(pool.map(classify_one, rows))
        else:
            outcomes = [classify_one(row) for row in rows]
    finally:
        if token:
            stars._close_http_connections()

    decisions = []
    classified: list[tuple[dict, dict, dict]] = []
    for decision, item in outcomes:
        decisions.append(decision)
        if item is not None:
            classified.append(item)
    records = []
    for row, features, decision in classified:
        if decision['category'] not in index.categories:
            raise ValueError(f"classifier invented category {decision['category']}")
        records.append(catalog_record(
            row,
            features,
            decision,
            source=decision.get('classification_source') or source,
            evidence_date=evidence_date,
        ))
    return decisions, records


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--catalog', type=Path, default=Path('docs/stars/catalog.json'))
    parser.add_argument('--output-dir', type=Path, default=Path('docs/stars'))
    parser.add_argument('--readme', type=Path, default=Path('README.md'))
    parser.add_argument('--features-json', type=Path, help='Offline repo features keyed by owner/name')
    parser.add_argument('--pr-body', type=Path, help='Write the rolling PR markdown table')
    parser.add_argument('--apply', action='store_true', help='Write catalog.json and regenerate the export')
    parser.add_argument('--offline', action='store_true', help='Do not call the GitHub API')
    parser.add_argument(
        '--cache',
        type=Path,
        default=DEFAULT_JEV_CACHE,
        help='JSON cache for identical Jev requests (never stores the API key)',
    )
    parser.add_argument(
        '--no-cache',
        action='store_true',
        help='Do not read or write the Jev response cache',
    )
    parser.add_argument(
        '--reclassify',
        action='append',
        default=[],
        help='Re-run the enrichment loop on an existing automatic catalog row (repeatable)',
    )
    args = parser.parse_args()
    catalog = json.loads(args.catalog.read_text(encoding='utf-8'))
    snapshot = json.loads((args.output_dir / 'stars.json').read_text(encoding='utf-8'))
    reclassify_names = {name.strip() for name in args.reclassify if name.strip()}
    rows = unsorted_rows(snapshot, catalog, reclassify_names=reclassify_names)
    if not rows:
        print('No unsorted public stars.')
        if args.pr_body:
            args.pr_body.write_text('No unsorted public stars.\n', encoding='utf-8')
        return 0
    features_by_name = {}
    if args.features_json:
        features_by_name = json.loads(args.features_json.read_text(encoding='utf-8'))
    token = ''
    if not args.offline:
        token = os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN') or ''
        if not token and not features_by_name:
            parser.error('GH_TOKEN or GITHUB_TOKEN is required unless --offline / --features-json is used')
    replace_ids = set()
    if reclassify_names:
        for repo in catalog['repositories']:
            if repo['name'] in reclassify_names:
                replace_ids.add(repo['id'])
    decisions, records = classify_unsorted(
        catalog,
        snapshot,
        features_by_name=features_by_name,
        token=token,
        typesafe_api_key=os.environ.get('TYPESAFE_API_KEY') or '',
        jev_cache_path=None if args.no_cache else args.cache,
        reclassify_names=reclassify_names,
    )
    for decision in decisions:
        if decision.get('skipped'):
            print(f"{decision['name']}: skipped — {decision['reason']}")
            continue
        flag = ' review' if decision['review_required'] else ''
        rounds = decision.get('classification_rounds')
        round_txt = f', {rounds} round{"s" if rounds != 1 else ""}' if rounds else ''
        print(
            f"{decision['name']}: {decision['category_name']} "
            f"({decision['confidence']}{flag}{round_txt}) — {decision['reason']}"
        )
    if not args.apply:
        body = render_pr_body(decisions, source=classification_source())
        if args.pr_body:
            args.pr_body.write_text(body, encoding='utf-8')
        return 0
    _, conflicts = insert_records(catalog, records, replace_ids=replace_ids)
    body = render_pr_body(decisions, source=classification_source(), conflicts=conflicts)
    if args.pr_body:
        args.pr_body.write_text(body, encoding='utf-8')
    write_catalog(args.catalog, catalog)
    live = stars.snapshot_stars(catalog, json.loads((args.output_dir / 'stars.json').read_text(encoding='utf-8')))
    stars.export(
        live,
        catalog,
        args.output_dir,
        args.readme,
        unsorted_notes=unsorted_notes(decisions),
    )
    return 0


if __name__ == '__main__':
    sys.exit(main())
