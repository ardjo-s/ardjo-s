#!/usr/bin/env python3
"""Render both profile cards from a single validated snapshot of daily token counts."""
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from math import sqrt
from pathlib import Path
import os
import re
import sys
import subprocess
import tempfile
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
THEMES = ('light', 'dark')
PROFILE = 'https://tokscale.ai/u/ardjo-s'
SVG = '{http://www.w3.org/2000/svg}'


class Calendar(HTMLParser):
    def __init__(self):
        super().__init__()
        self.days = {}

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag != 'button' or 'data-contribution-date' not in fields:
            return
        day = date.fromisoformat(fields['data-contribution-date'])
        match = re.fullmatch(r'(.+): ([0-9,]+) tokens?', fields.get('aria-label', ''))
        if not match or day in self.days or match[1] != f'{day:%b} {day.day}, {day.year}':
            raise ValueError('Unexpected Tokscale calendar cell')
        self.days[day] = int(match[2].replace(',', ''))


def parse_calendar(html, today):
    parser = Calendar()
    parser.feed(html)
    parser.close()
    days = sorted(parser.days.items())
    if not 365 <= len(days) <= 367 or (days[-1][0] - days[0][0]).days != len(days)-1:
        raise ValueError('Incomplete Tokscale calendar')
    if not 0 <= (today - days[-1][0]).days <= 1 or not any(n for _, n in days):
        raise ValueError('Stale or empty Tokscale calendar')
    return days


def validate_svg(path):
    data = path.read_bytes()
    root = ET.fromstring(data)
    if root.tag != SVG + 'svg' or root.get('viewBox') != '0 0 680 482':
        raise ValueError('Unexpected Tokscale layout')
    labels = [el.text for el in root.iter(SVG + 'text')]
    if len(data) < 1000 or not labels or labels[0] != '@ardjo-s':
        raise ValueError('Incomplete Tokscale card')
    return data, labels


def color(theme, ratio, shade):
    if not ratio:
        return '#e8ecf1' if theme == 'light' else '#252f40'
    lo, hi = ((48, 122, 216), (132, 222, 255)) if theme == 'dark' else ((112, 175, 249), (9, 67, 166))
    return '#' + ''.join(f'{round((a + (b-a)*sqrt(ratio))*shade):02x}' for a, b in zip(lo, hi))


def grid(days, theme):
    # The tilt and the color do not change height. A single global scale also
    # keeps an early peak below the header as the rolling calendar advances.
    offset = (days[0][0].weekday()+1) % 7
    peak = max(n for _, n in days)
    points = []
    for i, (day, count) in enumerate(days):
        week, weekday = divmod(i+offset, 7)
        x = 97 + (week-weekday)*10
        y = 104 + (week+weekday)*4.95
        points.append((day, x, y, count/peak))
    scale = min(190, min((y-78)/ratio for _, _, y, ratio in points if ratio))
    parts = ['<g data-contribution-grid="3d" data-scale="linear" stroke-linejoin="round">']
    for day, x, y, ratio in points:
        height = scale*ratio
        h = f'{height:.9f}'.rstrip('0').rstrip('.')
        parts.append(f'<g data-day="{day}" transform="translate({x} {y-height:.9f})">')
        if ratio:
            parts.append(f'<path fill="{color(theme,ratio,.78)}" d="M-9.55 0L0 4.73v{h}l-9.55 -4.73Z"/>')
            parts.append(f'<path fill="{color(theme,ratio,.54)}" d="M0 4.73L9.55 0v{h}l-9.55 4.73Z"/>')
        parts.append(f'<path fill="{color(theme,ratio,1)}" d="M0 -4.73L9.55 0 0 4.73 -9.55 0Z"/></g>')
    return '\n'.join(parts) + '\n</g>'


def render(template, days, theme):
    source = template.decode('utf-8')
    start = source.index('<g data-contribution-grid="3d"')
    end = source.index('<line ', start)
    output = (source[:start] + grid(days, theme) + '\n  ' + source[end:]).encode()
    root = ET.fromstring(output)
    if len(root.findall('.//*[@data-day]')) != len(days):
        raise ValueError('Incomplete render')
    return output


def download(url, path):
    subprocess.run([
        'curl', '--fail', '--silent', '--show-error', '--location',
        '--connect-timeout', '15', '--max-time', '90',
        '--retry', '3', '--retry-all-errors', '--retry-delay', '5',
        '--output', str(path), url,
    ], check=True)


def window(now):
    # UTC slots: midnight belongs to the preceding evening.
    shifted = now - timedelta(hours=6)
    return f'{shifted.date()}-{shifted.hour // 12}'


def refresh(destination=ROOT / 'assets' / 'tokscale', scheduled=False, force=False):
    now = datetime.now(timezone.utc)
    marker = f'data-refresh-slot="{window(now)}"'.encode()
    paths = [destination / f'{theme}.svg' for theme in THEMES]
    if scheduled and not force and all(p.exists() and marker in p.read_bytes() for p in paths):
        print(f'Both linear cards already published for {window(now)}.')
        return
    with tempfile.TemporaryDirectory() as temporary:
        page = Path(temporary) / 'profile.html'
        download(PROFILE, page)
        days = parse_calendar(page.read_text(encoding='utf-8'), now.date())
        images = {}
        previous_labels = None
        for theme in THEMES:
            path = Path(temporary) / f'{theme}.svg'
            download('https://tokscale.ai/api/embed/ardjo-s/svg'
                     f'?view=3d&compact=1&theme={theme}', path)
            template, labels = validate_svg(path)
            if previous_labels is not None and labels != previous_labels:
                raise ValueError('Theme metadata out of sync')
            previous_labels = labels
            images[theme] = render(template, days, theme).replace(b'<svg ', b'<svg ' + marker + b' ', 1)
        destination.mkdir(parents=True, exist_ok=True)
        for theme, data in images.items():
            (destination / f'{theme}.svg').write_bytes(data)
        print(f'Validated both linear cards: {len(days)} days to {days[-1][0]}, '
              f'{sum(n for _, n in days)} tokens, peak {max(n for _, n in days)}.')


def validate_pair(destination):
    # An already-published slot skips downloads, not the postcondition check.
    signatures = []
    for theme in THEMES:
        data, labels = validate_svg(destination / f'{theme}.svg')
        root = ET.fromstring(data)
        chart = root.find(f"{SVG}g[@data-scale='linear']")
        if chart is None or not root.get('data-refresh-slot'):
            raise ValueError('Missing linear Tokscale grid or refresh slot')
        days = chart.findall(f'{SVG}g[@data-day]')
        if not 365 <= len(days) <= 367 or len({d.get('data-day') for d in days}) != len(days):
            raise ValueError('Incomplete daily grid')
        geometry = [(d.get('data-day'), d.get('transform'), [p.get('d') for p in d]) for d in days]
        signatures.append((root.get('data-refresh-slot'), labels, geometry))
    if signatures[0] != signatures[1]:
        raise ValueError('Published Tokscale cards disagree')


def main(destination=ROOT / 'assets' / 'tokscale'):
    refresh(destination, scheduled='--scheduled' in sys.argv, force=os.environ.get('FORCE_REFRESH') == 'true')
    validate_pair(destination)
    # Stable log contract consumed by the Kody collector. Never emit from fixtures.
    print('Validated and refreshed both Tokscale cards.')


if __name__ == '__main__':
    main()
