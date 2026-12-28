import base64
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import Resource, build

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
CREDENTIALS_FILE = Path("credentials/credentials.json")
TOKEN_FILE = Path("credentials/token.json")
OUTPUT_DIR = Path("output")


def get_gmail_service() -> Resource:
    """Authorize the user via OAuth 2.0 and return a Gmail API client."""
    creds: Credentials | None = None

    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(
                str(CREDENTIALS_FILE), SCOPES
            )
            creds = flow.run_local_server(port=0)

        TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")

    return build("gmail", "v1", credentials=creds)


def iter_attachment_parts(payload: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Recursively find all MIME parts that are attachments."""
    filename = payload.get("filename")
    body = payload.get("body", {})
    attachment_id = body.get("attachmentId")

    if filename and attachment_id:
        yield payload

    for part in payload.get("parts", []):
        yield from iter_attachment_parts(part)


def save_unique_file(directory: Path, filename: str, data: bytes) -> Path:
    """Save a file, appending a counter if the filename already exists."""
    safe_name = Path(filename).name
    target = directory / safe_name

    counter = 1
    while target.exists():
        target = directory / f"{Path(safe_name).stem}_{counter}{Path(safe_name).suffix}"
        counter += 1

    target.write_bytes(data)
    return target


def download_attachments_from_threads(
    service: Resource,
    thread_ids: list[str],
    output_dir: Path = OUTPUT_DIR,
) -> list[Path]:
    """Download all attachments from the specified thread IDs."""
    output_dir.mkdir(parents=True, exist_ok=True)
    saved_files: list[Path] = []

    for thread_id in thread_ids:
        thread = (
            service.users()
            .threads()
            .get(userId="me", id=thread_id, format="full")
            .execute()
        )

        for message in thread.get("messages", []):
            msg_id = message["id"]
            payload = message.get("payload", {})

            for part in iter_attachment_parts(payload):
                filename = part["filename"]
                att_id = part["body"]["attachmentId"]

                attachment = (
                    service.users()
                    .messages()
                    .attachments()
                    .get(userId="me", messageId=msg_id, id=att_id)
                    .execute()
                )

                # The Gmail API returns base64url-encoded data
                file_bytes = base64.urlsafe_b64decode(attachment["data"])
                saved_path = save_unique_file(output_dir, filename, file_bytes)
                saved_files.append(saved_path)
                print(f"Saved: {saved_path}")

    return saved_files


def find_thread_ids(service: Resource, query: str, max_results: int = 10) -> list[str]:
    """Return a list of thread IDs matching the Gmail search query."""
    response = (
        service.users()
        .threads()
        .list(userId="me", q=query, maxResults=max_results)
        .execute()
    )
    threads = response.get("threads", [])
    return [t["id"] for t in threads]


if __name__ == "__main__":
    service = get_gmail_service()

    # Example: find a thread with an attachment using a Gmail search query
    # (e.g., subject, sender, or text from the message body)
    query = "rfc822msgid:CAMVCkZrSS-HCyw_gHyrN01vyrKc=892+B=82FhQt+4P1a+iCLQ@mail.gmail.com"
    thread_ids = find_thread_ids(service, query=query)

    if not thread_ids:
        print("No matching threads found.")
    else:
        print(f"Matching threads: {thread_ids}")
        download_attachments_from_threads(service, thread_ids)