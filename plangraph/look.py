"""Score the screenshots a `look:` accept line names: one contact sheet, one vision call, one journal entry.

A `look:` line (verify.parse_look) names a glob of screenshots a finished task left behind, and a pass
mark. `run_look` resolves that glob inside the worktree, tiles the matched images into ONE contact sheet
PNG (each tile labelled with its file name), asks the first role with `vision=True` to score the sheet
against RUBRIC in a single `hermes chat` call, and writes the score and the numbered defects to the
journal (`journal.look_scored`).

One call, not one per image: `hermes chat` attaches a single image (`--image <path>`), so the tiles are
composited first. The compositing is stdlib `zlib` (read_png/contact_sheet/write_png) because Pillow is
not a dependency of this project -- a look check must not add one. When a matched image cannot be read
(a 16-bit or interlaced PNG, say) the sheet cannot be built, so each image is scored in its own call
instead and the journal entry says so.

Errors are results, never exceptions:
- no file matches the glob          -> score 0, defect "no screenshots matched <glob>"
- no vision role can be resolved    -> score 0, defect naming the roles list or carrier problem
- the reply holds no usable score   -> score 0, defect "look reply unreadable"
- the call itself fails             -> score 0, defect naming the failure
Every case writes a journal entry and returns passed=False.
"""
from __future__ import annotations

import json
import re
import struct
import subprocess
import tempfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import journal
from . import registry
from . import settings as _settings
from .roles import carrier_profile
from .verify import LOOK_SCORE_MAX, LookSpec

# Settings > Limits: "Seconds an agent task (research, a look) may run."
TIMEOUT = int(_settings.get("limits.task_timeout"))
NO_TOOLS = "context_engine"     # the no-tool toolset suggest.NO_TOOLS names: the look call is one reply
MAX_TURNS = 1
NO_TOOLS_LINE = ("Everything you need is in this message; do not call tools, do not read files or explore "
                 "the machine. Reply with the JSON only.")

# The fixed rubric. One entry per numbered criterion; the model turns all five into one 0-10 score.
RUBRIC = (
    "1. The layout fills the space: no empty bands, letterboxing or dead area.",
    "2. The text is readable: right size, contrast and line length.",
    "3. Nothing overlaps, and nothing is cut off at an edge.",
    "4. It matches the screen the task described.",
    "5. No error text, stack trace or blank render is visible.",
)

# Contact-sheet geometry. A tile is scaled down to fit TILE_MAX_*; its label sits in a white band above it.
TILE_MAX_W = 1100
TILE_MAX_H = 800
FONT_W, FONT_H = 5, 7            # the built-in bitmap font, one glyph cell per character
LABEL_SCALE = 2                  # every font pixel is drawn LABEL_SCALE x LABEL_SCALE
PAD = 6
LABEL_H = PAD + FONT_H * LABEL_SCALE + PAD
BG = (232, 232, 232)
LABEL_BG = (255, 255, 255)
INK = (17, 17, 17)
PNG_SIG = b"\x89PNG\r\n\x1a\n"

Runner = Callable[[str, Path, int, Path], str]   # (profile, query file, timeout seconds, image) -> stdout


class SheetError(ValueError):
    """A screenshot could not be read, or no contact sheet could be built from the matched files."""


class LookCallError(RuntimeError):
    """The look call could not be made, or the profile did not answer. The message is plain enough to show."""


@dataclass(frozen=True)
class LookResult:
    """One `look:` check's outcome. `passed` is `score >= spec.min_score`; the other fields are evidence.

    `images` are the matched files (worktree-relative, in tile order), `sheet` the contact sheet that was
    sent (empty when each image was scored in its own call), `fallback` why that happened, `profile` the
    vision role's Hermes profile and `raw` the model's reply as it came back.
    """
    score: int
    defects: list[str]
    passed: bool
    images: list[str] = field(default_factory=list)
    sheet: str = ""
    profile: str = ""
    raw: str = ""
    fallback: str = ""


# --------------------------------------------------------------------------------------- the glob --
def matched_files(worktree: Path, glob: str) -> list[Path]:
    """The screenshots `glob` names, sorted, inside `worktree` only.

    A hit is kept when it is a real file whose path still lands inside the worktree once symlinks are
    followed (`Path.resolve`), and whose first bytes are the PNG signature (shots.py's rule): a symlink
    pointing out of the worktree, a directory, a broken link and a file that is not a PNG are all ignored.
    A glob that is empty, absolute or `~`-rooted names nothing inside the worktree, so it matches nothing.
    """
    pattern = str(glob or "").strip()
    if not pattern or pattern.startswith("~") or Path(pattern).is_absolute():
        return []
    try:
        root = Path(worktree).resolve()
    except OSError:
        return []
    if not root.is_dir():
        return []
    try:
        hits = list(root.glob(pattern))
    except (ValueError, OSError):        # a pattern pathlib refuses (a bad character class, a huge `**`)
        return []
    out: list[Path] = []
    for p in sorted(hits):
        try:
            real = p.resolve()
        except OSError:
            continue
        if not real.is_relative_to(root) or not real.is_file():
            continue
        try:
            with real.open("rb") as fh:
                head = fh.read(len(PNG_SIG))
        except OSError:
            continue
        if head == PNG_SIG:
            out.append(p)
    return out


def _rel(root: Path, path: Path) -> str:
    """`path` as it reads from the worktree, for the prompt, the journal and the result."""
    try:
        return str(path.relative_to(root))
    except ValueError:
        return path.name


# -------------------------------------------------------------------------------------- the image --
def _unfilter(filt: int, line: bytearray, prev: bytearray, bpp: int) -> None:
    """Undo one PNG scanline filter in place (the five filters of the PNG spec, 8-bit)."""
    if filt == 0:
        return
    n = len(line)
    if filt == 1:
        for i in range(bpp, n):
            line[i] = (line[i] + line[i - bpp]) & 0xFF
    elif filt == 2:
        for i in range(n):
            line[i] = (line[i] + prev[i]) & 0xFF
    elif filt == 3:
        for i in range(n):
            a = line[i - bpp] if i >= bpp else 0
            line[i] = (line[i] + ((a + prev[i]) >> 1)) & 0xFF
    elif filt == 4:
        for i in range(n):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
            pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
            line[i] = (line[i] + pr) & 0xFF
    else:
        raise SheetError(f"unsupported PNG filter {filt}")


def _to_rgb(line: bytes, color: int, palette: bytes) -> bytes:
    """One scanline as RGB bytes. Alpha is dropped: a screenshot's tiles are shown as they were rendered."""
    if color == 2:
        return line
    if color == 0:
        return bytes(v for px in line for v in (px, px, px))
    if color == 4:
        return bytes(v for i, v in enumerate(line) if i % 2 == 0 for _ in range(3))
    if color == 6:
        return bytes(v for i, v in enumerate(line) if i % 4 != 3)
    out = bytearray()
    for i in line:
        j = i * 3
        out += palette[j:j + 3] if j + 3 <= len(palette) else b"\x00\x00\x00"
    return bytes(out)


def read_png(path: Path) -> tuple[int, int, list[bytes]]:
    """(width, height, rows) of an 8-bit, non-interlaced PNG; each row is `width` RGB triples.

    Raises SheetError for anything else (16-bit, interlaced, a truncated or non-PNG file), so the caller
    can score the images one at a time instead of sending a sheet that would be wrong.
    """
    p = Path(path)
    try:
        data = p.read_bytes()
    except OSError as e:
        raise SheetError(f"could not read {p}: {e}") from None
    if not data.startswith(PNG_SIG):
        raise SheetError(f"{p} is not a PNG")
    idat = bytearray()
    palette = b""
    w = h = depth = color = 0
    interlace = 0
    pos = len(PNG_SIG)
    while pos + 8 <= len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        ctype = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length                      # length + type + payload + CRC
        if ctype == b"IHDR":
            if len(chunk) < 13:
                raise SheetError(f"{p}: a truncated IHDR")
            w, h, depth, color, _comp, _filt, interlace = struct.unpack(">IIBBBBB", chunk[:13])
        elif ctype == b"PLTE":
            palette = chunk
        elif ctype == b"IDAT":
            idat += chunk
        elif ctype == b"IEND":
            break
    if not w or not h or depth != 8 or interlace != 0 or color not in (0, 2, 3, 4, 6):
        raise SheetError(f"{p}: unsupported PNG (need 8-bit, non-interlaced, grey/RGB/palette)")
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error as e:
        raise SheetError(f"{p}: its image data could not be decompressed ({e})") from None
    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    stride = w * bpp
    if len(raw) < h * (stride + 1):
        raise SheetError(f"{p}: its image data is short")
    rows: list[bytes] = []
    prev = bytearray(stride)
    at = 0
    for _y in range(h):
        filt = raw[at]
        line = bytearray(raw[at + 1:at + 1 + stride])
        at += stride + 1
        _unfilter(filt, line, prev, bpp)
        prev = line
        rows.append(_to_rgb(bytes(line), color, palette))
    return w, h, rows


def _chunk(ctype: bytes, payload: bytes) -> bytes:
    return (struct.pack(">I", len(payload)) + ctype + payload
            + struct.pack(">I", zlib.crc32(ctype + payload) & 0xFFFFFFFF))


def write_png(path: Path, width: int, height: int, rows: list[bytes]) -> None:
    """Write an 8-bit RGB PNG (filter 0 on every row). Used for the contact sheet."""
    raw = b"".join(b"\x00" + bytes(r) for r in rows)
    out = bytearray(PNG_SIG)
    out += _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    out += _chunk(b"IDAT", zlib.compress(raw, 6))
    out += _chunk(b"IEND", b"")
    Path(path).write_bytes(bytes(out))


def _scale(rows: list[bytes], w: int, h: int, factor: int) -> tuple[int, int, list[bytes]]:
    """Box-average downscale by `factor` (1 = unchanged), the cheap way to fit a tile in the sheet."""
    if factor <= 1:
        return w, h, rows
    sw, sh = max(1, -(-w // factor)), max(1, -(-h // factor))
    out: list[bytes] = []
    for y in range(sh):
        band = rows[y * factor:(y + 1) * factor]
        line = bytearray(sw * 3)
        for x in range(sw):
            x0 = x * factor * 3
            span = band[0][x0:x0 + factor * 3] if band else b""
            n = len(band) * (len(span) // 3) or 1
            r = g = b = 0
            for row in band:
                seg = row[x0:x0 + factor * 3]
                for i in range(0, len(seg) - 2, 3):
                    r += seg[i]
                    g += seg[i + 1]
                    b += seg[i + 2]
            line[x * 3:x * 3 + 3] = bytes((r // n, g // n, b // n))
        out.append(bytes(line))
    return sw, sh, out


# The built-in 5x7 font, one glyph per character, each row a 5-bit pattern (bit 4 = leftmost pixel).
# Labels are upper-cased before drawing; anything missing (a `?` for an unknown character) still marks
# the tile, so a file name is never silently dropped from the sheet.
_FONT: dict[str, tuple[int, ...]] = {
    " ": (0b00000, 0b00000, 0b00000, 0b00000, 0b00000, 0b00000, 0b00000),
    "?": (0b01110, 0b10001, 0b00001, 0b00110, 0b00100, 0b00000, 0b00100),
    ".": (0b00000, 0b00000, 0b00000, 0b00000, 0b00000, 0b01100, 0b01100),
    ",": (0b00000, 0b00000, 0b00000, 0b00000, 0b01100, 0b01100, 0b01000),
    "-": (0b00000, 0b00000, 0b00000, 0b11111, 0b00000, 0b00000, 0b00000),
    "_": (0b00000, 0b00000, 0b00000, 0b00000, 0b00000, 0b00000, 0b11111),
    "/": (0b00001, 0b00010, 0b00010, 0b00100, 0b01000, 0b01000, 0b10000),
    "\\": (0b10000, 0b01000, 0b01000, 0b00100, 0b00010, 0b00010, 0b00001),
    ":": (0b00000, 0b01100, 0b01100, 0b00000, 0b01100, 0b01100, 0b00000),
    "+": (0b00000, 0b00100, 0b00100, 0b11111, 0b00100, 0b00100, 0b00000),
    "=": (0b00000, 0b00000, 0b11111, 0b00000, 0b11111, 0b00000, 0b00000),
    "#": (0b01010, 0b01010, 0b11111, 0b01010, 0b11111, 0b01010, 0b01010),
    "*": (0b00000, 0b10101, 0b01110, 0b11111, 0b01110, 0b10101, 0b00000),
    "(": (0b00010, 0b00100, 0b01000, 0b01000, 0b01000, 0b00100, 0b00010),
    ")": (0b01000, 0b00100, 0b00010, 0b00010, 0b00010, 0b00100, 0b01000),
    "0": (0b01110, 0b10001, 0b10011, 0b10101, 0b11001, 0b10001, 0b01110),
    "1": (0b00100, 0b01100, 0b00100, 0b00100, 0b00100, 0b00100, 0b01110),
    "2": (0b01110, 0b10001, 0b00001, 0b00010, 0b00100, 0b01000, 0b11111),
    "3": (0b11111, 0b00010, 0b00100, 0b00010, 0b00001, 0b10001, 0b01110),
    "4": (0b00010, 0b00110, 0b01010, 0b10010, 0b11111, 0b00010, 0b00010),
    "5": (0b11111, 0b10000, 0b11110, 0b00001, 0b00001, 0b10001, 0b01110),
    "6": (0b00110, 0b01000, 0b10000, 0b11110, 0b10001, 0b10001, 0b01110),
    "7": (0b11111, 0b00001, 0b00010, 0b00100, 0b01000, 0b01000, 0b01000),
    "8": (0b01110, 0b10001, 0b10001, 0b01110, 0b10001, 0b10001, 0b01110),
    "9": (0b01110, 0b10001, 0b10001, 0b01111, 0b00001, 0b00010, 0b01100),
    "A": (0b01110, 0b10001, 0b10001, 0b11111, 0b10001, 0b10001, 0b10001),
    "B": (0b11110, 0b10001, 0b10001, 0b11110, 0b10001, 0b10001, 0b11110),
    "C": (0b01110, 0b10001, 0b10000, 0b10000, 0b10000, 0b10001, 0b01110),
    "D": (0b11110, 0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b11110),
    "E": (0b11111, 0b10000, 0b10000, 0b11110, 0b10000, 0b10000, 0b11111),
    "F": (0b11111, 0b10000, 0b10000, 0b11110, 0b10000, 0b10000, 0b10000),
    "G": (0b01110, 0b10001, 0b10000, 0b10111, 0b10001, 0b10001, 0b01111),
    "H": (0b10001, 0b10001, 0b10001, 0b11111, 0b10001, 0b10001, 0b10001),
    "I": (0b01110, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100, 0b01110),
    "J": (0b00111, 0b00010, 0b00010, 0b00010, 0b00010, 0b10010, 0b01100),
    "K": (0b10001, 0b10010, 0b10100, 0b11000, 0b10100, 0b10010, 0b10001),
    "L": (0b10000, 0b10000, 0b10000, 0b10000, 0b10000, 0b10000, 0b11111),
    "M": (0b10001, 0b11011, 0b10101, 0b10101, 0b10001, 0b10001, 0b10001),
    "N": (0b10001, 0b10001, 0b11001, 0b10101, 0b10011, 0b10001, 0b10001),
    "O": (0b01110, 0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b01110),
    "P": (0b11110, 0b10001, 0b10001, 0b11110, 0b10000, 0b10000, 0b10000),
    "Q": (0b01110, 0b10001, 0b10001, 0b10001, 0b10101, 0b10010, 0b01101),
    "R": (0b11110, 0b10001, 0b10001, 0b11110, 0b10100, 0b10010, 0b10001),
    "S": (0b01111, 0b10000, 0b10000, 0b01110, 0b00001, 0b00001, 0b11110),
    "T": (0b11111, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100),
    "U": (0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b01110),
    "V": (0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b01010, 0b00100),
    "W": (0b10001, 0b10001, 0b10001, 0b10101, 0b10101, 0b11011, 0b10001),
    "X": (0b10001, 0b10001, 0b01010, 0b00100, 0b01010, 0b10001, 0b10001),
    "Y": (0b10001, 0b10001, 0b01010, 0b00100, 0b00100, 0b00100, 0b00100),
    "Z": (0b11111, 0b00001, 0b00010, 0b00100, 0b01000, 0b10000, 0b11111),
}


def draw_text(rows: list[bytearray], x: int, y: int, text: str, scale: int, ink: tuple = INK) -> None:
    """Draw `text` into RGB rows at (x, y), each font pixel a scale x scale block. Clipped to the image."""
    if not rows:
        return
    width, height = len(rows[0]) // 3, len(rows)
    cx = x
    for ch in text:
        glyph = _FONT.get(ch.upper()) or _FONT["?"]
        for gy, bits in enumerate(glyph):
            for gx in range(FONT_W):
                if not (bits >> (FONT_W - 1 - gx)) & 1:
                    continue
                for dy in range(scale):
                    py = y + gy * scale + dy
                    if not 0 <= py < height:
                        continue
                    line = rows[py]
                    for dx in range(scale):
                        px = cx + gx * scale + dx
                        if 0 <= px < width:
                            line[px * 3:px * 3 + 3] = bytes(ink)
        cx += (FONT_W + 1) * scale


def contact_sheet(images: list[Path], out: Path) -> list[dict]:
    """Tile `images` into one PNG at `out`, each tile labelled with its file name; returns one box per tile.

    At most two tiles per row, so a desktop and a phone screenshot of the same screen sit side by side and
    read in one glance; every tile is scaled to fit TILE_MAX_W x TILE_MAX_H and centred in its cell, with
    its label in a white band above it. Each returned box is
    `{name, file, label, x, y, w, h, label_y, label_h}` in sheet pixels (`x`/`y` is the tile's top-left).

    Raises SheetError when an image cannot be read, so the caller can fall back to one call per image.
    """
    files = [Path(p) for p in images]
    if not files:
        raise SheetError("no images to tile")
    tiles: list[dict] = []
    for p in files:
        w, h, rows = read_png(p)
        factor = max(1, -(-w // TILE_MAX_W), -(-h // TILE_MAX_H))
        sw, sh, srows = _scale(rows, w, h, factor)
        tiles.append({"name": p.name, "file": str(p), "w": sw, "h": sh, "rows": srows})
    cols = 1 if len(tiles) == 1 else 2
    cell_w = max(t["w"] for t in tiles)
    cell_h = LABEL_H + max(t["h"] for t in tiles)
    n_rows = -(-len(tiles) // cols)
    width, height = cols * cell_w, n_rows * cell_h
    sheet = [bytearray(bytes(BG) * width) for _ in range(height)]
    boxes: list[dict] = []
    for i, t in enumerate(tiles):
        cx, cy = (i % cols) * cell_w, (i // cols) * cell_h
        label = f"{i + 1}. {t['name']}"
        for y in range(cy, min(cy + LABEL_H, height)):
            sheet[y][cx * 3:(cx + cell_w) * 3] = bytes(LABEL_BG) * cell_w
        draw_text(sheet, cx + PAD, cy + PAD, label, LABEL_SCALE)
        ix = cx + (cell_w - t["w"]) // 2
        iy = cy + LABEL_H + (cell_h - LABEL_H - t["h"]) // 2
        for j, line in enumerate(t["rows"]):
            if 0 <= iy + j < height:
                sheet[iy + j][ix * 3:(ix + t["w"]) * 3] = line
        boxes.append({"name": t["name"], "file": t["file"], "label": label, "x": ix, "y": iy,
                      "w": t["w"], "h": t["h"], "label_y": cy + PAD, "label_h": LABEL_H})
    write_png(out, width, height, [bytes(r) for r in sheet])
    return boxes


# ------------------------------------------------------------------------------------- the prompt --
def build_prompt(spec: LookSpec, task_desc: str, labels: list[str], note: str = "") -> str:
    """The one query: the numbered rubric, the tiles in sheet order, the screen the task described, the reply shape."""
    lines = ["You are scoring screenshots of a finished piece of work against a fixed rubric.",
             "",
             "RUBRIC (weigh all five criteria into ONE score):",
             *RUBRIC,
             "",
             f"PASS MARK: {spec.min_score}/{LOOK_SCORE_MAX}.",
             f"THE IMAGE: one contact sheet holding {len(labels)} tile(s) in reading order, each labelled with "
             "its file name:"]
    lines += [f"- {l}" for l in labels] or ["- (none)"]
    if note:
        lines += ["", note]
    lines += ["",
              "THE SCREEN THE TASK DESCRIBED:",
              (task_desc or "(the task gave no description)").strip()[:4000],
              "",
              "Reply with ONE JSON object and nothing else:",
              '{"score": <whole number 0-10>, "defects": ["<one short line per fault>", ...]}',
              'Score 10 only when every criterion passes; an empty "defects" list means nothing is wrong, '
              "and every defect must say which tile and what is wrong.",
              NO_TOOLS_LINE]
    return "\n".join(lines)


# -------------------------------------------------------------------------------------- the reply --
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_THINK = re.compile(r"<think(?:ing)?>.*?</think(?:ing)?>", re.S | re.I)
_FENCE = re.compile(r"```[ \t]*(?:json|jsonc|json5)?[ \t]*\r?\n(.*?)```", re.S | re.I)


def _strip_think(t: str) -> str:
    t = _THINK.sub("", t)
    if re.search(r"</think(?:ing)?>", t, re.I):      # the prompt opened the think block itself
        t = re.split(r"</think(?:ing)?>", t, flags=re.I)[-1]
    return t.strip()


def _as_score(v) -> int | None:
    """A score from the model's value: a whole number on the rubric's scale, else None."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, str) and v.strip().lstrip("+").isdigit():
        v = int(v.strip())
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if not isinstance(v, int) or not 0 <= v <= LOOK_SCORE_MAX:
        return None
    return v


def _score_object(text: str) -> dict | None:
    """The last JSON object in `text` that carries a score, ignoring anything nested inside it."""
    dec = json.JSONDecoder()
    found = None
    i = 0
    while i < len(text):
        if text[i] != "{":
            i += 1
            continue
        try:
            val, end = dec.raw_decode(text, i)
        except ValueError:
            i += 1
            continue
        if isinstance(val, dict) and "score" in val:
            found = val
        i = end
    return found


def parse_reply(text: str) -> tuple[int | None, list[str]]:
    """(score, defects) from the model's reply, tolerating fences, think blocks, banners and prose.

    (None, []) when no usable score is in it, which the caller reports as "look reply unreadable".
    """
    t = _strip_think(_ANSI.sub("", text or ""))
    if not t:
        return None, []
    for block in reversed(_FENCE.findall(t)):        # the last fenced JSON block that holds a score wins
        got = _from_object(_score_object(block))
        if got[0] is not None:
            return got
    return _from_object(_score_object(t))


def _from_object(obj: dict | None) -> tuple[int | None, list[str]]:
    if obj is None:
        return None, []
    score = _as_score(obj.get("score"))
    if score is None:
        return None, []
    raw = obj.get("defects")
    defects = [str(d).strip() for d in raw if str(d).strip()] if isinstance(raw, list) else []
    if isinstance(raw, str) and raw.strip():
        defects = [raw.strip()]
    return score, defects


# ---------------------------------------------------------------------------------------- the call --
def hermes_argv(profile: str, query_file: Path, image: Path, *, tools: str = NO_TOOLS,
                max_turns: int = MAX_TURNS) -> list[str]:
    """The exact command a look call runs: suggest._run_hermes' shape, with the sheet attached."""
    return ["hermes", "-p", profile, "chat", "--oneshot", "-Q", "-t", tools, "--max-turns", str(max_turns),
            "--query-file", str(query_file), "--image", str(image)]


def _run_hermes(profile: str, query_file: Path, timeout: int, image: Path) -> str:
    """The real call: one reply, no tools, the contact sheet attached. Tests pass `runner=` instead."""
    registry.require_hermes()
    if registry.load_profile(profile) is None:
        raise LookCallError(f"There is no Hermes profile '{profile}' to score the screenshots.")
    try:
        r = subprocess.run(hermes_argv(profile, query_file, image), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise LookCallError(f"'{profile}' did not answer within {timeout} s") from None
    except OSError as e:
        raise LookCallError(f"could not start hermes: {e}") from None
    if r.returncode != 0 and not r.stdout.strip():
        raise LookCallError(f"'{profile}' failed (exit {r.returncode}): " + (r.stderr or "").strip()[-400:])
    return r.stdout


def _ask(profile: str, prompt: str, runner: Runner | None, timeout: int, image: Path) -> str:
    run = runner or _run_hermes
    with tempfile.TemporaryDirectory(prefix="pg-look-") as d:
        f = Path(d) / "query.md"
        f.write_text(prompt, encoding="utf-8")
        return run(profile, f, timeout, image) or ""


# -------------------------------------------------------------------------------------- the score --
def _vision_profile() -> tuple[str, str]:
    """(the profile of the first role with vision=True, '') or ('', why no profile could be had).

    Both reads can fail on a saved roles list, and a look check must never raise:
    `settings.all_roles` revalidates every row on each call (a hand-edited file can hold a bad row), and
    `roles.carrier_profile` refuses any carrier whose kind is not 'hermes' -- `roles.validate` accepts such
    a row, so a vision role with, say, a 'codex' carrier saves fine and only fails at this call.
    """
    try:
        role = next((r for r in _settings.all_roles() if r.vision), None)
    except Exception as e:  # noqa: BLE001 - an unreadable roles list is a result, never a crash
        return "", f"the roles list could not be read: {type(e).__name__}: {e}"
    if role is None:
        return "", "no role has vision=True, so nothing can score the screenshots"
    try:
        return carrier_profile(role), ""
    except Exception as e:  # noqa: BLE001 - carrier_profile refuses any carrier that is not 'hermes'
        return "", f"the vision role {role.name!r} cannot score the screenshots: {e}"


def run_look(worktree: Path, spec: LookSpec, task_desc: str, *, runner: Runner | None = None,
             timeout: int | None = None, plan: str = "", node: str | None = None,
             actor: str = "look") -> LookResult:
    """Score the screenshots `spec.glob` names in `worktree` against RUBRIC, and journal the outcome.

    The matched images are tiled into one contact sheet and scored in ONE call by the first role with
    vision=True (`settings.all_roles`); when no sheet can be built each image is scored in its own call.
    `runner` is the injectable call (`(profile, query_file, timeout, image) -> stdout`), so tests never
    start the real CLI. `plan`/`node` name the journal entry's plan and node. Never raises: every failure
    comes back as a LookResult with score 0, a defect saying what happened, and passed False.
    """
    root = Path(worktree)
    files = matched_files(root, spec.glob)
    names = [_rel(root, p) for p in files]
    if not files:
        return _finish(LookResult(0, [f"no screenshots matched {spec.glob}"], False), spec, plan, node, actor)
    profile, why = _vision_profile()
    if not profile:
        return _finish(LookResult(0, [why], False, images=names), spec, plan, node, actor)
    result = _score_sheet(root, files, names, spec, task_desc, profile, runner, timeout)
    return _finish(result, spec, plan, node, actor)


def _score_sheet(root: Path, files: list[Path], names: list[str], spec: LookSpec, task_desc: str,
                 profile: str, runner: Runner | None, timeout: int | None) -> LookResult:
    """One call with one contact sheet; per-image calls when no sheet can be built."""
    # The sheet is left in its temp dir (under TMPDIR, like see.py's screenshots) so the path in the
    # journal can be opened later.
    sheet_dir = Path(tempfile.mkdtemp(prefix="pg-look-"))
    sheet = sheet_dir / "sheet.png"
    try:
        boxes = contact_sheet(files, sheet)
    except SheetError as e:
        return _score_each(root, files, names, spec, task_desc, profile, runner, timeout, why=str(e))
    prompt = build_prompt(spec, task_desc, [b["label"] for b in boxes])
    try:
        raw = _ask(profile, prompt, runner, timeout or TIMEOUT, sheet)
    except Exception as e:  # noqa: BLE001 - a failed look call is a result, never a crash
        return LookResult(0, [f"the look call failed: {type(e).__name__}: {e}"], False,
                          images=names, sheet=str(sheet), profile=profile)
    score, defects = parse_reply(raw)
    if score is None:
        return LookResult(0, ["look reply unreadable"], False, images=names, sheet=str(sheet),
                          profile=profile, raw=raw)
    return LookResult(score, defects, score >= spec.min_score, images=names, sheet=str(sheet),
                      profile=profile, raw=raw)


def _score_each(root: Path, files: list[Path], names: list[str], spec: LookSpec, task_desc: str,
                profile: str, runner: Runner | None, timeout: int | None, why: str) -> LookResult:
    """No contact sheet (`why`): score each image in its own call, taking the lowest score and every defect.

    The fallback the plan names for a machine that cannot tile. The journal entry carries `why`, so the
    owner can see that the score came from one call per image rather than from one sheet.
    """
    scores: list[int] = []
    defects: list[str] = []
    raws: list[str] = []
    for p, name in zip(files, names):
        prompt = build_prompt(spec, task_desc, [name],
                              note=f"(No contact sheet: {why}. This image is scored on its own.)")
        try:
            raw = _ask(profile, prompt, runner, timeout or TIMEOUT, p)
        except Exception as e:  # noqa: BLE001 - same rule as the sheet path
            scores.append(0)
            defects.append(f"{name}: the look call failed: {type(e).__name__}: {e}")
            continue
        raws.append(raw)
        score, got = parse_reply(raw)
        if score is None:
            scores.append(0)
            defects.append(f"{name}: look reply unreadable")
        else:
            scores.append(score)
            defects += [f"{name}: {d}" for d in got]
    score = min(scores) if scores else 0
    return LookResult(score, defects, score >= spec.min_score, images=names, profile=profile,
                      raw="\n".join(raws), fallback=why)


def _finish(result: LookResult, spec: LookSpec, plan: str, node: str | None, actor: str) -> LookResult:
    """Journal the outcome (score, numbered defects, evidence) and hand the result back."""
    journal.look_scored(plan, node, score=result.score, defects=result.defects, passed=result.passed,
                        glob=spec.glob, min_score=spec.min_score, images=result.images, sheet=result.sheet,
                        profile=result.profile, note=_note(result, spec), fallback=result.fallback, actor=actor)
    return result


def _note(result: LookResult, spec: LookSpec) -> str:
    """The plain line the journal (and the owner) reads: the score, the pass mark, then the numbered defects."""
    line = (f"look score {result.score}/{LOOK_SCORE_MAX} against pass mark {spec.min_score}: "
            + ("pass" if result.passed else "fail"))
    if result.fallback:
        line += f" (no contact sheet: {result.fallback}; each image was scored in its own call)"
    if result.defects:
        line += "\n" + "\n".join(f"{i}. {d}" for i, d in enumerate(result.defects, 1))
    return line
