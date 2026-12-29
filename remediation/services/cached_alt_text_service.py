import hashlib

from common.db import retry_on_lost_connection
from remediation.adapters.base import AltText, AltTextClient, FigureCandidate
from remediation.models import CachedAltText, Remediation


class CachedAltTextService:
    """Describes figures, reusing an account's earlier answer for the same image instead of
    paying for it again (ADR 0054).
    """

    def __init__(self, client: AltTextClient) -> None:
        self.client = client

    def describe(self, remediation: Remediation, candidate: FigureCandidate) -> AltText:
        """Takes: the remediation and a figure. Returns: the saved
        or newly asked alt text. Raises what the client raises; a failure is not saved.
        """
        # A page render stands in for one figure among others, so it isn't worth keeping.
        if candidate.is_page_render:
            return self._ask(candidate)

        key = {
            "service_account_id": remediation.service_account_id,
            "image_hash": hashlib.sha256(candidate.image_bytes).hexdigest(),
            "client_version": self.client.version,
        }
        return self._find(key) or self._save(key, self._ask(candidate))

    # Only the two queries are retried: retrying here never asks the client again.
    @retry_on_lost_connection
    def _find(self, key: dict) -> AltText | None:
        """Takes: what identifies a saved row. Returns: its alt text, or None."""
        saved = CachedAltText.objects.filter(**key).first()
        return None if saved is None else AltText(saved.alt_text, is_decorative=saved.is_decorative)

    @retry_on_lost_connection
    def _save(self, key: dict, answer: AltText) -> AltText:
        """Takes: what identifies the row and the client's alt text. Returns: what is now
        saved, which is another worker's if they saved this image first: every document
        must get what later ones will.
        """
        saved, _ = CachedAltText.objects.get_or_create(
            **key, defaults={"alt_text": answer.text, "is_decorative": answer.is_decorative}
        )
        return AltText(saved.alt_text, is_decorative=saved.is_decorative)

    def _ask(self, candidate: FigureCandidate) -> AltText:
        """Takes: a figure. Returns: the client's alt text, without
        looking in or adding to the cache.
        """
        return self.client.describe(
            candidate.image_bytes,
            media_type=candidate.media_type,
        )
