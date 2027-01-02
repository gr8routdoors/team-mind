"""Finds the pieces of a text again in its new version.

A plugin that stores a text in pieces replaces all of them when the text changes.
People rate and hide what a piece says, though, so that has to follow the piece.
"""

import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from typing import NamedTuple, TypeAlias

# The share of their words that two pieces have in common when one is an edit of the
# other: 1 for the same words, 0 for none.
_SAME_PIECE = 0.5

# Words in more pieces than this say little about which piece one was. Leaving them
# out keeps the time short for a text with thousands of pieces.
_TOO_COMMON = 20

# Languages such as Chinese and Japanese don't put spaces between their words, so
# there each pair of neighbouring characters counts as one.
_WORD = re.compile(r"[^\W\u2e80-\uffff]+|(?=([\u2e80-\uffff]{2}))")


class Piece(NamedTuple):
    """A piece of a text. Only those of the same kind can be versions of each other.

    ``is_text`` is false for one that holds data and no text to read. An edit of that
    can't be told from another piece, so it is found again only as it was.
    """

    kind: str
    text: str
    is_text: bool = True


# The words of a piece with its kind, and a number that tells repetitions apart.
_Word: TypeAlias = tuple[str, str, int]


def match_pieces(old: Sequence[Piece], new: Sequence[Piece]) -> list[int | None]:
    """Tell which old piece each new piece was.

    The same piece is found wherever it moved to. An edited one is the old piece that
    it has the most words in common with, if that is at least half.
    Each old piece is found once at most, so a piece that was added next to a similar
    one is new. If the similar one was removed, it looks the same as an edit.

    Args:
        old: The pieces of the old version, in order.
        new: The pieces of the new version, in order.

    Returns:
        For each new piece the index of its old one, or None if it has none.
    """
    matches: list[int | None] = [None] * len(new)
    if not old:
        return matches

    # Several pieces can be the same. They are matched in order.
    places: dict[Piece, list[int]] = defaultdict(list)
    for index in reversed(range(len(old))):
        places[old[index]].append(index)
    for index, piece in enumerate(new):
        if places[piece]:
            matches[index] = places[piece].pop()

    unmatched_old = {
        index: _words(old[index]) for left in places.values() for index in left
    }
    unmatched_new = {
        index: _words(new[index])
        for index, match in enumerate(matches)
        if match is None
    }
    found: set[int] = set()
    for _, _, new_index, old_index in _similar_pairs(unmatched_old, unmatched_new):
        if matches[new_index] is None and old_index not in found:
            matches[new_index] = old_index
            found.add(old_index)
    return matches


def _words(piece: Piece) -> frozenset[_Word]:
    """Return what a piece has in common with its next version."""
    if not piece.is_text:
        return frozenset()
    counted = Counter(match[0] or match[1] for match in _WORD.finditer(piece.text))
    return frozenset(
        (piece.kind, word, number)
        for word, count in counted.items()
        for number in range(count)
    )


def _similar_pairs(
    old: dict[int, frozenset[_Word]], new: dict[int, frozenset[_Word]]
) -> list[tuple[float, int, int, int]]:
    """List the pairs that may be the same piece, the most similar one first.

    Of equally similar pairs, the one that moved the least comes first.
    """
    pieces_with: dict[_Word, list[int]] = defaultdict(list)
    for index, words in old.items():
        for word in words:
            pieces_with[word].append(index)

    pairs: list[tuple[float, int, int, int]] = []
    for new_index, words in new.items():
        candidates: set[int] = set()
        for word in words:
            pieces = pieces_with.get(word, [])
            if len(pieces) <= _TOO_COMMON:
                candidates.update(pieces)
        for old_index in candidates:
            shared = len(words & old[old_index])
            similarity = 2 * shared / (len(words) + len(old[old_index]))
            if similarity >= _SAME_PIECE:
                distance = abs(new_index - old_index)
                pairs.append((-similarity, distance, new_index, old_index))
    return sorted(pairs)
