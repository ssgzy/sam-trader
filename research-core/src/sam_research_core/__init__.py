"""Sam Trader's immutable Phase 4 research data core."""

from .compaction import CompactionPolicy, CompactionSummary, FactCompactor
from .reader import ResearchStore
from .staging import StagingConsumer
from .storage import FactWriter, SnapshotMaterializer

__all__ = [
    "CompactionPolicy",
    "CompactionSummary",
    "FactCompactor",
    "FactWriter",
    "ResearchStore",
    "SnapshotMaterializer",
    "StagingConsumer",
]
__version__ = "0.1.0"
