"""Token and timeout budget management per attempt."""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class AttemptBudget:
    token_budget: int = 80000
    timeout_seconds: int = 300
    tokens_used: int = 0
    start_time: float = field(default_factory=time.time)

    def record_tokens(self, count: int) -> None:
        self.tokens_used += count

    @property
    def remaining_tokens(self) -> int:
        return max(0, self.token_budget - self.tokens_used)

    @property
    def is_token_exhausted(self) -> bool:
        return self.tokens_used >= self.token_budget

    @property
    def elapsed_seconds(self) -> float:
        return time.time() - self.start_time

    @property
    def elapsed_ms(self) -> int:
        return int(self.elapsed_seconds * 1000)

    @property
    def is_timed_out(self) -> bool:
        return self.elapsed_seconds >= self.timeout_seconds

    @property
    def is_exhausted(self) -> bool:
        return self.is_token_exhausted or self.is_timed_out

    def reserve(self, tokens: int, seconds: float) -> ReservedBudget:
        """Visão deste orçamento que para antes, deixando ``tokens``/``seconds`` livres (D71)."""
        return ReservedBudget(self, tokens, seconds)


class ReservedBudget:
    """Orçamento com teto menor que compartilha os contadores do original (D71).

    O orçamento só é checado antes de cada turno; por isso a visão para quando o saldo
    acima da reserva não cobre o custo do último turno, e não só quando chega a zero.
    """

    def __init__(self, parent: AttemptBudget, tokens: int, seconds: float) -> None:
        self.parent = parent
        self.reserved_tokens = tokens
        self.reserved_seconds = seconds
        self.last_turn_tokens = 0

    def record_tokens(self, count: int) -> None:
        self.parent.record_tokens(count)
        self.last_turn_tokens = count

    @property
    def is_token_exhausted(self) -> bool:
        available = self.parent.remaining_tokens - self.reserved_tokens
        return available <= 0 or available < self.last_turn_tokens

    @property
    def is_timed_out(self) -> bool:
        return self.parent.elapsed_seconds >= self.parent.timeout_seconds - self.reserved_seconds

    @property
    def is_exhausted(self) -> bool:
        return self.is_token_exhausted or self.is_timed_out
