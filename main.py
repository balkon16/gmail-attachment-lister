# TODO: make this script runnable in the future (e.g. given the last thread's timestamp)
# TODO: 15f922b0865d9a44 -> only one out of three images present -> single threadId mode
# TODO: make some test cases in the GMail inbox (save the threadIDs)

import argparse
import base64
import csv
import logging
import re
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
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
INPUT_DIR = Path("input")
VERIFIED_THREADS_FILE = INPUT_DIR / "verified_threads.txt"
THREAD_TITLES_FILE = INPUT_DIR / "thread_titles.csv"
MAX_NUM_RETRIES = 10
SAFE_FILENAME_CHARS = re.compile(r"[^A-Za-z0-9_.\-]")


logger = logging.getLogger(__name__)


def get_credentials() -> Credentials:
    """Authorize the user via OAuth 2.0 and return the credentials."""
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

    return creds


def build_service(creds: Credentials) -> Resource:
    """Build a Gmail API client from the given credentials.

    The returned Resource is not thread-safe; callers should use one
    service per thread.
    """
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


def load_verified_threads(path: Path = VERIFIED_THREADS_FILE) -> set[str]:
    """Load the set of thread IDs that were already fully processed."""
    if not path.exists():
        return set()
    return {line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}


def mark_thread_verified(thread_id: str, path: Path = VERIFIED_THREADS_FILE) -> None:
    """Record a thread ID as fully processed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(thread_id + "\n")


def get_thread_title(thread: dict[str, Any]) -> str:
    """Return the thread's title, taken from the first message's Subject."""
    for message in thread.get("messages", []):
        for header in message.get("payload", {}).get("headers", []):
            if header.get("name", "").lower() == "subject":
                return header.get("value", "")
    return ""


def save_thread_title(
    thread_id: str, title: str, path: Path = THREAD_TITLES_FILE
) -> None:
    """Append a threadId/threadName row to the titles CSV, creating it if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not path.exists()
    with path.open("a", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        if write_header:
            writer.writerow(["threadId", "threadName"])
        writer.writerow([thread_id, title])


def sanitize_filename(filename: str) -> str:
    """Replace characters outside [A-Za-z0-9_.-] with underscores."""
    name = Path(filename).name
    sanitized = SAFE_FILENAME_CHARS.sub("_", name)
    return sanitized or "_"


def save_file(directory: Path, filename: str, data: bytes) -> Path:
    """Save a file, overwriting it if it already exists."""
    target = directory / sanitize_filename(filename)
    target.write_bytes(data)
    return target


def download_thread_attachments(
    service: Resource,
    thread_id: str,
    output_dir: Path,
    saved_files: list[Path],
) -> dict[str, Any]:
    """Download all attachments from a single thread into ``output_dir``.

    Returns the fetched thread resource.
    """
    thread = (
        service.users()
        .threads()
        .get(userId="me", id=thread_id, format="full")
        .execute(num_retries=MAX_NUM_RETRIES)
    )

    thread_dir = output_dir / thread_id
    thread_dir.mkdir(parents=True, exist_ok=True)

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
                .execute(num_retries=MAX_NUM_RETRIES)
            )

            # The Gmail API returns base64url-encoded data
            file_bytes = base64.urlsafe_b64decode(attachment["data"])
            saved_path = save_file(thread_dir, filename, file_bytes)
            saved_files.append(saved_path)
            logger.info("Saved: %s", saved_path)

    return thread


def download_attachments_from_threads(
    creds: Credentials,
    thread_ids: list[str],
    output_dir: Path = OUTPUT_DIR,
    verified_file: Path = VERIFIED_THREADS_FILE,
    titles_file: Path = THREAD_TITLES_FILE,
    max_workers: int = 10,
) -> list[Path]:
    """Download all attachments from the specified thread IDs in parallel.

    Each worker thread lazily builds its own Gmail service, since
    googleapiclient Resources are not thread-safe.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    saved_files: list[Path] = []
    thread_local = threading.local()
    verified_lock = threading.Lock()
    counter_lock = threading.Lock()
    processed = 0
    total = len(thread_ids)

    def worker(thread_id: str) -> None:
        nonlocal processed
        service = getattr(thread_local, "service", None)
        if service is None:
            service = thread_local.service = build_service(creds)

        thread = download_thread_attachments(
            service, thread_id, output_dir, saved_files
        )

        with verified_lock:
            save_thread_title(thread_id, get_thread_title(thread), titles_file)
            mark_thread_verified(thread_id, verified_file)
        with counter_lock:
            processed += 1
            remaining = total - processed
        logger.info(
            "[%d/%d] Processed thread %s (%d left)",
            processed, total, thread_id, remaining,
        )

    with ThreadPoolExecutor(
        max_workers=max_workers, thread_name_prefix="worker"
    ) as executor:
        futures = {executor.submit(worker, tid): tid for tid in thread_ids}
        for future, tid in futures.items():
            try:
                future.result()
            except Exception:
                logger.exception("Failed to process thread %s", tid)

    return saved_files


def find_thread_ids(
    service: Resource,
    query: str,
    max_threads: int | None = None,
    skip_ids: set[str] | None = None,
) -> list[str]:
    """Return IDs of threads matching the Gmail search query (paginated).

    Threads present in ``skip_ids`` are excluded and do not count
    towards ``max_threads``.
    """
    skip_ids = skip_ids or set()
    thread_ids: list[str] = []
    page_token: str | None = None

    while True:
        if max_threads is not None and len(thread_ids) >= max_threads:
            break

        response = (
            service.users()
            .threads()
            .list(userId="me", q=query, maxResults=500, pageToken=page_token)
            .execute()
        )
        thread_ids.extend(
            t["id"] for t in response.get("threads", []) if t["id"] not in skip_ids
        )

        page_token = response.get("nextPageToken")
        if not page_token:
            break

    if max_threads is not None:
        thread_ids = thread_ids[:max_threads]
    return thread_ids


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download all attachments from Gmail threads matching a search."
    )
    parser.add_argument(
        "--max-threads",
        type=int,
        default=None,
        help="Maximum number of threads to search through (default: all).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=10,
        help="Number of parallel download workers (default: 10).",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging verbosity (default: INFO).",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    logging.basicConfig(
        level=args.log_level,
        format="%(asctime)s %(levelname)s [%(threadName)s] %(message)s",
        stream=sys.stdout,
    )
    creds = get_credentials()
    service = build_service(creds)

    verified_ids = load_verified_threads()
    logger.info("Skipping %d already verified threads.", len(verified_ids))

    # Search every thread that contains at least one attachment
    thread_ids = find_thread_ids(
        service,
        query="has:attachment",
        max_threads=args.max_threads,
        skip_ids=verified_ids,
    )

    if not thread_ids:
        logger.warning("No unprocessed threads with attachments found.")
    else:
        logger.info("Found %d new threads with attachments.", len(thread_ids))
        download_attachments_from_threads(
            creds, thread_ids, max_workers=args.workers
        )