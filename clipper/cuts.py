"""Cuts land between sentences, never inside one (pure Python, no Claude).

Measured 5 Dec: 115 of 383 clips started, ended or jumped while the streamer was mid-sentence (some cut a word in
half: "relajaos‖", "La‖experiencia"), and those got ~15% fewer views. Every cut list goes through `snap()` before
rendering, and `issues()` is the check QA and the backlog sweep use.
"""
from __future__ import annotations

import bisect

PAUSE = 0.45      # a gap in speech at least this long is a sentence/phrase boundary
MAX_SHIFT = 4.0   # move a cut at most this far to reach a boundary; further = take the other direction
LEAD, TAIL = 0.15, 0.3  # breathing room before the first word / after the last word


def _starts(words):
    return [w["s"] for w in words]


def inside_speech(t: float, words: list[dict], starts: list[float] | None = None) -> bool:
    """True if a cut at t would chop a word or land in flowing speech (no pause around t)."""
    starts = starts if starts is not None else _starts(words)
    i = bisect.bisect_left(starts, t)
    prev = words[i - 1] if i > 0 else None
    nxt = words[i] if i < len(words) else None
    if prev and prev["e"] > t + 0.1:
        return True
    return bool(prev and nxt and t - prev["e"] < PAUSE * 0.6 and nxt["s"] - t < PAUSE * 0.6)


def _phrase_bounds(t: float, words: list[dict], starts: list[float]) -> tuple[float, float]:
    """Start of the first word and end of the last word of the phrase running across t."""
    i = max(0, bisect.bisect_left(starts, t) - 1)
    a = i
    while a > 0 and words[a]["s"] - words[a - 1]["e"] < PAUSE:
        a -= 1
    b = i
    while b + 1 < len(words) and words[b + 1]["s"] - words[b]["e"] < PAUSE:
        b += 1
    return words[a]["s"], words[b]["e"]


def _best_gap(t: float, words: list[dict], lo: float, hi: float) -> float:
    """Fast non-stop talk with no sentence boundary nearby: cut in the longest pause between lo and hi, so at
    least no word is chopped. Returns t unchanged if there is no gap in range."""
    best, at = -1.0, t
    for w0, w1 in zip(words, words[1:]):
        mid = (w0["e"] + w1["s"]) / 2
        gap = w1["s"] - w0["e"]
        if lo <= mid <= hi and gap > best:
            best, at = gap, mid
    return at


def snap(segs: list[tuple[float, float]], words: list[dict], lo: float | None = None,
         hi: float | None = None) -> list[tuple[float, float]]:
    """Move every segment edge out of the middle of a sentence. Starts move back to where the sentence begins
    (keeps the setup), ends move forward to where it finishes (keeps the payoff); if that is more than MAX_SHIFT
    away, the edge goes the other way instead (drop the half sentence). lo/hi bound how far edges may travel."""
    if not words or not segs:
        return list(segs)
    words = sorted(words, key=lambda w: w["s"])
    starts = _starts(words)
    lo = -1e9 if lo is None else lo
    hi = 1e9 if hi is None else hi
    out = []
    for a, b in segs:
        if inside_speech(a, words, starts):
            p0, p1 = _phrase_bounds(a, words, starts)
            if a - (p0 - LEAD) <= MAX_SHIFT and p0 - LEAD >= lo:
                a = p0 - LEAD
            elif p1 + 0.05 - a <= MAX_SHIFT and p1 + 0.05 < b - 0.5:
                a = p1 + 0.05
            else:
                a = _best_gap(a, words, max(lo, a - MAX_SHIFT), min(a + MAX_SHIFT, b - 0.5))
        if inside_speech(b, words, starts):
            p0, p1 = _phrase_bounds(b, words, starts)
            if (p1 + TAIL) - b <= MAX_SHIFT and p1 + TAIL <= hi:
                b = p1 + TAIL
            elif b - (p0 - 0.05) <= MAX_SHIFT and p0 - 0.05 > a + 0.5:
                b = p0 - 0.05
            else:
                b = _best_gap(b, words, max(a + 0.5, b - MAX_SHIFT), min(hi, b + MAX_SHIFT))
        if b - a >= 0.5:
            out.append((round(a, 2), round(b, 2)))
    merged: list[tuple[float, float]] = []
    for a, b in sorted(out):
        if merged and a <= merged[-1][1] + 0.05:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def issues(segs: list[tuple[float, float]], words: list[dict]) -> list[str]:
    """Plain-language list of cuts that land mid-sentence (empty = clean)."""
    if not words or not segs:
        return []
    words = sorted(words, key=lambda w: w["s"])
    starts = _starts(words)
    out = []
    if inside_speech(segs[0][0], words, starts):
        out.append("starts in the middle of a sentence")
    if inside_speech(segs[-1][1], words, starts):
        out.append("ends in the middle of a sentence")
    inner = [b for _, b in segs[:-1]] + [a for a, _ in segs[1:]]
    if any(inside_speech(t, words, starts) for t in inner):
        out.append("a jump cut lands mid-sentence")
    return out


def context(segs: list[tuple[float, float]], words: list[dict], secs: float = 10.0) -> tuple[str, str, str]:
    """(speech just before the clip, the clip's speech with cut marks, speech just after) for QA."""
    words = sorted(words, key=lambda w: w["s"])
    a0, b1 = segs[0][0], segs[-1][1]
    before = " ".join(w["w"] for w in words if a0 - secs <= w["s"] < a0)
    after = " ".join(w["w"] for w in words if b1 <= w["s"] < b1 + secs)
    parts = []
    for a, b in segs:
        parts.append(" ".join(w["w"] for w in words if a <= w["s"] < b))
    return before, " ‖CUT‖ ".join(parts), after


def extend(segs: list[tuple[float, float]], words: list[dict], start: bool = True, end: bool = True,
           max_extra: float = 8.0) -> list[tuple[float, float]]:
    """QA said the story is cut: pull in the previous sentence (missing setup) and/or the next one (missing
    payoff/reaction), each up to max_extra seconds, then snap to sentence boundaries."""
    if not segs or not words:
        return list(segs)
    words = sorted(words, key=lambda w: w["s"])
    starts = _starts(words)
    segs = [list(s) for s in segs]
    if start:
        prev = [w for w in words if w["e"] <= segs[0][0] - 0.05]
        if prev:
            p0, _ = _phrase_bounds(prev[-1]["s"] + 0.01, words, starts)
            if segs[0][0] - p0 <= max_extra:
                segs[0][0] = p0 - LEAD
    if end:
        nxt = [w for w in words if w["s"] >= segs[-1][1] + 0.05]
        if nxt:
            _, p1 = _phrase_bounds(nxt[0]["s"] + 0.01, words, starts)
            if p1 - segs[-1][1] <= max_extra:
                segs[-1][1] = p1 + TAIL
    return snap([tuple(s) for s in segs], words)
