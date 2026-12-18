"""Routing typed replies to the question a turn is waiting on.

When EpidBot asks a clarifying question, the user can answer with the
controls or — for a single question — by typing in the same conversation.
The chat listener hands typed messages here while a question is open.
"""

from collections.abc import Callable

from ..store.repository import ConversationKey

#: Returns True when the text was accepted as the answer.
TextAnswer = Callable[[str], bool]


class PendingQuestions:
    def __init__(self) -> None:
        self._waiters: dict[ConversationKey, TextAnswer] = {}

    def open(self, key: ConversationKey, accept: TextAnswer) -> None:
        self._waiters[key] = accept

    def close(self, key: ConversationKey) -> None:
        self._waiters.pop(key, None)

    def is_pending(self, key: ConversationKey) -> bool:
        return key in self._waiters

    def submit_text(self, key: ConversationKey, text: str) -> bool:
        """Offer a typed message as the answer; False if nobody is waiting."""
        accept = self._waiters.get(key)
        if accept is None or not accept(text):
            return False
        # Answered: anything typed next is a new question, not another answer.
        self._waiters.pop(key, None)
        return True


__all__ = ["PendingQuestions", "TextAnswer"]
