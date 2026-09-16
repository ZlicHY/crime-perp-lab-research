from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Optional, Sequence, Union

from crime_perp_lab.domain.models import AlignedMarketFrame
from crime_perp_lab.core.hashing import config_hash


@dataclass(frozen=True)
class SignalEvent:
    symbol: str
    strategy_id: str
    research_name: str
    regime_score: float
    trigger_ts: int
    entry_reference: float
    stop_rule: str
    trail_rule: str
    max_hold_minutes: int
    reason_codes: tuple[str, ...]
    side: str = "short"                       # "long" | "short"; default = crime-short back-compat
    metadata: Dict[str, Union[float, str]] = field(default_factory=dict)


class SignalStrategy(ABC):
    strategy_id: str
    research_name: str
    IMPL_VERSION: str = "1"

    # Declares whether this strategy needs open-interest data on the bar it
    # evaluates. Default False: a strategy that does not override this must
    # not be reported "not ready" for a data dimension it never reads.
    # A strategy whose own requirement is configurable (e.g. a config flag
    # that can disable an OI gate per instance) should expose this as a
    # property reading that config, not a fixed class attribute, so it
    # reflects what this particular instance actually needs.
    requires_open_interest: bool = False

    @abstractmethod
    def evaluate(
        self,
        frames: Sequence[AlignedMarketFrame],
        index: int,
        regime_score: float,
    ) -> Optional[SignalEvent]:
        raise NotImplementedError

    def get_config_dict(self) -> dict[str, Any]:
        """Return the strategy config as a plain dict for hashing.

        Subclasses with a ``config`` attribute (dataclass) get it
        automatically.  Override if your config is stored differently.
        """
        cfg = getattr(self, "config", None)
        if cfg is not None and hasattr(cfg, "__dataclass_fields__"):
            return asdict(cfg)
        return {}

    def get_config_hash(self) -> str:
        """12-char hex hash of the config dict."""
        return config_hash(self.get_config_dict())
