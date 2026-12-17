"""ultra-memory v5.0 — Cross-Agent Local Cognitive Memory System."""

__version__ = "5.0.0"

from .scope import detect_scope, normalize_scope
from .store import MemoryStore, MemoryRecord
from .engine import MemoryEngine

__all__ = [
    "__version__",
    "detect_scope",
    "normalize_scope",
    "MemoryStore",
    "MemoryRecord",
    "MemoryEngine",
]
