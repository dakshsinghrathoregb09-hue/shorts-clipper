"""Pick 3 to 5 highlight moments of 15 to 20 seconds from transcript words."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from .config import (
    MAX_CLIP_SECONDS,
    MAX_CLIPS,
    MIN_CLIP_SECONDS,
    MIN_CLIPS,
    TARGET_CLIP_SECONDS,
)
from .transcribe import Word

TERMINAL_MARKS = (".", "!", "?", "…")
SOFT_MARKS = (",", ";", ":", "—", "-")
LEAD_IN = 0.15
TAIL = 0.25
SENTENCE_MAX_SECONDS = 13.0
SENTENCE_MAX_WORDS = 30
SENTENCE_PAUSE = 0.9

HOOK_WORDS = {
    "secret", "secrets", "mistake", "mistakes", "never", "always", "stop", "biggest",
    "best", "worst", "truth", "actually", "really", "free", "fast", "easy", "hard",
    "proven", "hack", "rule", "rules", "nobody", "everyone", "warning", "important",
    "key", "simple", "wrong", "crazy", "insane", "shocking", "hidden", "trick",
    "tricks", "power", "powerful", "money", "rich", "growth", "grow", "viral",
    "change", "changed", "fail", "failed", "failure", "success", "successful",
    "imagine", "listen", "watch", "remember", "forget", "avoid", "must", "need",
    "wrong", "problem", "solution", "lesson", "learn", "learned", "tips", "tip",
}
QUESTION_STARTERS = {
    "who", "what", "why", "how", "when", "where", "which", "do", "does", "did",
    "can", "could", "should", "would", "is", "are", "was", "were", "have", "has",
    "will", "ever", "what's", "who's", "why'd", "how's",
}
NUMBER_WORDS = {
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "eleven", "twelve", "twenty", "thirty", "forty", "fifty", "hundred",
    "thousand", "million", "billion", "lakh", "crore", "percent", "percentage",
    "half", "double", "triple", "quarter", "first", "second", "third", "dozen",
}
TOKEN_RE = re.compile(r"[a-z0-9']+")
STRIP_CHARS = "\"'\"'”’)]}»"


@dataclass
class Sentence:
    words: list[Word]
    start: float
    end: float
    first_idx: int
    last_idx: int
    clean_start: bool
    clean_end: bool

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)


@dataclass
class Highlight:
    start: float
    end: float
    first_idx: int
    last_idx: int
    words: list[Word] = field(repr=False)
    clean_start: bool = True
    clean_end: bool = True
    score: float = 0.0
    text: str = ""


def _ends_terminal(text: str) -> bool:
    return text.rstrip(STRIP_CHARS).endswith(TERMINAL_MARKS)


def _ends_soft(text: str) -> bool:
    return text.rstrip(STRIP_CHARS).endswith(SOFT_MARKS)


# ---------------------------------------------------------------------------
# Sentences
# ---------------------------------------------------------------------------

def build_sentences(words: list[Word]) -> list[Sentence]:
    """Group words into sentence-like units at punctuation, pauses and length."""
    sentences: list[Sentence] = []
    current: list[int] = []
    next_clean = True

    for i, word in enumerate(words):
        current.append(i)
        nxt = words[i + 1] if i + 1 < len(words) else None
        gap = (nxt.start - word.end) if nxt else 0.0
        is_terminal = _ends_terminal(word.text)
        is_last = nxt is None
        closed_by_pause = (not is_last) and gap > SENTENCE_PAUSE
        too_long = (
            (word.end - words[current[0]].start) >= SENTENCE_MAX_SECONDS
            or len(current) >= SENTENCE_MAX_WORDS
        )
        if is_terminal or is_last or closed_by_pause or too_long:
            clean_end = bool(is_terminal or is_last or closed_by_pause)
            sentences.append(
                Sentence(
                    words=[words[k] for k in current],
                    start=words[current[0]].start,
                    end=word.end,
                    first_idx=current[0],
                    last_idx=current[-1],
                    clean_start=next_clean,
                    clean_end=clean_end,
                )
            )
            next_clean = clean_end
            current = []
    return sentences


# ---------------------------------------------------------------------------
# Candidate windows
# ---------------------------------------------------------------------------

def _end_is_clean(words: list[Word], index: int) -> bool:
    if index + 1 >= len(words):
        return True
    if _ends_terminal(words[index].text):
        return True
    if words[index + 1].start - words[index].end > 0.5:
        return True
    return _ends_soft(words[index].text)


def _make_candidate(
    words: list[Word], first_idx: int, last_idx: int, clean_start: bool, clean_end: bool
) -> Highlight:
    chosen = words[first_idx : last_idx + 1]
    return Highlight(
        start=chosen[0].start,
        end=chosen[-1].end,
        first_idx=first_idx,
        last_idx=last_idx,
        words=chosen,
        clean_start=clean_start,
        clean_end=clean_end,
        text=" ".join(w.text for w in chosen),
    )


def build_candidates(words: list[Word], sentences: list[Sentence], duration: float) -> list[Highlight]:
    candidates: list[Highlight] = []
    for i, sentence in enumerate(sentences):
        if duration - sentence.start < MIN_CLIP_SECONDS:
            continue

        # Prefer a window that ends at the end of a sentence, in 15..20 seconds.
        best_j = None
        best_key = None
        for j in range(i, len(sentences)):
            length = sentences[j].end - sentence.start
            if length > MAX_CLIP_SECONDS:
                break
            if length >= MIN_CLIP_SECONDS:
                key = (0 if sentences[j].clean_end else 1, abs(length - TARGET_CLIP_SECONDS))
                if best_key is None or key < best_key:
                    best_key = key
                    best_j = j
        if best_j is not None:
            candidates.append(
                _make_candidate(
                    words,
                    sentence.first_idx,
                    sentences[best_j].last_idx,
                    sentence.clean_start,
                    sentences[best_j].clean_end,
                )
            )
            continue

        # No sentence ends in range: end at the best word boundary instead.
        best_idx = None
        best_key = None
        for k in range(sentence.first_idx, len(words)):
            length = words[k].end - sentence.start
            if length > MAX_CLIP_SECONDS:
                break
            if length < MIN_CLIP_SECONDS:
                continue
            clean = _end_is_clean(words, k)
            key = (0 if clean else 1, abs(length - TARGET_CLIP_SECONDS))
            if best_key is None or key < best_key:
                best_key = key
                best_idx = k
        if best_idx is not None:
            candidates.append(
                _make_candidate(
                    words,
                    sentence.first_idx,
                    best_idx,
                    sentence.clean_start,
                    _end_is_clean(words, best_idx),
                )
            )
    return candidates


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def _tokens(text: str) -> list[str]:
    return TOKEN_RE.findall(text.lower())


def score_candidate(candidate: Highlight) -> float:
    words = candidate.words
    length = candidate.end - candidate.start
    if length <= 0 or not words:
        return -100.0
    text = candidate.text
    tokens = _tokens(text)
    count = len(words)
    wps = count / length  # words per second: a simple energy measure

    score = 0.0

    # Hook words anywhere, and hook words in the first 3 seconds.
    hook_hits = sum(1 for token in tokens if token in HOOK_WORDS)
    score += min(hook_hits, 4) * 1.5
    opening = _tokens(" ".join(w.text for w in words if w.start - candidate.start <= 3.0))
    opening_hooks = sum(
        1 for token in opening if token in HOOK_WORDS or token in NUMBER_WORDS or any(ch.isdigit() for ch in token)
    )
    score += min(opening_hooks, 2) * 1.1

    # Questions.
    starts_question = any(token in QUESTION_STARTERS for token in tokens[:2])
    if "?" in text or starts_question:
        score += 1.6

    # Numbers and data.
    number_hits = sum(
        1
        for token in tokens
        if token in NUMBER_WORDS or any(ch.isdigit() for ch in token)
    )
    if "%" in text:
        number_hits += 1
    score += min(number_hits, 3) * 1.3

    # Excitement.
    if "!" in text:
        score += 0.7

    # Energy: speech rate.
    if 2.1 <= wps <= 3.4:
        score += 1.2
    elif 1.7 <= wps < 2.1 or 3.4 < wps <= 4.0:
        score += 0.5
    elif wps < 1.3:
        score -= 1.2
    elif wps > 4.5:
        score -= 0.8

    # Clean start and clean end.
    if candidate.clean_start:
        score += 1.0
    if candidate.clean_end:
        score += 1.0
    if _ends_terminal(text):
        score += 0.6

    # Length: prefer about 17.5 seconds, always inside 15..20.
    if MIN_CLIP_SECONDS <= length <= MAX_CLIP_SECONDS:
        score += 1.0 - abs(length - TARGET_CLIP_SECONDS) / TARGET_CLIP_SECONDS * 0.8
    else:
        score -= 6.0

    return round(score, 3)


def _overlap_ratio(a: Highlight, b: Highlight) -> float:
    overlap = min(a.end, b.end) - max(a.start, b.start)
    if overlap <= 0:
        return 0.0
    return overlap / max(0.001, min(a.end - a.start, b.end - b.start))


# ---------------------------------------------------------------------------
# Selection and final boundaries
# ---------------------------------------------------------------------------

def _snap_bounds(start: float, end: float, duration: float) -> tuple[float, float]:
    start = max(0.0, start)
    end = min(duration, end)
    if end - start > MAX_CLIP_SECONDS:
        end = start + MAX_CLIP_SECONDS
    if end - start < MIN_CLIP_SECONDS:
        end = min(duration, start + MIN_CLIP_SECONDS)
        if end - start < MIN_CLIP_SECONDS:
            start = max(0.0, end - MIN_CLIP_SECONDS)
    start = round(start, 2)
    end = min(round(end, 2), round(duration, 2))
    if end - start < MIN_CLIP_SECONDS:
        end = round(min(round(duration, 2), start + MIN_CLIP_SECONDS), 2)
    if end - start < MIN_CLIP_SECONDS:  # video ends in a rounded-down spot
        start = round(max(0.0, end - MIN_CLIP_SECONDS), 2)
    if end - start > MAX_CLIP_SECONDS:
        end = round(start + MAX_CLIP_SECONDS, 2)
    return start, end


def _select(candidates: list[Highlight], max_clips: int, first: Highlight | None = None) -> list[Highlight]:
    """Greedy pick in score order. Clips never overlap each other."""
    chosen: list[Highlight] = []
    if first is not None:
        chosen.append(first)
    for candidate in candidates:
        if len(chosen) >= max_clips:
            break
        if any(candidate is other for other in chosen):
            continue
        if any(_overlap_ratio(candidate, other) > 0.0 for other in chosen):
            continue
        chosen.append(candidate)
    return chosen


def pick_highlights(words: list[Word], duration: float, max_clips: int = MAX_CLIPS) -> list[Highlight]:
    words = [w for w in words if w.text.strip() and w.end > w.start]
    if not words or duration < MIN_CLIP_SECONDS:
        return []

    sentences = build_sentences(words)
    candidates = build_candidates(words, sentences, duration)
    if not candidates:
        return []
    for candidate in candidates:
        candidate.score = score_candidate(candidate)
    candidates.sort(key=lambda c: (-c.score, c.start))

    chosen = _select(candidates, max_clips)

    # The best-scoring clip can block two other clips. If that leaves fewer than
    # MIN_CLIPS clips, try the top candidates as the first pick and keep the
    # selection that gives the most clips (then the highest total score).
    target = min(MIN_CLIPS, max_clips)
    if len(chosen) < target:
        best = chosen
        for first in candidates[:15]:
            trial = _select(candidates, max_clips, first=first)
            if len(trial) > len(best) or (
                len(trial) == len(best)
                and sum(c.score for c in trial) > sum(c.score for c in best)
            ):
                best = trial
        chosen = best

    chosen.sort(key=lambda c: c.start)

    clips: list[Highlight] = []
    previous_end = 0.0
    for index, candidate in enumerate(chosen):
        next_start = chosen[index + 1].start if index + 1 < len(chosen) else duration
        start = candidate.start - LEAD_IN
        end = candidate.end + TAIL
        start, end = _snap_bounds(start, end, duration)

        # Keep a small gap from the previous clip when the length still fits.
        gap_start = math.ceil((previous_end + 0.05) * 100) / 100
        if start < gap_start and end - gap_start >= MIN_CLIP_SECONDS:
            start = gap_start
            start, end = _snap_bounds(start, end, min(duration, next_start) if next_start - start >= MIN_CLIP_SECONDS else duration)
        # Never run into the next clip.
        if end > next_start and next_start - start >= MIN_CLIP_SECONDS:
            end = next_start
            start, end = _snap_bounds(start, end, next_start)

        candidate.start = start
        candidate.end = end
        previous_end = end
        clips.append(candidate)
    return clips
