"""How ratings make up a record's score, and how much the score counts in a search."""

# The range of a rating, which is also the range of a score.
MIN_SCORE = -5.0
MAX_SCORE = 5.0

# How much a score counts against the distance, in a search by meaning.
SCORE_INFLUENCE = 0.1


def score_after(rating: int, score: float, earlier_ratings: int) -> float:
    """The score of a record after one more rating.

    That is the average of its ratings. A record can start with a score, and the first
    rating is added to that. So after n ratings, their average has 1/n of the starting
    score on top. The first sum is held within the range as well, which can cut the
    starting score off.

    Args:
        rating: From ``MIN_SCORE`` to ``MAX_SCORE``.
        score: The score so far.
        earlier_ratings: How many ratings the record had before this one.
    """
    if earlier_ratings == 0:
        return within_range(score + rating)
    return within_range(score + (rating - score) / (earlier_ratings + 1))


def within_range(score: float) -> float:
    """The nearest number that a score can be."""
    return max(MIN_SCORE, min(MAX_SCORE, score))
