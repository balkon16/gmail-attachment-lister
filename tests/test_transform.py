import pytest

from src.modules.transform import Transformer


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("invoice-2026_12.pdf", "invoice-2026_12.pdf"),
        ("invoice (final).pdf", "invoice__final_.pdf"),
        ("folder/invoice.pdf", "invoice.pdf"),
        ("", "_"),
    ],
)
def test_sanitize_filename(filename: str, expected: str) -> None:
    assert Transformer.sanitize_filename(filename) == expected


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"parts": []},
        {"filename": "file.pdf"},
        {"body": {"attachmentId": "attachment-1"}},
        {"filename": "", "body": {"attachmentId": "attachment-1"}},
        {"filename": "file.pdf", "body": {}},
        {"filename": "file.pdf", "body": {"attachmentId": ""}},
        {"filename": "file.pdf", "body": {"data": "aGVsbG8="}},
    ],
)
def test_iter_attachment_parts_skips_non_attachments(payload):
    assert list(Transformer.iter_attachment_parts(payload)) == []


@pytest.mark.parametrize("mime_type", ["application/pdf", "image/png", "text/plain"])
def test_iter_attachment_parts_yields_root_attachment(mime_type):
    payload = {
        "filename": "file.pdf",
        "mimeType": mime_type,
        "body": {"attachmentId": "attachment-1"},
    }

    parts = list(Transformer.iter_attachment_parts(payload))

    assert len(parts) == 1
    assert parts[0] is payload


def test_iter_attachment_parts_recurses_in_depth_first_order():
    nested = {"filename": "nested.png", "body": {"attachmentId": "nested"}}
    first = {
        "filename": "first.pdf",
        "body": {"attachmentId": "first"},
        "parts": [nested],
    }
    last = {"filename": "last.jpg", "body": {"attachmentId": "last"}}
    payload = {
        "mimeType": "multipart/mixed",
        "parts": [
            {"mimeType": "text/plain", "body": {"data": "aGVsbG8="}},
            {"mimeType": "multipart/related", "parts": [first]},
            last,
        ],
    }

    parts = list(Transformer.iter_attachment_parts(payload))

    assert parts == [first, nested, last]
    assert all(actual is expected for actual, expected in zip(parts, [first, nested, last]))


@pytest.mark.parametrize(
    ("thread", "expected"),
    [
        ({}, ""),
        ({"messages": [{}]}, ""),
        ({"messages": [{"payload": {"headers": [{"name": "sUbJeCt", "value": "Title"}]}}]}, "Title"),
        ({"messages": [{"payload": {"headers": [{"name": "Subject"}]}}]}, ""),
    ],
)
def test_get_thread_title(thread, expected):
    assert Transformer.get_thread_title(thread) == expected