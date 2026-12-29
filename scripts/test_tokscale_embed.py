"""Regression check: an upstream failure must never replace last-good cards."""
from contextlib import redirect_stdout
from io import StringIO
from datetime import date, datetime, timedelta, timezone
import re
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "refresh", Path(__file__).with_name("refresh-tokscale-embed.py")
)
refresh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(refresh)
SVG = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 680 482"><text>@ardjo-s</text><!--'
       + b'x'*1000 + b'--><g data-contribution-grid="3d"></g><line x1="1"/></svg>')


def calendar():
    today = datetime.now(timezone.utc).date()
    days = [today-timedelta(days=i) for i in reversed(range(366))]
    return ''.join(f'<button aria-label="{d:%b} {d.day}, {d.year}: {i:,} tokens" '
                   f'data-contribution-date="{d}"></button>' for i, d in enumerate(days)).encode()


class RefreshTest(unittest.TestCase):
    def test_windows(self):
        def slot(hour):
            return refresh.window(datetime(2026, 12, 29, hour, tzinfo=timezone.utc))
        self.assertEqual(slot(0), '2026-12-28-1')
        self.assertEqual(slot(5), slot(0))
        self.assertEqual(slot(6), slot(17))
        self.assertNotEqual(slot(6), slot(5))
        self.assertNotEqual(slot(17), slot(18))
        self.assertEqual(slot(18), slot(23))

    def test_one_scale_even_for_early_peak(self):
        days = [(date(2026, 1, i+1), n) for i, n in enumerate((200, 100, 1, 0))]
        for mode in refresh.THEMES:
            svg = refresh.grid(days, mode)
            heights = [float(x) for x in re.findall(r'L0 4.73v([.0-9]+)', svg)]
            self.assertEqual(len(heights), 3)
            self.assertAlmostEqual(heights[0], heights[1]*2)
            self.assertAlmostEqual(heights[0], heights[2]*200)
            self.assertLessEqual(heights[0], 104+4*4.95-78)

    def test_publish_only_after_both_cards_validate(self):
        html = calendar()
        for failure in ("network", "html", "empty", "partial", "metadata", None):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                destination = Path(directory)
                for theme in refresh.THEMES:
                    (destination / f"{theme}.svg").write_bytes(b"previous")

                def download(args, **kwargs):
                    dark = args[-1].endswith("dark")
                    if dark and failure == "network":
                        raise subprocess.CalledProcessError(22, args)
                    data = SVG
                    if args[-1] == refresh.PROFILE:
                        data = html[:500] if failure == 'partial' else html
                    if dark and failure == 'metadata':
                        data = SVG.replace(b'</svg>', b'<text>stale</text></svg>')
                    if dark and failure == "html":
                        data = b"<html>Service unavailable</html>"
                    if dark and failure == "empty":
                        data = b'<svg xmlns="http://www.w3.org/2000/svg"/>'
                    Path(args[args.index("--output") + 1]).write_bytes(data)

                with patch.object(refresh.subprocess, "run", side_effect=download) as run:
                    if failure:
                        with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                            refresh.refresh(destination)
                        for theme in refresh.THEMES:
                            self.assertEqual((destination / f'{theme}.svg').read_bytes(), b'previous')
                    else:
                        refresh.refresh(destination, scheduled=True)
                        self.assertEqual(run.call_count, 3)
                        cards = [(destination / f'{theme}.svg').read_text() for theme in refresh.THEMES]
                        self.assertNotEqual(*cards)
                        for card in cards:
                            self.assertIn('data-scale="linear"', card)
                            self.assertEqual(card.count('data-day='), 366)
                        refresh.refresh(destination, scheduled=True)
                        self.assertEqual(run.call_count, 3)
                        refresh.refresh(destination, scheduled=True, force=True)
                        self.assertEqual(run.call_count, 6)
                        # Kody inspects production logs. Capture the test marker so
                        # fixtures cannot accidentally satisfy its evidence check.
                        marker = 'Validated and refreshed both Tokscale cards.'
                        for force in ('true', 'false'):
                            out = StringIO()
                            with patch.object(refresh.sys, 'argv', ['script', '--scheduled']), \
                                    patch.dict(refresh.os.environ, {'FORCE_REFRESH': force}), \
                                    redirect_stdout(out):
                                refresh.main(destination)
                            self.assertEqual(out.getvalue().splitlines().count(marker), 1)
                        self.assertEqual(run.call_count, 9)
                        dark = destination / 'dark.svg'
                        dark.write_text(dark.read_text().replace('data-day=', 'missing=', 1))
                        out = StringIO()
                        with patch.object(refresh.sys, 'argv', ['script', '--scheduled']), \
                                patch.dict(refresh.os.environ, {'FORCE_REFRESH': 'false'}), \
                                redirect_stdout(out), self.assertRaises(ValueError):
                            refresh.main(destination)
                        self.assertNotIn(marker, out.getvalue())


if __name__ == "__main__":
    unittest.main()
