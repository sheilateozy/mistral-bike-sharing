"""Have Cloud SQL import a CSV file from a bucket itself: its managed import.

The laptop reaches the private database only through a `kubectl port-forward`
tunnel, which uploads about 100 KB a second. That is fine for one statement and
far too slow for millions of rows. So the rows travel another way: the file goes
to a bucket, and the database server reads it from there over Google's network.

What Google's docs say, and what this code does about it:

- only one import runs at a time on an instance, and none while a backup or
  another operation runs: the request is sent again while the API answers 409,
  up to a limit;
- an import is one transaction: a file is imported whole or not at all;
- the instance's own service account must be able to read the file
  (`roles/storage.objectViewer` on the bucket is enough);
- a `.gz` file is unpacked by the import.

Docs: https://cloud.google.com/sql/docs/postgres/import-export/import-export-csv
"""

import asyncio
import dataclasses
import http
import pathlib
from collections.abc import Sequence
from typing import Any, Protocol

import google.auth
import google.auth.transport.requests
import google.cloud.storage
import structlog

log = structlog.get_logger()

_API = "https://sqladmin.googleapis.com/v1"
_SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]
# Hex ASCII codes, as the API wants them: a double quote quotes a field and escapes itself.
_DOUBLE_QUOTE = "22"
_ANSWER_SECONDS = 60.0


class ImportFailedError(Exception):
    """Cloud SQL could not import the file, or the Admin API refused the request."""


class Response(Protocol):
    """The parts of an HTTP answer this module reads."""

    status_code: int
    text: str

    def json(self) -> Any:
        """The answer's JSON body."""
        ...


class AdminApi(Protocol):
    """An HTTP session that signs each request with Google credentials."""

    def request(self, method: str, url: str, **options: Any) -> Response:
        """Send one request and return the answer."""
        ...


class Bucket(Protocol):
    """Where the file waits for the database to read it."""

    def upload(self, file: pathlib.Path, name: str) -> None:
        """Put `file` in the bucket as `name`."""
        ...

    def delete(self, name: str) -> None:
        """Remove `name` from the bucket."""
        ...


class GcsBucket:
    """A Cloud Storage bucket, reached with the credentials of whoever runs the command."""

    def __init__(self, project: str, name: str) -> None:
        self._bucket = google.cloud.storage.Client(project=project).bucket(name)

    def upload(self, file: pathlib.Path, name: str) -> None:
        """Put `file` in the bucket as `name`, replacing an older upload of the same name."""
        self._bucket.blob(name).upload_from_filename(str(file))

    def delete(self, name: str) -> None:
        """Remove `name` from the bucket."""
        self._bucket.blob(name).delete()


@dataclasses.dataclass(frozen=True)
class Target:
    """Which database gets the import, and which bucket the file passes through."""

    project: str
    instance: str
    database: str
    bucket: str


def signed_session() -> AdminApi:
    """A session signed with the Application Default Credentials of whoever runs the command."""
    credentials, _ = google.auth.default(scopes=_SCOPES)
    return google.auth.transport.requests.AuthorizedSession(credentials)


class CloudSqlImporter:
    """Imports gzipped CSV files into tables of one Cloud SQL database, one file at a time."""

    def __init__(
        self,
        target: Target,
        *,
        api: AdminApi | None = None,
        bucket: Bucket | None = None,
        poll_seconds: float = 2.0,
        busy_tries: int = 180,
    ) -> None:
        self._target = target
        self._api = api or signed_session()
        self._bucket = bucket or GcsBucket(target.project, target.bucket)
        self._poll_seconds = poll_seconds
        # With the default pause, half an hour: longer than a backup of this database takes.
        self._busy_tries = busy_tries

    async def import_csv(self, file: pathlib.Path, table: str, columns: Sequence[str]) -> None:
        """Append the rows of `file` to `table`; the file's fields are `columns`, in order.

        Uploads the file, waits until Cloud SQL has imported it, and deletes the
        upload whether the import worked or not. Raises ImportFailedError with
        the database's own message when it didn't, or when the instance stays
        busy with other operations. If this process is stopped while it waits,
        the import may still finish on the server. Its rows are never merged:
        the next load empties the staging table, and the merge refuses to run
        unless the stage holds exactly the rows that load sent.
        """
        name = f"{table}/{file.name}"
        await asyncio.to_thread(self._bucket.upload, file, name)
        try:
            operation = await self._start(name, table, columns)
            while operation["status"] != "DONE":
                await asyncio.sleep(self._poll_seconds)
                url = f"{_API}/projects/{self._target.project}/operations/{operation['name']}"
                operation = self._body("GET", await self._send("GET", url))
            if "error" in operation:
                raise ImportFailedError(str(operation["error"]))
        finally:
            await asyncio.to_thread(self._bucket.delete, name)

    async def _start(self, name: str, table: str, columns: Sequence[str]) -> dict[str, Any]:
        """Ask for the import, waiting while the instance is busy with another operation."""
        target = self._target
        body = {
            "importContext": {
                "fileType": "CSV",
                "uri": f"gs://{target.bucket}/{name}",
                "database": target.database,
                "csvImportOptions": {
                    "table": table,
                    "columns": list(columns),
                    "quoteCharacter": _DOUBLE_QUOTE,
                    "escapeCharacter": _DOUBLE_QUOTE,
                },
            }
        }
        url = f"{_API}/projects/{target.project}/instances/{target.instance}/import"
        for _ in range(self._busy_tries):
            answer = await self._send("POST", url, json=body)
            if answer.status_code != http.HTTPStatus.CONFLICT:
                return self._body("POST", answer)
            log.info("import_waits_for_another_operation", table=table)
            await asyncio.sleep(self._poll_seconds * 5)
        raise ImportFailedError(f"the instance stayed busy for {self._busy_tries} tries")

    async def _send(self, method: str, url: str, **options: Any) -> Response:
        """One Admin API call, off the event loop."""
        return await asyncio.to_thread(
            self._api.request, method, url, timeout=_ANSWER_SECONDS, **options
        )

    @staticmethod
    def _body(method: str, answer: Response) -> dict[str, Any]:
        """The answer's JSON, or ImportFailedError for anything but a 200."""
        if answer.status_code != http.HTTPStatus.OK:
            raise ImportFailedError(f"{method} answered {answer.status_code}: {answer.text}")
        return answer.json()
