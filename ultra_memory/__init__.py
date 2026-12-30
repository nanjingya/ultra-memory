"""ultra-memory v5.3 — Cross-Agent Local Cognitive Memory System."""

__version__ = "5.3.0"

from .engine import MemoryEngine
from .integrations import UltraMemoryLangChain, UltraMemoryLangGraphStore, UltraMemoryToolkit
from .scope import detect_scope, normalize_scope
from .store import MemoryRecord, MemoryStore

__all__ = [
    "__version__",
    "detect_scope",
    "normalize_scope",
    "MemoryStore",
    "MemoryRecord",
    "MemoryEngine",
    "UltraMemoryToolkit",
    "UltraMemoryLangChain",
    "UltraMemoryLangGraphStore",
]
