"""Rebuild Studio's compact ligature font from the existing local font only.

Build-only: fonttools==4.60.1 brotli==1.1.0 (not needed by the server).
Keep every named icon referenced by a template, stylesheet or JS literal,
including those in conditional expressions and dynamic menu definitions.
"""
import argparse
from io import BytesIO
from pathlib import Path
import re
from fontTools import subset
from fontTools.ttLib import TTFont

BASE = Path(__file__).resolve().parents[1] / 'frontend'
ORIGINAL = BASE / 'fonts/MaterialSymbolsRounded.woff2'
OUTPUT = BASE / 'fonts/StudioSymbols.woff2'


def build():
    tokens = set()
    for folder, pattern in [('html', '*.html'), ('js', '*.js'), ('css', '*.css')]:
        for path in (BASE / folder).rglob(pattern):
            if 'vendor' not in path.parts and path.name != 'utilities.css':
                tokens.update(re.findall(r'[a-z0-9_]+', path.read_text(encoding='utf-8')))
    font = TTFont(ORIGINAL, recalcTimestamp=False)
    chars = {v: chr(k) for k, v in font.getBestCmap().items() if k < 128}
    used = set()
    for lookup in font['GSUB'].table.LookupList.Lookup:
        for part in lookup.SubTable:
            table = getattr(part, 'ExtSubTable', part)
            if not hasattr(table, 'ligatures'):
                continue
            for start, variants in list(table.ligatures.items()):
                keep = []
                for candidate in variants:
                    name = ''.join(chars.get(g, '?') for g in [start, *candidate.Component])
                    if name in tokens:
                        used.add(name)
                        keep.append(candidate)
                if keep:
                    table.ligatures[start] = keep
                else:
                    del table.ligatures[start]
    if not {'search', 'folder_open', 'close', 'auto_awesome', 'swords'} <= used:
        raise ValueError('Unexpected source font or missing essential icons')
    options = subset.Options()
    options.name_IDs = ['*']
    options.glyph_names = True
    subsetter = subset.Subsetter(options)
    subsetter.populate(text=' '.join(sorted(used)))
    subsetter.subset(font)
    buf = BytesIO()
    font.save(buf)
    print(f'{len(used)} icon names, {len(font.getGlyphOrder())} glyphs, {len(buf.getvalue())} bytes')
    return buf.getvalue()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    data = build()
    if parser.parse_args().check:
        if OUTPUT.read_bytes() != data:
            raise SystemExit('Refresh StudioSymbols.woff2 with tools/studio_icons.py')
    else:
        OUTPUT.write_bytes(data)
