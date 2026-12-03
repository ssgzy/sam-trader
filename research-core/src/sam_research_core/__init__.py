"""Sam Trader's immutable Phase 4 research data core."""

from .reader import ResearchStore
from .staging import StagingConsumer
from .storage import FactWriter, SnapshotMaterializer

__all__ = ["FactWriter", "ResearchStore", "SnapshotMaterializer", "StagingConsumer"]
__version__ = "0.1.0"
