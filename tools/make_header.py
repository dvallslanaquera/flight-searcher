"""Generate the README header banner from the mascot artwork.

    python tools/make_header.py

Produces, in assets/:
    mascot.png         source logo with the white background cut out
    header-light.svg   banner for GitHub's light theme
    header-dark.svg    banner for GitHub's dark theme

Two things make this robust rather than fiddly:

* The title is converted to **vector paths** with fontTools, so it renders
  identically for everyone. GitHub strips <style> from Markdown and an <img>-
  loaded SVG cannot fetch a web font, so referencing a font by name would fall
  back to whatever the viewer happens to have installed.
* The mascot is embedded as a base64 data URI, so each SVG is a single
  self-contained file with no external requests.
"""

from __future__ import annotations

import base64
import sys
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
SOURCE_LOGO = ROOT / "logo" / "6ac4eb80-3f64-464e-ab63-fca3bef23a07.png"

# Sampled from the artwork so the type matches the mascot rather than
# approximating it.
NAVY = "#06214E"
BLUE = "#0A63AC"
SKY = "#A8D0E8"

LIGHT = {
    "title": NAVY,
    "accent": BLUE,
    "tagline": "#5A6B84",
    "path": SKY,
    "pill_fill": "#EAF2FB",
    "pill_text": "#0A63AC",
}
DARK = {
    "title": "#EAF2FB",
    "accent": "#6BB6F0",
    "tagline": "#93A4BD",
    "path": "#2F4C74",
    "pill_fill": "#14243D",
    "pill_text": "#6BB6F0",
}

FONT_CANDIDATES = [
    # (path, variable-font axis pins)
    (r"C:\Windows\Fonts\bahnschrift.ttf", {"wght": 700, "wdth": 100}),
    (r"C:\Windows\Fonts\seguibl.ttf", None),
    (r"C:\Windows\Fonts\segoeuib.ttf", None),
    (r"C:\Windows\Fonts\FRAMDCN.TTF", None),
    (r"C:\Windows\Fonts\arialbd.ttf", None),
]


# ---------------------------------------------------------------------------
# Mascot: cut the white background out
# ---------------------------------------------------------------------------


def cut_background(src: Path, dst: Path, threshold: int = 238) -> tuple[int, int]:
    """Flood-fill the white surround to transparency and trim to content.

    A global "white becomes transparent" would punch holes straight through
    the fuselage, which is itself white. Flooding inward from the border only
    removes white that is actually connected to the outside.
    """
    from PIL import Image, ImageFilter

    image = Image.open(src).convert("RGBA")
    width, height = image.size
    pixels = image.load()

    def is_bg(x: int, y: int) -> bool:
        r, g, b, _a = pixels[x, y]
        return r >= threshold and g >= threshold and b >= threshold

    # BFS inward from every border pixel.
    background = bytearray(width * height)
    queue: deque[tuple[int, int]] = deque()
    for x in range(width):
        for y in (0, height - 1):
            if is_bg(x, y) and not background[y * width + x]:
                background[y * width + x] = 1
                queue.append((x, y))
    for y in range(height):
        for x in (0, width - 1):
            if is_bg(x, y) and not background[y * width + x]:
                background[y * width + x] = 1
                queue.append((x, y))

    while queue:
        x, y = queue.popleft()
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = x + dx, y + dy
            if not (0 <= nx < width and 0 <= ny < height):
                continue
            index = ny * width + nx
            if background[index] or not is_bg(nx, ny):
                continue
            background[index] = 1
            queue.append((nx, ny))

    mask = Image.frombytes(
        "L", (width, height),
        bytes(0 if flag else 255 for flag in background),
    )
    # Feather by a hair so the cut-out edge is not jagged.
    mask = mask.filter(ImageFilter.GaussianBlur(0.6))
    image.putalpha(mask)

    bbox = image.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
    if bbox:
        image = image.crop(bbox)

    dst.parent.mkdir(parents=True, exist_ok=True)
    image.save(dst, optimize=True)
    return image.size


def embed_copy(src: Path, target_width: int) -> bytes:
    """Downscale for embedding: the banner only draws it ~168px wide.

    Embedding the full-resolution artwork as base64 made each SVG 719 KB for
    no visible gain. 2x the display width covers retina and lands under 60 KB.
    """
    import io

    from PIL import Image

    image = Image.open(src).convert("RGBA")
    if image.width > target_width:
        height = round(image.height * target_width / image.width)
        image = image.resize((target_width, height), Image.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Text to vector paths
# ---------------------------------------------------------------------------


def load_font():  # noqa: ANN201
    """First available candidate, variable axes pinned if it has them."""
    from fontTools.ttLib import TTFont

    for path, pins in FONT_CANDIDATES:
        if not Path(path).exists():
            continue
        font = TTFont(path, fontNumber=0)
        if pins and "fvar" in font:
            from fontTools.varLib import instancer

            font = instancer.instantiateVariableFont(font, pins)
        print(f"  font: {Path(path).name}" + (f" pinned {pins}" if pins else ""))
        return font
    raise SystemExit(
        "No usable font found. Edit FONT_CANDIDATES in tools/make_header.py."
    )


def text_to_path(  # noqa: ANN001
    font, text: str, size: float, tracking: float = 0.0
) -> tuple[str, float]:
    """Render `text` as one SVG path `d` string. Returns (d, advance_width).

    Glyph outlines are y-up in font units; SVG is y-down, so the caller flips
    with a transform. Positions use plain advance widths plus optional
    tracking -- display type wants a touch of extra letterspacing anyway, and
    full GPOS kerning is not worth the complexity here.
    """
    from fontTools.pens.svgPathPen import SVGPathPen
    from fontTools.pens.transformPen import TransformPen

    upm = font["head"].unitsPerEm
    scale = size / upm
    cmap = font.getBestCmap()
    glyphset = font.getGlyphSet()
    hmtx = font["hmtx"]

    commands: list[str] = []
    pen_x = 0.0

    for char in text:
        name = cmap.get(ord(char))
        if name is None:
            pen_x += size * 0.5
            continue
        advance = hmtx[name][0] * scale

        if char != " ":
            svg_pen = SVGPathPen(glyphset)
            # Flip Y and place at the current pen position, in one transform.
            transform = (scale, 0, 0, -scale, pen_x, 0)
            glyphset[name].draw(TransformPen(svg_pen, transform))
            drawn = svg_pen.getCommands()
            if drawn:
                commands.append(drawn)

        pen_x += advance + tracking

    return " ".join(commands), pen_x - tracking


# ---------------------------------------------------------------------------
# Banner
# ---------------------------------------------------------------------------


def build_svg(  # noqa: ANN001
    theme: dict, mascot_b64: str, mascot_size: tuple[int, int], font
) -> str:
    width, height = 900, 182

    # Mascot: medium thumbnail, vertically centred on the left.
    mascot_w = 168
    mascot_h = round(mascot_w * mascot_size[1] / mascot_size[0])
    mascot_x, mascot_y = 34, (height - mascot_h) // 2 - 8

    text_x = mascot_x + mascot_w + 34
    title_size = 62
    baseline = 96

    flight_d, flight_w = text_to_path(font, "Flight", title_size, tracking=1.2)
    searcher_d, searcher_w = text_to_path(
        font, "Searcher", title_size, tracking=1.2
    )
    gap = 16.0
    title_w = flight_w + gap + searcher_w

    # Lay the route line out from measured widths. Hardcoding an offset for
    # the arrow put it straight through the middle of "VALENCIA".
    tag_size = 17
    tokyo_d, tokyo_w = text_to_path(font, "TOKYO", tag_size, tracking=3.4)
    valencia_d, valencia_w = text_to_path(
        font, "VALENCIA", tag_size, tracking=3.4
    )
    arrow_pad, arrow_len = 13.0, 26.0
    arrow_x = tokyo_w + arrow_pad
    valencia_x = arrow_x + arrow_len + arrow_pad
    tagline_w = valencia_x + valencia_w

    # A dashed great-circle arc sweeping from the mascot under the wordmark --
    # ties the plane to what the tool actually does.
    arc_start_x = mascot_x + mascot_w - 10
    arc_end_x = text_x + max(title_w, tagline_w)
    arc = (
        f"M {arc_start_x} {baseline + 34} "
        f"Q {(arc_start_x + arc_end_x) / 2} {baseline + 62} "
        f"{arc_end_x} {baseline + 20}"
    )

    return f"""<svg xmlns="http://www.w3.org/2000/svg" \
xmlns:xlink="http://www.w3.org/1999/xlink" width="{width}" height="{height}" \
viewBox="0 0 {width} {height}" role="img" \
aria-label="Flight Searcher - Tokyo to Valencia">
  <title>Flight Searcher</title>

  <!-- dashed flight path -->
  <path d="{arc}" fill="none" stroke="{theme['path']}" stroke-width="2.4"
        stroke-linecap="round" stroke-dasharray="9 8" opacity="0.85"/>
  <circle cx="{arc_end_x}" cy="{baseline + 20}" r="5"
          fill="{theme['accent']}"/>
  <circle cx="{arc_end_x}" cy="{baseline + 20}" r="10"
          fill="none" stroke="{theme['accent']}" stroke-width="1.6"
          opacity="0.45"/>

  <!-- mascot -->
  <image x="{mascot_x}" y="{mascot_y}" width="{mascot_w}" height="{mascot_h}"
         xlink:href="data:image/png;base64,{mascot_b64}"/>

  <!-- wordmark, outlined so no font is required to render it -->
  <g transform="translate({text_x} {baseline})">
    <path d="{flight_d}" fill="{theme['title']}"/>
    <g transform="translate({flight_w + gap} 0)">
      <path d="{searcher_d}" fill="{theme['accent']}"/>
    </g>
  </g>

  <!-- route line: TOKYO -> VALENCIA -->
  <g transform="translate({text_x} {baseline + 36})" fill="{theme['tagline']}"
     opacity="0.95">
    <path d="{tokyo_d}"/>
    <g transform="translate({valencia_x} 0)"><path d="{valencia_d}"/></g>
  </g>
  <path d="M {text_x + arrow_x} {baseline + 30} l {arrow_len} 0
           m -7 -5 l 7 5 l -7 5"
        stroke="{theme['tagline']}" stroke-width="1.8" fill="none"
        stroke-linecap="round" stroke-linejoin="round" opacity="0.95"/>
</svg>
"""


def main() -> int:
    if not SOURCE_LOGO.exists():
        print(f"Source artwork not found: {SOURCE_LOGO}", file=sys.stderr)
        return 1

    ASSETS.mkdir(parents=True, exist_ok=True)
    print("Building README header...")

    mascot_path = ASSETS / "mascot.png"
    size = cut_background(SOURCE_LOGO, mascot_path)
    print(f"  mascot: background removed, trimmed to {size[0]}x{size[1]}")

    mascot_b64 = base64.b64encode(embed_copy(mascot_path, 360)).decode("ascii")
    font = load_font()

    for name, theme in (("light", LIGHT), ("dark", DARK)):
        svg = build_svg(theme, mascot_b64, size, font)
        out = ASSETS / f"header-{name}.svg"
        out.write_text(svg, encoding="utf-8")
        print(f"  wrote {out.relative_to(ROOT)} ({len(svg) / 1024:.0f} KB)")

    print("\nDone. The README references both via <picture>.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
