"""Work out the bar lines from a score, on this computer and without Claude.

The chart's chords are lined up with the score's chords in playing order. The
two may be in different keys, simplify chords differently, and write out
different repeats, so the match may skip chords and jump within the score.
"""

import math
import re
from dataclasses import dataclass
from functools import lru_cache

from .draw import Bar, TempoMark
from .extract import Chord, Extraction
from .score import ScoreBar

_LETTERS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
_CHORD = re.compile(r"([A-G])([#b]?)(.*?)(?:/([A-G])([#b]?))?")

# Costs of a match, where 0 is a perfect chord and 1 an unrelated one.
_WORST = 0.6  # chords that differ more than this are never matched
_EXTRA = 0.7  # a chart chord that is not in the score
_SKIP = 0.3  # a score chord that is not in the chart
_MAX_SKIP = 6  # score chords skipped in one place
_JUMP_LINE = 1.2  # continue elsewhere in the score, at the start of a line
_JUMP_LINE_NOTES = 2.5  # the same if the chords are guessed from notes
_JUMP = 4.0  # the same in the middle of a line
_EARLY_END = 0.6  # the chart ends where the score does not
_TRANSPOSED = 0.03  # per chart chord, if the keys differ

_MIN_MATCHED = 0.75  # of the chart's chords; fewer means it is another song
_HELD_SPACE = 40  # points per bar for a chord held at the end of a line
_EDGE = 18  # points kept free at the right of the page


class MatchError(ValueError):
    """The score does not fit the chart. The message is meant for the user."""


@dataclass(frozen=True)
class Match:
    bars: list[Bar]
    tempos: list[TempoMark]  # empty if the tempo never changes
    unmatched: list[int]  # numbers of the chart chords not found in the score
    jumps: list[int]  # numbers of the chords where the match changes place
    transposed: int  # semitones from the chart up to the score, 0 to 11


@dataclass(frozen=True)
class _Event:
    chord: tuple[frozenset[int], int, int]  # pitch classes, root, bass
    time: float  # in bars from the start of the score


def match_bars(
    chart: Extraction,
    score_bars: tuple[ScoreBar, ...],
    tempos: tuple[tuple[float, int], ...] = (),
) -> Match:
    """Bar lines and tempo changes for the whole chart, taken from the score.

    tempos are (time in bars from the start, speed).
    """
    if _is_melody(score_bars):
        raise MatchError(
            "it has no chord symbols and only one note at a time, so the chords "
            "cannot be worked out from it"
        )
    events = _events(score_bars)
    chords = [_parse(chord.name) for chord in chart.chords]
    if not events or not any(chords):
        raise MatchError("no chords were found in the score")
    has_symbols = any(bar.chords for bar in score_bars)
    jump_line = _JUMP_LINE if has_symbols else _JUMP_LINE_NOTES
    shift, path = min(
        (
            (shift, _align(chart.chords, chords, events, shift, jump_line))
            for shift in range(12)
        ),
        key=lambda item: item[1][0] + bool(item[0]) * _TRANSPOSED * len(chords),
    )
    places = path[1]
    matched = [i for i, place in enumerate(places) if place is not None]
    if len(matched) < _MIN_MATCHED * len(places):
        raise MatchError(
            f"only {len(matched)} of the chart's {len(places)} chords fit the "
            "score, so it seems to be another song or arrangement"
        )
    bars, jumps = _bar_lines(chart, events, places, len(score_bars))
    unmatched = [i + 1 for i, place in enumerate(places) if place is None]
    bars = [bar for bar in bars if not _already_printed(chart, bar)]
    marks = _tempo_marks(events, places, tempos)
    return Match(bars, marks, unmatched, jumps, shift)


# Reading chords


@lru_cache(maxsize=None)
def _parse(name: str) -> tuple[frozenset[int], int, int] | None:
    match = _CHORD.fullmatch(name)
    if not match:
        return None
    letter, accidental, kind, bass_letter, bass_accidental = match.groups()
    root = _pitch(letter, accidental)
    bass = _pitch(bass_letter, bass_accidental) if bass_letter else root
    major_seventh = bool(re.search(r"(?i:maj|\u0394)|M", kind))
    minor = bool(re.match(r"m(?!aj)|-", kind))
    steps = {0, 3 if minor else 4, 7}
    if re.match(r"dim|\u00b0|o|\u00f8", kind) or "b5" in kind:
        steps = {0, 4 if "b5" in kind and not minor else 3, 6}
    elif re.match(r"aug|\+", kind):
        steps = {0, 4, 8}
    elif "sus2" in kind:
        steps = {0, 2, 7}
    elif "sus" in kind:
        steps = {0, 5, 7}
    elif re.match(r"5|power", kind):
        steps = {0, 7}
    if re.search(r"(?<!add)(?<![#b\d])(7|9|11|13)", kind):
        steps.add(11 if major_seventh else 10)
    if re.search(r"(?<!\d)6", kind):
        steps.add(9)
    if re.search(r"(?<![#b])9|add2", kind):
        steps.add(2)
    return frozenset((root + s) % 12 for s in steps) | {bass}, root, bass


def _pitch(letter: str, accidental: str | None) -> int:
    return (_LETTERS[letter] + {"#": 1, "b": -1}.get(accidental, 0)) % 12


def _distance(chart_chord, score_chord, shift: int) -> float:
    if chart_chord is None:
        return math.inf
    notes, root, bass = chart_chord
    notes = {(note + shift) % 12 for note in notes}
    other, other_root, other_bass = score_chord
    cost = 1 - len(notes & other) / len(notes | other)
    if (bass + shift) % 12 != other_bass:
        cost += 0.1
    if (root + shift) % 12 != other_root and notes != other:
        cost += 0.15
    return cost if cost <= _WORST else math.inf


def _events(score_bars: tuple[ScoreBar, ...]) -> list[_Event]:
    events = []
    for index, bar in enumerate(score_bars):
        for beat, name in bar.chords or _chords_from_notes(bar):
            if chord := _parse(name):
                events.append(_Event(chord, index + (beat - 1) / bar.beats))
    return events


def _is_melody(score_bars: tuple[ScoreBar, ...]) -> bool:
    if any(bar.chords for bar in score_bars):
        return False
    if not any(bar.notes for bar in score_bars):
        return False
    for bar in score_bars:
        beats = {}
        for beat, pitch, _, length in bar.notes:
            beats.setdefault(beat, []).append(pitch)
        if any(len(pitches) > 1 for pitches in beats.values()):
            return False
    return True


def _chords_from_notes(bar: ScoreBar) -> list[tuple[float, str]]:
    """The likeliest major or minor chord in the bar, or in each half of it."""
    if not bar.notes:
        return []
    whole, name = _likeliest(bar.notes)
    if bar.beats % 2 or bar.beats < 4:
        return [(1, name)]
    middle = bar.beats / 2 + 1
    first = [n for n in bar.notes if n[0] < middle]
    second = [n for n in bar.notes if n[0] >= middle]
    if not first or not second:
        return [(1 if first else middle, name)]
    (a, name_a), (b, name_b) = _likeliest(first), _likeliest(second)
    weight = sum(length for *_, length in bar.notes)
    if name_a == name_b or a + b - whole < 0.15 * weight:
        return [(1, name)]
    return [(1, name_a), (middle, name_b)]


def _likeliest(notes) -> tuple[float, str]:
    """(fit, chord name). Notes are (beat, pitch class, is lowest, length)."""
    best = (-math.inf, "")
    for root in range(12):
        for kind, third in (("", 4), ("m", 3)):
            triad = {root, (root + third) % 12, (root + 7) % 12}
            fit = 0.0
            for _, pitch, lowest, length in notes:
                fit += length if pitch in triad else -0.5 * length
                if lowest and pitch == root:
                    fit += 0.5 * length
            best = max(best, (fit, _NAMES[root] + kind))
    return best


# Lining up


def _align(
    places: list[Chord],
    chords: list,
    events: list[_Event],
    shift: int,
    jump_line: float,
) -> tuple[float, list[int | None]]:
    """The lowest total cost, and the event matched to each chart chord."""
    count = len(events)
    # Passing over a chord that only repeats the one before it is free.
    skip = [
        0.0 if j and events[j].chord == events[j - 1].chord else _SKIP
        for j in range(count)
    ]
    distances = {
        chord: [_distance(chord, event.chord, shift) for event in events]
        for chord in set(chords)
    }
    costs = [0.0 if j == 0 else 0.02 * min(j, 50) for j in range(count)]
    history = []
    for i, chord in enumerate(chords):
        distance = distances[chord]
        new_line = i == 0 or (places[i].page, places[i].line) != (
            places[i - 1].page,
            places[i - 1].line,
        )
        nearest = min(range(count), key=costs.__getitem__)
        jump = costs[nearest] + (jump_line if new_line else _JUMP)
        row, steps = [], []
        for j in range(count):
            best, step = costs[j] + _EXTRA, (j, False)
            if distance[j] < math.inf:
                if i == 0:
                    options = [(costs[j], j)]
                else:
                    options = [(jump, nearest)]
                    skipped = 0.0
                    for k in range(j - 1, max(-1, j - 2 - _MAX_SKIP), -1):
                        options.append((costs[k] + skipped, k))
                        skipped += skip[k]
                cost, k = min(options, key=lambda option: option[0])
                if cost + distance[j] < best:
                    best, step = cost + distance[j], (k, True)
            row.append(best)
            steps.append(step)
        history.append(steps)
        costs = row

    ending = next(
        (j + 1 for j in range(count - 1, -1, -1) if events[j].chord != events[-1].chord),
        0,
    )
    costs = [cost + (_EARLY_END if j < ending else 0) for j, cost in enumerate(costs)]
    position = min(range(count), key=costs.__getitem__)
    total = costs[position]
    matched: list[int | None] = []
    for steps in reversed(history):
        previous, is_match = steps[position]
        matched.append(position if is_match else None)
        position = previous
    return total, matched[::-1]


# Placing the bar lines


def _bar_lines(
    chart: Extraction,
    events: list[_Event],
    places: list[int | None],
    end: int,
) -> tuple[list[Bar], list[int]]:
    bars, jumps = [], []
    matched = [i for i, place in enumerate(places) if place is not None]
    for i, following in zip(matched, [*matched[1:], None], strict=True):
        event = events[places[i]]
        if _starts_bar(event.time):
            bars.append(Bar(i + 1))
        target = places[following] if following is not None else None
        until = _held_until(events, places[i], end)
        if target is not None:
            changes = sum(
                events[k].chord != events[k - 1].chord
                for k in range(places[i] + 1, target)
            )
            if places[i] < target and changes <= _MAX_SKIP:
                until = events[target].time
            else:
                jumps.append(following + 1)
        # Bars that start after this chord and before the next matched one.
        starts = range(math.floor(event.time + 1e-6) + 1, math.ceil(until - 1e-6))
        # A chart chord the score lacks may start such a bar.
        between = range(i + 1, following if following is not None else len(places))
        last = i
        for number, _ in zip(between, starts):
            bars.append(Bar(number + 1))
            last = number
        held = len(starts) - min(len(starts), len(between))
        bars += _held_bars(chart, last, held)
    return bars + _closing_bar(chart, bars), jumps


def _tempo_marks(
    events: list[_Event],
    places: list[int | None],
    tempos: tuple[tuple[float, int], ...],
) -> list[TempoMark]:
    """A mark at each chord that is played at another tempo than the last one."""
    if len({speed for _, speed in tempos}) < 2:
        return []
    marks, current = [], None
    for i, place in enumerate(places):
        if place is None:
            continue
        time = events[place].time + 1e-6
        speed = next((s for start, s in reversed(tempos) if start <= time), None)
        if speed not in (None, current):
            marks.append(TempoMark(i + 1, speed))
            current = speed
    return marks


def _already_printed(chart: Extraction, bar: Bar) -> bool:
    """Whether the chart itself has a bar line in this gap between chords."""
    index = bar.chord - 1 if bar.offset is None else bar.chord
    chord = chart.chords[bar.chord - 1]
    line = [c for c in chart.chords if (c.page, c.line) == (chord.page, chord.line)]
    left = max((c.x0 for c in line if c.number <= index), default=-math.inf)
    right = min((c.x0 for c in line if c.number > index), default=math.inf)
    return any(
        "|" in mark.text and left < mark.x0 < right
        for mark in chart.marks
        if (mark.page, mark.line) == (chord.page, chord.line)
    )


def _starts_bar(time: float) -> bool:
    return abs(time - round(time)) < 1e-6


def _held_until(events: list[_Event], index: int, end: int) -> float:
    for event in events[index + 1 :]:
        if event.chord != events[index].chord:
            return event.time
    return end


def _held_bars(chart: Extraction, index: int, count: int) -> list[Bar]:
    """Bar lines spread between a chord and whatever comes after it."""
    chord = chart.chords[index]
    after = chart.chords[index + 1] if index + 1 < len(chart.chords) else None
    if after and (after.page, after.line) == (chord.page, chord.line):
        space = (after.x0 - chord.x1) / (count + 1)
    else:
        room = chart.page_sizes[chord.page - 1][0] - _EDGE - chord.x1
        space = min(_HELD_SPACE, room / (count + 1))
    if space < 3:
        return []
    start = chord.x1 - chord.x0
    return [
        Bar(chord.number, round(start + space * (k + 1), 1)) for k in range(count)
    ]


def _closing_bar(chart: Extraction, bars: list[Bar]) -> list[Bar]:
    last = chart.chords[-1]
    offsets = [bar.offset for bar in bars if bar.chord == last.number and bar.offset]
    start = max(offsets, default=last.x1 - last.x0)
    room = chart.page_sizes[last.page - 1][0] - last.x0 - start
    return [Bar(last.number, round(start + min(_HELD_SPACE, room / 2), 1))]
