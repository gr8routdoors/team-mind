"""How ratings make up a record's score, and how much the score counts in a search."""

from team_mind_mcp.storage.records import Feedback, NearRecord

# The range of a rating, which is also the range of a score.
MIN_SCORE = -5.0
MAX_SCORE = 5.0

# How much a score counts against the distance, in a search by meaning.
SCORE_INFLUENCE = 0.1


def score_after(
    feedback: Feedback, score: float, earlier_ratings: int
) -> tuple[float, int]:
    """The score of a record after feedback, and how many ratings it has by then.

    The score is the average of its ratings. A record can start with a score, and the
    first rating is added to that. So after n ratings, their average has 1/n of the
    starting score on top. The first sum is held within the range as well, which can
    cut the starting score off. Feedback that is no rating leaves the score as it is.

    Args:
        feedback: The feedback that is given now.
        score: The score so far.
        earlier_ratings: How many ratings the record had before this feedback.
    """
    if not feedback.is_rating:
        return within_range(score), earlier_ratings
    ratings = earlier_ratings + 1
    if ratings == 1:
        return within_range(score + feedback.signal), ratings
    return within_range(score + (feedback.signal - score) / ratings), ratings


def rank_by_meaning(record: NearRecord) -> float:
    """Where a record belongs in a search by meaning. A lower rank is better.

    That is its distance, less a part of what time has left of its score.
    """
    left = score_left(record.score, record.age_in_days, record.half_life_days)
    return record.distance - left * SCORE_INFLUENCE


def score_left(score: float, age_in_days: float, half_life_days: float | None) -> float:
    """What time has left of a score, which is half of it after the half-life."""
    if half_life_days is None or half_life_days <= 0:
        return score
    return score * 0.5 ** (age_in_days / half_life_days)


def within_range(score: float) -> float:
    """The nearest number that a score can be."""
    return max(MIN_SCORE, min(MAX_SCORE, score))
