"""Why an import stopped (ADR 0048). Each message is plain English and the import has
changed nothing when one is raised."""


class ImportFailed(Exception):
    """The import stopped and changed nothing. The message says why, in plain words."""


class ImportRefused(ImportFailed):
    """The bundle cannot be loaded into this database as it stands."""


class ImportConflict(ImportFailed):
    """A document gained an attempt while the import was running, so the plan no longer holds."""
