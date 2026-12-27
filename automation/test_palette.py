"""The shared reading theme must survive every normal site rebuild."""
from pathlib import Path
import re
import unittest

from automation.product import decorate, PALETTES, FIXED_CHART_PAGES

ROOT = Path(__file__).resolve().parents[1]
BASE = '<html><head><title>测试</title></head><body><main>本文</main></body></html>'


def luminance(hex_color):
    if len(hex_color) == 4:
        hex_color = "#" + "".join(c * 2 for c in hex_color[1:])
    channels = [int(hex_color[i:i+2], 16) / 255 for i in (1, 3, 5)]
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055)**2.4 for v in channels]
    return sum(v * weight for v, weight in zip(linear, (0.2126, 0.7152, 0.0722)))


class PaletteTests(unittest.TestCase):
    def test_themed_shell_rebuilds_without_duplicates(self):
        for path in ('index.html', 'jobs.html', 'archive.html', 'reports/2026-12-27.html',
                     'search.html', 'sources.html', 'reading.html'):
            with self.subTest(path=path):
                source = BASE.replace('<main>', '<main class="home-main">') if path == 'index.html' else BASE
                html = decorate(source, path)
                prefix = '../' if path.startswith('reports/') else ''
                self.assertIn(f'href="{prefix}assets/palette.css?v=', html)
                self.assertIn(f'src="{prefix}assets/palette.js?v=', html)
                self.assertEqual(html.count('class="site-palette"'), 1)
                for key, _ in PALETTES:
                    self.assertEqual(html.count(f'data-palette="{key}"'), 1)
                self.assertEqual(decorate(html, path), html)

    def test_chart_pages_keep_semantic_palette(self):
        for path in FIXED_CHART_PAGES:
            html = decorate(BASE, path)
            self.assertNotIn('assets/palette.', html)
            self.assertNotIn('class="site-palette"', html)

    def test_reading_and_action_text_contrast(self):
        css = (ROOT / 'assets/palette.css').read_text()
        palettes = re.findall(r'html\[data-wenbo-theme[^\]]*\]\s*\{([^}]+)\}', css)
        self.assertEqual(len(palettes), 2 * len(PALETTES))
        for declaration in palettes:
            colors = dict(re.findall(r'--theme-([\w-]+):\s*(#[0-9a-f]{6}|#[0-9a-f]{3})(?=;)', declaration))
            for foreground, background in (
                ('text','bg'), ('text','card'), ('text','tint'),
                ('muted','bg'), ('muted','card'), ('accent','bg'), ('accent','card'),
                ('on-action','action'), ('on-action','hover'),
            ):
                light, dark = sorted((luminance(colors[foreground]), luminance(colors[background])), reverse=True)
                self.assertGreaterEqual((light + .05)/(dark + .05), 4.5, (foreground,background,colors))
