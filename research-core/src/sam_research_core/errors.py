"""Domain exceptions with fail-closed semantics."""


class ResearchCoreError(Exception):
    """Base exception for research-core failures."""


class SchemaError(ResearchCoreError):
    """A record does not conform to the versioned schema."""


class DataQualityError(ResearchCoreError):
    """One or more facts failed a quality invariant."""


class ManifestError(ResearchCoreError):
    """The published snapshot manifest is missing or invalid."""


class IntegrityError(ResearchCoreError):
    """An immutable artifact no longer matches its digest."""

