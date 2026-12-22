from importlib import metadata

# The pip package that runs OCR. Its version is recorded in every export bundle (ADR 0047).
OCR_PACKAGE_NAME = "opendataloader-pdf"


def installed_version(package: str) -> str:
    """Takes: a pip package name. Returns: its installed version, or "" if it is not installed."""
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return ""
