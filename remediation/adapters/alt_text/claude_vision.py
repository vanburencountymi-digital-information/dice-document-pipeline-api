import base64
import hashlib

import anthropic
from anthropic.types import ImageBlockParam, MessageParam, TextBlockParam

from remediation.adapters.base import (
    AltText,
    AltTextClient,
    ImageMediaType,
    NoDescriptionError,
)

DEFAULT_MODEL = "claude-sonnet-5"
# A ceiling, not a target: it covers any thinking as well as the description, which the prompt
# keeps short. Too low and the reply is empty or cut off mid-sentence.
MAX_ALT_TEXT_TOKENS = 1024
# What the prompt asks Claude to answer for an image that carries no information.
DECORATIVE_REPLY = "Decorative image"
# Nothing about the document goes with the image, so a saved answer fits any document that
# has it (ADR 0054).
PROMPT = (
    "Write a concise alt text description for this image suitable for a screen "
    "reader. Keep it under 125 characters. If the image is purely decorative (a "
    f"rule, border, or background), respond with exactly: {DECORATIVE_REPLY}"
)


class ClaudeVisionClient(AltTextClient):
    """Wraps the Anthropic API to generate a WCAG-standard alt text description for one
    figure image (ADR 0005). Ported from v1's `_call_claude`, not redesigned.

    `api_key`/`model` are constructor args, not read from settings directly here — same
    pattern `OpenDataLoaderAdapter` uses for `hybrid_url` — so `AltTextService` stays the
    single place that knows about Django settings. The underlying `anthropic.Anthropic`
    client is built lazily on first `describe()` call, not in `__init__`: every pipeline
    step's `Service` is instantiated unconditionally before `RUN_ALT_TEXT` is checked
    (see `tasks.py`), so `__init__` must stay cheap even when this step is disabled.
    """

    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        self.api_key = api_key or ""
        self.model = model or DEFAULT_MODEL
        self._client: anthropic.Anthropic | None = None

    @property
    def name(self) -> str:
        return "Claude Vision Client"

    @property
    def version(self) -> str:
        """Returns: the model name and a hash of the prompt wording."""
        return f"{self.model}:{hashlib.sha256(PROMPT.encode()).hexdigest()[:16]}"

    def describe(
        self,
        image_bytes: bytes,
        *,
        media_type: ImageMediaType,
    ) -> AltText:
        if not self.api_key:
            self.raise_adapter_error("ANTHROPIC_API_KEY is not set")

        content: list[ImageBlockParam | TextBlockParam] = [
            ImageBlockParam(
                type="image",
                source={
                    "type": "base64",
                    "media_type": media_type,
                    "data": base64.standard_b64encode(image_bytes).decode(),
                },
            ),
            TextBlockParam(type="text", text=PROMPT),
        ]

        try:
            response = self._get_client().messages.create(
                model=self.model,
                max_tokens=MAX_ALT_TEXT_TOKENS,
                messages=[MessageParam(role="user", content=content)],
            )
        except Exception as exc:
            self.raise_adapter_error(f"Claude Vision request failed: {exc}")

        # The reply can open with a thinking block, so the text is not always the first one.
        text = next((block.text for block in response.content if block.type == "text"), "").strip()
        # Anything but "end_turn" means Claude did not finish (cut off at the token limit, or
        # refused), and half a sentence is not a description.
        if not text or response.stop_reason != "end_turn":
            raise NoDescriptionError(
                f"Claude Vision returned no complete description "
                f"(stop_reason: {response.stop_reason})"
            )
        if text.rstrip(".").casefold() == DECORATIVE_REPLY.casefold():
            return AltText(is_decorative=True)
        return AltText(text)

    def _get_client(self) -> anthropic.Anthropic:
        if self._client is None:
            self._client = anthropic.Anthropic(api_key=self.api_key)
        return self._client
