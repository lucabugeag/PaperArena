"""PaperArena: offline, long-only, whole-share paper-trading simulator.

Paper money only. Nothing here connects to a broker or the network.
"""
from .money import D
from .core import Account, FeePolicy, Order, EngineError, StaleQuoteError

__all__ = ["D", "Account", "FeePolicy", "Order", "EngineError", "StaleQuoteError"]
__version__ = "1.0.0rc2"
