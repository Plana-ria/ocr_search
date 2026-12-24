"""Page-local, layout-aware OCR passage construction."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re


@dataclass(frozen=True)
class Passage:
    text: str
    line_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class Line:
    text: str
    id: int | None = None
    box: tuple[float, float, float, float] | None = None
    vertical: bool | None = None


def _records(node):
    if isinstance(node, dict):
        if "text" in node and "boundingBox" in node:
            yield node
        else:
            for value in node.values():
                yield from _records(value)
    elif isinstance(node, list):
        for value in node:
            yield from _records(value)


def _normalized(text):
    return re.sub(r"\s+", "", text)


def _line(record):
    box = None
    try:
        points = record["boundingBox"]
        xs, ys = zip(*points)
        box = (float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys)))
        if box[2] <= box[0] or box[3] <= box[1]:
            box = None
    except (KeyError, TypeError, ValueError):
        pass
    ident = record.get("id")
    vertical = str(record.get("isVertical", "")).lower()
    return Line(str(record.get("text", "")).strip(),
                ident if type(ident) is int else None, box,
                True if vertical == "true" else False if vertical == "false" else None)


def page_lines(text: str, json_bytes: bytes | None):
    """Use OCR reading order only when its text agrees with the TXT."""
    fallback = [Line(s.strip()) for s in text.splitlines() if s.strip()]
    if not json_bytes:
        return fallback, 0.0, 0.0
    try:
        payload = json.loads(json_bytes)
        lines = [_line(r) for r in _records(payload.get("contents", []))]
        lines = [line for line in lines if line.text]
        info = payload.get("imginfo") or {}
        width = float(info.get("img_width") or 0)
        height = float(info.get("img_height") or 0)
        if _normalized("".join(x.text for x in lines)) != _normalized(text):
            return fallback, 0.0, 0.0
        return lines, width, height
    except (ValueError, TypeError, AttributeError, UnicodeError):
        return fallback, 0.0, 0.0


def _break_between(a: Line, b: Line, width: float, height: float) -> bool:
    if not a.box or not b.box or width <= 0 or height <= 0:
        return False
    if a.vertical is not None and b.vertical is not None and a.vertical != b.vertical:
        return True
    ax, ay = (a.box[0] + a.box[2]) / 2, (a.box[1] + a.box[3]) / 2
    bx, by = (b.box[0] + b.box[2]) / 2, (b.box[1] + b.box[3]) / 2
    # Large resets in OCR reading order often indicate another column or panel.
    # Keep the OCR order and split conservatively at these jumps.
    if a.vertical is True and b.vertical is True:
        return bx - ax > width * .20
    if a.vertical is False and b.vertical is False:
        return by - ay < -height * .20 or abs(bx - ax) > width * .45
    return False


def _reading_order(lines, width, height):
    """Separate stacked vertical panels at clear horizontal whitespace gaps."""
    if not lines or height <= 0 or not all(x.vertical is True and x.box for x in lines):
        return [lines]
    intervals = sorted((x.box[1], x.box[3]) for x in lines)
    bands = []
    for top, bottom in intervals:
        if not bands or top - bands[-1][1] > height * .025:
            bands.append([top, bottom])
        else:
            bands[-1][1] = max(bands[-1][1], bottom)
    if len(bands) < 2:
        return [lines]
    groups = [[] for _ in bands]
    for line in lines:
        center = (line.box[1] + line.box[3]) / 2
        index = next((i for i, (top, bottom) in enumerate(bands) if top <= center <= bottom), None)
        if index is None:
            return [lines]
        groups[index].append(line)
    if any(len(group) < 3 for group in groups):
        return [lines]
    return groups


def _join(a: str, b: str) -> str:
    if a and b and a[-1].isascii() and b[0].isascii() and a[-1].isalnum() and b[0].isalnum():
        return a + " " + b
    return a + b


def _ids(*groups):
    return tuple(dict.fromkeys(i for group in groups for i in group))


def _sentences(lines):
    text = ""
    ids = ()
    for line in lines:
        line_ids = (line.id,) if line.id is not None else ()
        for part in re.split(r"(?<=[。！？!?])", line.text):
            if not part:
                continue
            text = _join(text, part)
            ids = _ids(ids, line_ids)
            if part[-1] in "。！？!?":
                yield Passage(text, ids)
                text, ids = "", ()
    if text:
        yield Passage(text, ids)


def layout_chunks(text: str, json_bytes: bytes | None, encoder,
                  target_tokens: int = 192, max_tokens: int = 256):
    """Pack sentence units within layout runs. Token counts include E5 prefix."""
    if not 1 <= target_tokens <= max_tokens:
        raise ValueError("Invalid token budget")

    def count(s):
        return encoder.token_count("passage: " + s)

    def split_long(unit):
        rest = unit.text
        while rest:
            if count(rest) <= max_tokens:
                yield Passage(rest, unit.line_ids)
                break
            lo, hi = 0, len(rest)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if count(rest[:mid]) <= max_tokens:
                    lo = mid
                else:
                    hi = mid - 1
            if not lo:
                raise ValueError("Token budget is too small")
            yield Passage(rest[:lo], unit.line_ids)
            rest = rest[lo:]

    lines, width, height = page_lines(text, json_bytes)
    runs = []
    for band in _reading_order(lines, width, height):
        for i, line in enumerate(band):
            if i == 0 or _break_between(runs[-1][-1], line, width, height):
                runs.append([])
            runs[-1].append(line)
    for run in runs:
        current = []
        for sentence in _sentences(run):
            for unit in split_long(sentence):
                combined = _join(current[-1].text, unit.text) if current else unit.text
                # Count the complete passage because tokenization is context dependent.
                prior = ""
                prior_ids = ()
                for p in current:
                    prior = _join(prior, p.text)
                    prior_ids = _ids(prior_ids, p.line_ids)
                combined = _join(prior, unit.text)
                if current and (count(prior) >= target_tokens or count(combined) > max_tokens):
                    yield Passage(prior, prior_ids)
                    last = current[-1]
                    current = [last] if count(last.text) <= max_tokens // 3 and count(_join(last.text, unit.text)) <= max_tokens else []
                current.append(unit)
        if current:
            merged = ""
            ids = ()
            for p in current:
                merged = _join(merged, p.text)
                ids = _ids(ids, p.line_ids)
            yield Passage(merged, ids)


def matching_line_ids(page_text: str, json_bytes: bytes | None, passage: str) -> tuple[int, ...]:
    """Map a fixed-length passage back to OCR lines when text matches exactly."""
    lines, _, _ = page_lines(page_text, json_bytes)
    haystack = "".join(_normalized(line.text) for line in lines)
    needle = _normalized(passage)
    start = haystack.find(needle) if needle else -1
    if start < 0:
        return ()
    end = start + len(needle)
    offset = 0
    ids = []
    for line in lines:
        stop = offset + len(_normalized(line.text))
        if offset < end and stop > start and line.id is not None:
            ids.append(line.id)
        offset = stop
    return tuple(dict.fromkeys(ids))
