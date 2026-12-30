import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any


SAFE_FILENAME_CHARS = re.compile(r"[^A-Za-z0-9_.\-]")


class Transformer:

    # TODO: ignore other mimes than pdf, jpg, png, jpeg
    #  > this should be tested
    @classmethod
    def iter_attachment_parts(cls, payload: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """Recursively find all MIME parts that are attachments."""
        filename = payload.get("filename")
        body = payload.get("body", {})
        attachment_id = body.get("attachmentId")

        if filename and attachment_id:
            yield payload

        for part in payload.get("parts", []):
            yield from cls.iter_attachment_parts(part)

    @classmethod
    def get_thread_title(cls, thread: dict[str, Any]) -> str:
        """Return the thread's title, taken from the first message's Subject."""
        for message in thread.get("messages", []):
            for header in message.get("payload", {}).get("headers", []):
                if header.get("name", "").lower() == "subject":
                    return header.get("value", "")
        return ""

    @classmethod
    def sanitize_filename(cls, filename: str) -> str:
        """Replace characters outside [A-Za-z0-9_.-] with underscores."""
        name = Path(filename).name
        sanitized = SAFE_FILENAME_CHARS.sub("_", name)
        return sanitized or "_"
