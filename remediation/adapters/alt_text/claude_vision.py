import base64
import hashlib
import json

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
# The only stop reason under which Claude said all it meant to.
FINISHED_STOP_REASON = "end_turn"
# Nothing about the document goes with the image, so a saved answer fits any document that
# has it (ADR 0054).
# A ticked box is as small as a bullet but carries an answer, so it must never be hidden
# (ADR 0053).
PROMPT = (
    "Write a concise alt text description for this image suitable for a screen "
    "reader. Keep it under 125 characters. If the image is purely decorative (a "
    "list bullet, rule, border, or background), set is_decorative to true and leave the "
    "description empty. A form control, such as a checkbox or radio button, "
    "ticked or empty, is never decorative: say which it is and its state."
)
# The reply is held to this shape, so "decorative" is a yes or no rather than a phrase to
# recognise among descriptions.
REPLY_SCHEMA = {
    "type": "object",
    "properties": {"is_decorative": {"type": "boolean"}, "description": {"type": "string"}},
    "required": ["is_decorative", "description"],
    "additionalProperties": False,
}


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
        """Returns: the model name and a hash of the prompt wording and reply shape."""
        asked = PROMPT + json.dumps(REPLY_SCHEMA, sort_keys=True)
        return f"{self.model}:{hashlib.sha256(asked.encode()).hexdigest()[:16]}"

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
                output_config={"format": {"type": "json_schema", "schema": REPLY_SCHEMA}},
            )
        except Exception as exc:
            self.raise_adapter_error(f"Claude Vision request failed: {exc}")

        # The reply can open with a thinking block, so the text is not always the first one.
        text = next((block.text for block in response.content if block.type == "text"), "").strip()
        # Anything but "end_turn" means Claude did not finish (cut off at the token limit, or
        # refused), and half a sentence is not a description.
        if not text or response.stop_reason != FINISHED_STOP_REASON:
            raise NoDescriptionError(
                f"Claude Vision returned no complete description "
                f"(stop_reason: {response.stop_reason})"
            )
        return self._parse(text)

    def _parse(self, text: str) -> AltText:
        """Takes: a finished reply's text. Returns: the alt text it states. Raises
        `NoDescriptionError` if it states neither a description nor "decorative".
        """
        try:
            reply = json.loads(text)
            # Only a real yes or no: "false" is truthy, and must not hide an image.
            if not isinstance(reply["is_decorative"], bool):
                raise TypeError("is_decorative is not a boolean")
            if reply["is_decorative"]:
                return AltText(is_decorative=True)
            description = reply["description"].strip()
            # Postgres stores neither a null character nor half of a surrogate pair.
            if "\x00" in description:
                raise ValueError("null character")
            description.encode()
            return AltText(description)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise NoDescriptionError(
                f"Claude Vision returned no usable description (stop_reason: {FINISHED_STOP_REASON}): {exc}"
            ) from exc

    def _get_client(self) -> anthropic.Anthropic:
        if self._client is None:
            self._client = anthropic.Anthropic(api_key=self.api_key)
        return self._client
