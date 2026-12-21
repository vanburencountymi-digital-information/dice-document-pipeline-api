import shutil
import tempfile
from typing import BinaryIO

from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, SuspiciousOperation
from django.core.files.storage import Storage
from storages.backends.s3 import S3Storage

from backfill.adapters.base import INVALID_KEY_REASON, FileReaderAdapter, FileReadError

# Small PDFs stay in memory; bigger ones spill to disk, so one large file cannot use up the
# computer's memory during an overnight run.
_SPOOL_BYTES = 32 * 1024 * 1024

# Read from the environment only, and never falling back to the production `S3_*` settings:
# this is a separate read-only key for the bucket the PDFs are read from (ADR 0046).
# One place maps each `S3Storage` option to its setting, so the required check, the options
# and the test that compares them with `settings.py` cannot drift apart.
_REQUIRED_OPTIONS = {
    "bucket_name": "BACKFILL_S3_BUCKET_NAME",
    "endpoint_url": "BACKFILL_S3_ENDPOINT_URL",
    "access_key": "BACKFILL_S3_ACCESS_KEY",
    "secret_key": "BACKFILL_S3_SECRET_KEY",
}
# Optional: boto's own defaults apply when empty. R2 and Garage want "path" addressing.
_OPTIONAL_OPTIONS = {
    "region_name": "BACKFILL_S3_REGION_NAME",
    "addressing_style": "BACKFILL_S3_ADDRESSING_STYLE",
}
REQUIRED_SETTING_NAMES = frozenset(_REQUIRED_OPTIONS.values())
SETTING_NAMES = REQUIRED_SETTING_NAMES | frozenset(_OPTIONAL_OPTIONS.values())


class S3Adapter(FileReaderAdapter):
    """Reads manifest keys from the bucket the PDFs are being backfilled FROM (the WordPress
    site's), through django-storages. Not the pipeline's own storage (`default_storage`,
    the `S3_*` settings): this uses its own read-only `BACKFILL_S3_*` key."""

    def __init__(self, storage: Storage | None = None) -> None:
        """Takes: an optional storage (tests inject one). Without it, builds a read-only
        `S3Storage` from the `BACKFILL_S3_*` settings and raises `ImproperlyConfigured`
        if a required one is empty."""
        self._storage = storage or self._build_storage()

    @property
    def name(self) -> str:
        return "S3 Adapter"

    @staticmethod
    def _build_storage() -> S3Storage:
        """Returns: an `S3Storage` for the source bucket, from `BACKFILL_S3_*` only.
        Raises `ImproperlyConfigured` if a required setting is empty."""
        missing = sorted(name for name in REQUIRED_SETTING_NAMES if not getattr(settings, name))
        if missing:
            raise ImproperlyConfigured(f"Set {', '.join(missing)} to read from S3.")
        options = {**_REQUIRED_OPTIONS, **_OPTIONAL_OPTIONS}
        values = {option: getattr(settings, name) for option, name in options.items()}
        return S3Storage(**{option: value for option, value in values.items() if value})

    def _open(self, key: str) -> BinaryIO:
        """Takes: an object key. Returns: a local copy of the object, open for reading.
        Raises: `FileReadError` with a short reason. boto3's own message can contain
        the endpoint URL and bucket, so it is never passed on. Any other error (a bug,
        Ctrl-C) propagates unchanged."""
        try:
            return self._download(key)
        except FileNotFoundError:
            raise FileReadError("Object not found in the source bucket.") from None
        except SuspiciousOperation:
            raise FileReadError(INVALID_KEY_REASON) from None
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code", "unknown")
            raise FileReadError(f"Source bucket refused the read ({code}).") from None
        except BotoCoreError:
            raise FileReadError("Could not reach the source bucket.") from None

    def _download(self, key: str) -> BinaryIO:
        """Takes: an object key. Returns: a local copy of it, rewound. Closes the copy if
        anything fails, so no temporary file is left behind.

        The object is copied, not streamed, because django-storages only checks that it
        exists on open and downloads the body on the first read; a network failure then
        would escape the caller's error handling as raw boto text."""
        # Returned open on purpose (the caller closes it), so no `with` here: that would close
        # the copy before anyone could read it.
        copy = tempfile.SpooledTemporaryFile(max_size=_SPOOL_BYTES)  # noqa: SIM115
        try:
            with self._storage.open(key, "rb") as remote:
                shutil.copyfileobj(remote, copy)
            copy.seek(0)
            # A spooled file is readable and seekable like BinaryIO, but typeshed types it
            # differently, hence the ignore.
            return copy  # type: ignore[return-value]
        except BaseException:
            copy.close()
            raise
