# Licensed under the MIT License.
# Violet Music


import random
from collections import defaultdict, deque
from typing import Union

from ._dataclass import Media, Track

MediaItem = Union[Media, Track]


class Queue:
    def __init__(self):
        self.queues: dict[int, deque[MediaItem]] = defaultdict(deque)

    def add(self, chat_id: int, item: MediaItem) -> int:
        """Add an item to the queue and return its position (1-based)."""
        self.queues[chat_id].append(item)
        return len(self.queues[chat_id]) - 1

    def check_item(self, chat_id: int, item_id: str) -> tuple[int, MediaItem | None]:
        """Check if an item with the given ID exists in the queue."""
        pos, track = next(
            (
                (i, track)
                for i, track in enumerate(list(self.queues[chat_id]))
                if track.id == item_id
            ),
            (-1, None),
        )
        return pos, track

    def force_add(
        self, chat_id: int, item: MediaItem, remove: int | bool = False
    ) -> None:
        """Replace the currently playing item with a new one."""
        self.remove_current(chat_id)
        self.queues[chat_id].appendleft(item)
        if remove:
            self.queues[chat_id].rotate(-remove)
            self.queues[chat_id].popleft()
            self.queues[chat_id].rotate(remove)

    def get_current(self, chat_id: int) -> MediaItem | None:
        """Return the currently playing item (first in queue), if any."""
        return self.queues[chat_id][0] if self.queues[chat_id] else None

    def get_next(self, chat_id: int, check: bool = False) -> MediaItem | None:
        """Remove current item and return the next one, or None if empty."""
        if not self.queues[chat_id]:
            return None
        if check:
            return self.queues[chat_id][1] if len(self.queues[chat_id]) > 1 else None

        self.queues[chat_id].popleft()
        return self.queues[chat_id][0] if self.queues[chat_id] else None

    def get_queue(self, chat_id: int) -> list[MediaItem]:
        """Return the full queue including the currently playing item."""
        return list(self.queues[chat_id])

    def remove_current(self, chat_id: int) -> None:
        """Remove the currently playing item only (if exists)."""
        if self.queues[chat_id]:
            self.queues[chat_id].popleft()

    def clear(self, chat_id: int) -> None:
        """Clear the entire queue."""
        self.queues[chat_id].clear()

    def shuffle(self, chat_id: int) -> int:
        """Shuffle upcoming items in-place while preserving the currently playing track."""
        q = self.queues[chat_id]
        if len(q) <= 2:
            return max(0, len(q) - 1)
        current = q[0]
        upcoming = list(q)[1:]
        random.shuffle(upcoming)
        self.queues[chat_id] = deque([current, *upcoming])
        return len(upcoming)

    def clear_upcoming(self, chat_id: int) -> list[MediaItem]:
        """Remove all upcoming items (index >= 1) while keeping index 0 playing."""
        q = self.queues[chat_id]
        if len(q) <= 1:
            return []
        current = q[0]
        removed = list(q)[1:]
        self.queues[chat_id] = deque([current])
        return removed

    def jump_to(self, chat_id: int, position: int) -> tuple[MediaItem | None, list[MediaItem]]:
        """Prepare queue to jump to 1-based position (>= 2), returning (target, skipped_items)."""
        q = self.queues[chat_id]
        idx = position - 1
        if position < 2 or idx >= len(q):
            return None, []
        current = q[0]
        items = list(q)
        skipped = items[1:idx]
        remaining = items[idx:]
        self.queues[chat_id] = deque([current, *remaining])
        return remaining[0], skipped
