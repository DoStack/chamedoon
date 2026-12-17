"""A/B assignment: which text (1 or 2) and which hour (12:00 or 20:00 local) a post gets.

Balanced inside each channel and post type: the new post takes the (text, hour) cell with the fewest earlier posts, so the two
texts and the two hours stay level and no hour is tied to one text. One channel post carries one text.
"""

from __future__ import annotations

from home.models import FeedPostStatus, HomeChannel, HomeFeedPost

HOURS = (12, 20)
# Tie order: text 1 at noon first, then the opposite hour with the other text, so a pair of posts already crosses both.
CELLS = ((1, 12), (2, 20), (2, 12), (1, 20))
COUNTED = (FeedPostStatus.DRAFT, FeedPostStatus.ASKED, FeedPostStatus.APPROVED, FeedPostStatus.SENT)


def assign(channel: HomeChannel, kind: str) -> tuple[int, int]:
    """(version, hour) for the next post of this kind in this channel."""
    counts = {cell: 0 for cell in CELLS}
    for version, hour in HomeFeedPost.objects.filter(channel=channel, kind=kind, status__in=COUNTED).values_list("version", "hour"):
        if (version, hour) in counts:
            counts[(version, hour)] += 1
    return min(CELLS, key=lambda cell: (counts[cell], CELLS.index(cell)))
