"""How big the letters on a scan really are.

A scanned page is a picture. When someone replaces a word on it, the new text
has to come out the same size as the words around it, or the edit is obvious
at a glance. Two sources of a size exist, and neither can be trusted:

* a box dragged over a picture-only scan carries no size at all;
* the invisible text Tesseract lays over an OCR'd page has a font size worked
  out from its line boxes, and measured against real scans it is about 10% small
  for sans-serif type and wildly wrong for serif and typewriter type (a 24 pt
  serif line comes back as 9 pt, because Tesseract splits the line into pieces
  with different sizes).

So the size is read off the ink. For each line: the baseline is where most
letter columns stop, and the top of the tall letters (capitals, digits, b d f
h k l t) is near the top of the highest columns. Their distance is the height
of the tall letters on paper. The replacement font's tall letters are measured
the same way, once, by drawing them through the same code that writes edits
(insert_htmlbox) and reading them back with this same function. The point size
is then the one that makes the two heights equal, and because both heights
come from one measurement, its systematic error cancels.

Lines that come out within a few percent of each other are given one shared
size, rounded to half a point, so a paragraph that was printed in one size is
edited in one size instead of 11, 11.5 and 12 by measurement noise.

Pure PyMuPDF: the desktop build carries no numpy.
"""
from __future__ import annotations

import functools
import html
from collections import Counter
from dataclasses import dataclass

import pymupdf as fitz

# Rendering scale for measurement. KADOMA's OCR rasters pages at 200 DPI, which
# is 2.78 times PDF points; a little above that keeps one source pixel at least
# one measuring pixel without making a full page expensive.
SCALE = 3.0
MIN_SIZE, MAX_SIZE = 4.0, 96.0
# Lines within this fraction of each other are taken to be one printed size.
# Measurement noise is about 1.5% after sub-pixel edges; adjacent printed sizes
# (10 and 11 pt, a 12 pt heading over 11 pt body) are 8% or more apart.
CLUSTER = .045
# Letters that rise above the x-height in Latin type. A line with none of them
# ("summer is warm") shows only the x-height, and is sized from that instead.
TALL = set('ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789bdfhklt?!%&$#@/\\|()[]{}ÀÁÂÃÄÅÈÉÊËÌÍÎÏÒÓÔÕÖÙÚÛÜÑÇ')


@dataclass
class Ink:
    """The letters inside one box, in PDF points (unrotated page space)."""
    top: float       # top of the tall letters (or of the only level, see `single`)
    baseline: float  # where the letters stand
    left: float
    right: float
    # True when the line shows one letter height only: either every letter is
    # tall ("4,815.00", "INVOICE") or none is ("summer"). The ink alone
    # cannot tell which; the words, when known, can.
    single: bool = False

    @property
    def height(self) -> float:
        return self.baseline - self.top


def _gray(page: fitz.Page, clip: fitz.Rect, scale: float = SCALE) -> fitz.Pixmap:
    return page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, colorspace=fitz.csGRAY,
                           alpha=False, annots=False)


def measure_pixmap(pix: fitz.Pixmap, origin: fitz.Point, scale: float = SCALE) -> Ink | None:
    """Read the tall-letter height out of a grayscale picture of one line.

    `origin` is the PDF point of the picture's top-left pixel, so the answer
    comes back in page coordinates.
    """
    w, h, data = pix.width, pix.height, pix.samples
    if w < 4 or h < 4:
        return None
    # Paper and ink from the picture itself: a yellowed page or a grey
    # photocopy shifts both, and a fixed threshold would read toner speckle as
    # letters on one and lose thin strokes on the other.
    # Every pixel, counted in C: sampling would miss the ink of a short number
    # in a wide box, where letters are a fraction of a percent of the picture.
    counts = Counter(data)
    total = len(data)

    def value_at(seen_needed: float) -> int:
        seen = 0
        for value in range(256):
            seen += counts.get(value, 0)
            if seen >= seen_needed:
                return value
        return 255
    paper = value_at(.70 * total)
    # Ink is the darkest few dozen pixels, not the darkest percent: in a sparse
    # box a percentile lands on paper and the letters vanish.
    dark = value_at(max(12, .002 * total))
    if paper - dark < 60:
        return None  # no ink worth the name: blank paper or a flat photo
    threshold = (dark + paper) // 2
    # One byte per pixel, 1 for ink and 0 for paper, made by bytes.translate so
    # the per-pixel work runs in C: counting a row and finding a column's first
    # and last ink pixel are then single calls, and a full page of OCR lines is
    # measured in tens of milliseconds rather than seconds.
    binary = data.translate(bytes(1 if v < threshold else 0 for v in range(256)))
    inked = [binary.count(1, y * w, (y + 1) * w) for y in range(h)]
    floor = max(1, max(inked) // 40)
    bands, start = [], None
    for y, count in enumerate(inked + [0]):
        if count >= floor and start is None:
            start = y
        elif count < floor and start is not None:
            bands.append((start, y))
            start = None
    if not bands:
        return None
    # The line itself, not a sliver of the line above or below that the box
    # happened to catch. Bands split by a hairline gap (the dot of an i, the
    # bar of a t) are joined first, then the one with the most ink is kept.
    merged = [list(bands[0])]
    for a, b in bands[1:]:
        if a - merged[-1][1] <= max(2, (merged[-1][1] - merged[-1][0]) // 6):
            merged[-1][1] = b
        else:
            merged.append([a, b])
    y0, y1 = max(merged, key=lambda band: sum(inked[band[0]:band[1]]))
    span = max(1, paper - dark)

    def coverage(value: int) -> float:
        """How much of a pixel the ink covers, 0..1, from its grey level."""
        return min(1.0, max(0.0, (paper - value) / span))

    # Per column: the first and last inked row, refined to a fraction of a
    # pixel by how dark the neighbouring edge pixel is. A whole-pixel edge is
    # +-1 px on a 22 px capital, which is +-4.5%; the grey level recovers most.
    tops, bottoms, lefts = [], [], []
    for x in range(w):
        column = binary[x + y0 * w:x + y1 * w:w]
        first = column.find(1)
        if first < 0:
            continue
        top, bottom = y0 + first, y0 + column.rfind(1)
        above = coverage(data[(top - 1) * w + x]) if top > 0 else 0.0
        below = coverage(data[(bottom + 1) * w + x]) if bottom + 1 < h else 0.0
        tops.append(top - above)
        bottoms.append(bottom + 1 + below)
        lefts.append(x)
    if len(tops) < 3:
        return None
    # Most letter columns stop on the baseline; descenders (g p q y j , ;) are
    # the minority, so the median bottom is the baseline. Averaging the columns
    # that stand on it gives the sub-pixel position.
    ordered = sorted(bottoms)
    rough = ordered[len(ordered) // 2]
    on_line = [b for b in bottoms if abs(b - rough) <= 1.0]
    baseline = sum(on_line) / len(on_line)
    tolerance = max(1.0, (baseline - min(tops)) * .12)
    standing = sorted(t for t, b in zip(tops, bottoms) if abs(b - baseline) <= tolerance)
    if len(standing) < 3:
        return None
    # The tallest letters, as in the font model: a low percentile rather than
    # the minimum, so one accent or speck does not decide the line, and an
    # average of the columns near it for the sub-pixel edge.
    rough_top = standing[min(len(standing) - 1, max(1, len(standing) * 3 // 100))]
    near = [t for t in standing if abs(t - rough_top) <= 1.0]
    top = sum(near) / len(near)
    if baseline - top < 2:
        return None
    # Two letter heights (x-height and tall) or one? The median standing column
    # is a lowercase letter on an ordinary line; if it reaches nearly as high
    # as the tallest, the line has a single level.
    middle = standing[len(standing) // 2]
    single = (middle - top) < .15 * (baseline - top)
    return Ink(top=origin.y + top / scale, baseline=origin.y + baseline / scale,
               left=origin.x + min(lefts) / scale, right=origin.x + (max(lefts) + 1) / scale,
               single=single)


def measure(page: fitz.Page, rect: fitz.Rect) -> Ink | None:
    """The letters inside a box on a page (unrotated PDF coordinates)."""
    # A little room above and below: an OCR line box or a hand-drawn box often
    # clips the tops of capitals or the baseline itself.
    pad = max(1.0, rect.height * .25)
    clip = fitz.Rect(rect.x0, rect.y0 - pad, rect.x1, rect.y1 + pad) & page.rect
    if clip.is_empty:
        return None
    return measure_pixmap(_gray(page, clip), clip.tl)


@dataclass(frozen=True)
class FontModel:
    """How the replacement font's letters sit in an insert_htmlbox box.

    Heights scale with the font size. The offsets from the box's corner to the
    letters do not quite: each is a fixed part (MuPDF's layout, the measuring
    threshold) plus a part that grows with size (half-leading, side bearing),
    so they are kept as a straight line fitted through two sizes.
    """
    height: float    # tall-letter height per point of font size
    xheight: float   # height of x, n, u per point
    top: tuple[float, float]   # box top to tall-letter top: a + b * size
    # Box left to where the first letter's own outline would start if it had
    # no side bearing: a + b * size, with the calibration letter's bearing
    # taken out, so any first letter can be placed.
    left: tuple[float, float]
    metrics: str = 'helv'      # base-14 font with this family's metrics

    def top_gap(self, size: float) -> float:
        return self.top[0] + self.top[1] * size

    def left_gap(self, size: float) -> float:
        return self.left[0] + self.left[1] * size


def _sample(family: str, style: str, size: float, words: str) -> tuple[Ink | None, fitz.Rect]:
    css = f'* {{margin:0;padding:0;}} div {{font-size:{size}pt;line-height:1.15;font-family:{family};{style}}}'
    with fitz.open() as doc:
        page = doc.new_page(width=900, height=40 + size * 3)
        # The same box shape a scan edit uses: one line high.
        box = fitz.Rect(30, size, 870, size + size * 1.15 + 1)
        page.insert_htmlbox(box, f'<div>{html.escape(words)}</div>', css=css)
        return measure(page, fitz.Rect(20, 2, 880, box.y1 + size)), box


@functools.lru_cache(maxsize=32)
def font_model(family: str, bold: bool = False, italic: bool = False) -> FontModel:
    """Measure the replacement font the way a scan is measured.

    Drawn through the same call that writes edits, so the model includes
    MuPDF's line height and the font it really substitutes. Capitals, digits
    and ascenders, as on a real line, so the model's "tall letter" is the same
    mix the measurement finds on a scan; then an x-height-only line.
    """
    style = ('font-weight:bold;' if bold else '') + ('font-style:italic;' if italic else '')
    # MuPDF's Nimbus Sans, Charis/Nimbus Roman and Nimbus Mono are
    # metric-compatible stand-ins for these, which is enough for bearings.
    metrics = {'sans-serif': ('helv', 'hebo', 'heit', 'hebi'), 'serif': ('tiro', 'tibo', 'tiit', 'tibi'),
               'monospace': ('cour', 'cobo', 'coit', 'cobi')}.get(family, ('helv',) * 4)[bold + 2 * italic]
    tall = 'Hbdklt 4815 HIDE'
    (small, small_box), (large, large_box) = (_sample(family, style, 12, tall), _sample(family, style, 48, tall))
    lower, _ = _sample(family, style, 48, 'xnumearwcvsz')
    if not (small and large and lower):  # cannot happen with a real font
        return FontModel(height=.72, xheight=.52, top=(1.0, .15), left=(1.0, .08))

    def line(a: float, b: float) -> tuple[float, float]:
        slope = (b - a) / 36
        return a - slope * 12, slope
    h = bearing(metrics, 'H')
    return FontModel(height=large.height / 48, xheight=lower.height / 48,
                     top=line(small.top - small_box.y0, large.top - large_box.y0),
                     left=line(small.left - small_box.x0 - h * 12, large.left - large_box.x0 - h * 48),
                     metrics=metrics)


@functools.lru_cache(maxsize=1024)
def bearing(metrics: str, char: str) -> float:
    """Blank space before a letter's outline, per point of size."""
    try:
        return max(0.0, fitz.Font(metrics).glyph_bbox(ord(char)).x0)
    except Exception:
        return 0.0


def lowercase_only(text: str | None) -> bool:
    """True when the words carry no letter that rises above the x-height."""
    letters = [c for c in (text or '') if not c.isspace()]
    return bool(letters) and not any(c in TALL for c in letters)


def size_for(ink: Ink, family: str, bold: bool = False, italic: bool = False,
             text: str | None = None) -> float:
    """The point size at which `family` matches the measured letters.

    `text`, when known (an OCR line), settles a single-level line: with no tall
    letter in it, the one height on the page is the x-height. Without text a
    single level is taken to be tall letters, which is right for the numbers,
    capitals and dates that are most often corrected on a scan.
    """
    model = font_model(family, bold, italic)
    ratio = model.xheight if ink.single and lowercase_only(text) else model.height
    return max(MIN_SIZE, min(MAX_SIZE, ink.height / ratio))


def uniform(sizes: list[float | None]) -> list[float | None]:
    """One size per printed size: nearby measurements share their median.

    Measurement noise on a 200-DPI scan is a few tenths of a point, which is
    enough to make three lines of one paragraph come out as three sizes. Sizes
    are grouped greedily in ascending order while each stays within CLUSTER of
    the group's smallest, and every member gets the group median rounded to
    half a point.
    """
    known = sorted((s, i) for i, s in enumerate(sizes) if s)
    out: list[float | None] = list(sizes)
    group: list[tuple[float, int]] = []

    def flush():
        if group:
            values = sorted(s for s, _ in group)
            shared = round(values[len(values) // 2] * 2) / 2
            for _, i in group:
                out[i] = shared
    for s, i in known:
        if group and s > group[0][0] * (1 + CLUSTER):
            flush()
            group = []
        group.append((s, i))
    flush()
    return out


def placement(ink: Ink, size: float, family: str, bold: bool = False, italic: bool = False,
              new_text: str = '', old_text: str | None = None) -> fitz.Point:
    """Where the top-left of an insert_htmlbox box must go for the new words
    to start where the old ones started and stand on the old baseline.

    Letters do not start flush with their position: an H has a gap before its
    stem, an A almost none. With the old words known (an OCR line), the old
    first letter's gap is taken off the ink edge to find where the old words
    began, and the new words begin there. Without them (a box on a picture),
    the new first letter is assumed to be the old one, so the ink edges meet.
    """
    model = font_model(family, bold, italic)
    first_new = next((c for c in new_text if not c.isspace()), 'H')
    first_old = next((c for c in (old_text or '') if not c.isspace()), first_new)
    origin = ink.left - bearing(model.metrics, first_old) * size
    return fitz.Point(origin - model.left_gap(size),
                      ink.baseline - size * model.height - model.top_gap(size))
