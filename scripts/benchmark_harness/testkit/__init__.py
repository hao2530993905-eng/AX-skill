"""Candidate C blackbox pytest testing toolkit integrated into benchmark-harness."""

from . import ax_helpers, verifier_helpers
from .ax_helpers import dump_ax_snapshot
from .gold_bridge import BLACKBOX_STATUSES, GoldContext, summarize_blackbox_results
from .verifier_helpers import eventually, wait_until

try:
    from . import plugin
    from .plugin import mark_blocked, mark_invalid
except ImportError:  # pragma: no cover - optional pytest dependency
    plugin = None  # type: ignore[assignment]
    mark_blocked = None  # type: ignore[assignment]
    mark_invalid = None  # type: ignore[assignment]

__all__ = [
    "BLACKBOX_STATUSES",
    "GoldContext",
    "ax_helpers",
    "dump_ax_snapshot",
    "eventually",
    "mark_blocked",
    "mark_invalid",
    "plugin",
    "summarize_blackbox_results",
    "verifier_helpers",
    "wait_until",
]
