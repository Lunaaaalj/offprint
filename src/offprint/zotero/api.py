"""Write back to Zotero through its Web API: a tag on the item, and the book as an attachment.

Zotero's own database is never written to. The change reaches the desktop app when it syncs.
https://www.zotero.org/support/dev/web_api/v3/file_upload
"""

import hashlib
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Self
from urllib.parse import urlsplit

import httpx

from offprint import __version__
from offprint.sources.http import PROJECT_URL
from offprint.zotero.errors import ZoteroApiError

API_URL = "https://api.zotero.org"
TAG_PREFIX = "offprint:"
_STATUS_TAGS = frozenset({f"{TAG_PREFIX}sent", f"{TAG_PREFIX}review"})
_TIMEOUT = httpx.Timeout(60.0, connect=10.0)
_TRIES = 3
_MAX_WAIT = 60.0
"""Longer waits are for the next pass."""
EPUB_TYPE = "application/epub+zip"


class ZoteroApi:
    """One user's library, seen with one key."""

    def __init__(
        self,
        key: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._key = key
        self._sleep = sleep
        self._user: int | None = None
        self._client = httpx.Client(
            headers={"User-Agent": f"offprint/{__version__} ({PROJECT_URL})"},
            timeout=_TIMEOUT,
            transport=transport,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self._client.close()

    # Requests

    def _call(self, method: str, path: str, *, ok: tuple[int, ...], **options: Any) -> Any:
        """A request to the API itself, with the key. Waits when Zotero asks, within reason."""
        headers = {
            "Zotero-API-Version": "3",
            "Zotero-API-Key": self._key,
            **options.pop("headers", {}),
        }
        for attempt in range(1, _TRIES + 1):
            try:
                response = self._client.request(
                    method, f"{API_URL}{path}", headers=headers, **options
                )
            except httpx.ProtocolError as error:
                # Its text can quote the request, and the key with it.
                raise ZoteroApiError(f"couldn't talk to Zotero ({type(error).__name__})") from None
            except httpx.HTTPError as error:
                raise ZoteroApiError(f"couldn't reach Zotero: {error}") from None
            wait = _seconds(response.headers.get("Retry-After"))
            if response.status_code in (429, 503) and attempt < _TRIES:
                wait = wait if wait is not None else 2.0**attempt
                if wait <= _MAX_WAIT:
                    self._sleep(wait)
                    continue
            backoff = _seconds(response.headers.get("Backoff"))
            if backoff:
                self._sleep(min(backoff, _MAX_WAIT))
            if response.status_code not in ok:
                raise ZoteroApiError(_explain(response, path), response.status_code)
            return response
        raise AssertionError("unreachable")

    def _json(self, method: str, path: str, **options: Any) -> Any:
        """A request whose answer is JSON, as every one of Zotero's should be."""
        response = self._call(method, path, ok=(200,), **options)
        try:
            return response.json()
        except ValueError:
            raise ZoteroApiError("Zotero's answer wasn't JSON", response.status_code) from None

    def user(self) -> int:
        """The key's owner. Raises if the key can't write, before anything is half done."""
        if self._user is None:
            data = self._json("GET", "/keys/current")
            if not data.get("access", {}).get("user", {}).get("write"):
                raise ZoteroApiError("the Zotero key can't write: allow it at zotero.org/settings")
            self._user = int(data["userID"])
        return self._user

    def _items(self, *parts: str) -> str:
        return "/".join((f"/users/{self.user()}/items", *parts))

    # What `watch` writes

    def set_status(self, item: str, status: str | None) -> None:
        """Tag an item `offprint:sent` or `offprint:review`, or neither. Keeps its other tags."""
        for attempt in range(1, _TRIES + 1):
            data = self._json("GET", self._items(item))["data"]
            tags = data.get("tags", [])
            changed = [tag for tag in tags if tag.get("tag") not in _STATUS_TAGS]
            if status is not None:
                changed.append({"tag": TAG_PREFIX + status})
            if [tag.get("tag") for tag in tags] == [tag.get("tag") for tag in changed]:
                return
            # A PATCH replaces the whole list, so it only goes through if nobody changed the item.
            response = self._call(
                "PATCH",
                self._items(item),
                ok=(204, 412) if attempt < _TRIES else (204,),
                headers={"If-Unmodified-Since-Version": str(data["version"])},
                json={"tags": changed},
            )
            if response.status_code == 204:
                return

    def create_attachment(self, parent: str, name: str, content_type: str) -> str:
        """Make an empty attachment under an item, for `upload` to fill. Returns its key.

        If an earlier try made one and its answer got lost, that's the one.
        """
        children = self._json("GET", self._items(parent, "children"), params={"limit": "100"})
        for child in children:
            data = child.get("data", {})
            # The title too: the user's own copy can have the name, and be waiting for its file.
            ours = data.get("filename") == name and data.get("title") == name
            if ours and data.get("linkMode") == "imported_file" and not data.get("md5"):
                return str(data["key"])
        template = {
            "itemType": "attachment",
            "parentItem": parent,
            "linkMode": "imported_file",
            "title": name,
            "contentType": content_type,
            "filename": name,
            "tags": [],
        }
        # If an answer gets lost and the request is repeated, the token stops a second attachment.
        token = {"Zotero-Write-Token": uuid.uuid4().hex}
        result = self._json("POST", self._items(), headers=token, json=[template])
        created = result.get("success", {}).get("0")
        if not isinstance(created, str):
            failed = result.get("failed", {}).get("0", {})
            reason = failed.get("message", "no reason given")
            raise ZoteroApiError(
                f"Zotero didn't create the attachment: {reason}", failed.get("code")
            )
        return created

    def upload(self, attachment: str, file: Path) -> None:
        """Give an attachment its file. Safe to repeat: a file that is there already is fine."""
        data = file.read_bytes()
        path = self._items(attachment, "file")
        new = {"If-None-Match": "*"}
        form = {
            "md5": hashlib.md5(data, usedforsecurity=False).hexdigest(),
            "filename": file.name,
            "filesize": str(len(data)),
            "mtime": str(file.stat().st_mtime_ns // 1_000_000),
        }
        # 412 means that the attachment has a file: an earlier try got further than it knew.
        response = self._call("POST", path, ok=(200, 412), headers=new, data=form)
        if response.status_code == 412 or response.json().get("exists"):
            return
        target = response.json()
        if urlsplit(target["url"]).scheme != "https":
            raise ZoteroApiError(f"Zotero gave an upload address that isn't https: {target['url']}")
        body = target["prefix"].encode() + data + target["suffix"].encode()
        try:
            # Somewhere else, Zotero's storage: the key doesn't go there.
            sent = self._client.post(
                target["url"], content=body, headers={"Content-Type": target["contentType"]}
            )
        except httpx.HTTPError as error:
            raise ZoteroApiError(f"couldn't upload {file.name}: {error}") from None
        if sent.status_code != 201:
            raise ZoteroApiError(
                f"the upload of {file.name} answered HTTP {sent.status_code}", sent.status_code
            )
        self._call("POST", path, ok=(204,), headers=new, data={"upload": target["uploadKey"]})


def _seconds(value: str | None) -> float | None:
    try:
        return max(float(value), 0.0) if value is not None else None
    except ValueError:
        return None


_REASONS = {
    403: "the Zotero key isn't valid, or can't do this",
    404: "Zotero's server doesn't have the item yet: sync Zotero",
    409: "the Zotero library is locked",
    412: "the item keeps changing in Zotero",
    413: "the Zotero storage is full",
}


def _explain(response: httpx.Response, path: str) -> str:
    status = response.status_code
    return _REASONS.get(status, f"Zotero answered HTTP {status} to {path}")
