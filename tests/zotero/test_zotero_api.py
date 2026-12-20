"""Writing back through a fake of Zotero's Web API that follows its documented rules."""

import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from offprint.zotero import ZoteroApi, ZoteroApiError

ITEM = "AAAAAAAA"


class FakeZotero:
    """One library with one item, and a storage host that must never see the key."""

    def __init__(self) -> None:
        self.tags: list[dict] = [{"tag": "mine"}, {"tag": "auto", "type": 1}]
        self.version = 7
        self.files: dict[str, bytes] = {}
        self.attachments: dict[str, dict] = {}
        self.uploads: dict[str, tuple[str, bytes]] = {}
        self.write = True
        self.fail: dict[tuple[str, str], list[httpx.Response]] = {}
        self.log: list[str] = []
        self.waits: list[float] = []
        self.before_patch = lambda: None

    def api(self) -> ZoteroApi:
        return ZoteroApi(
            "secret", transport=httpx.MockTransport(self.handle), sleep=self.waits.append
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.log.append(f"{request.method} {request.url.host}{path}")
        queued = self.fail.get((request.method, path.rsplit("/", 1)[-1]))
        if queued:
            return queued.pop(0)
        if request.url.host == "storage.example.com":
            assert "Zotero-API-Key" not in request.headers
            return self._store(request)
        assert request.headers["Zotero-API-Key"] == "secret"
        assert request.headers["Zotero-API-Version"] == "3"
        if path == "/keys/current":
            return httpx.Response(
                200, json={"userID": 42, "access": {"user": {"write": self.write}}}
            )
        if path == "/users/42/items":
            return self._create(request)
        key = path.split("/")[4]
        if path.endswith("/file"):
            return self._file(request, key)
        if path.endswith("/children"):
            assert request.url.params["limit"] == "100"
            made = [
                {"data": {**data, "key": name, "md5": "x" if name in self.files else None}}
                for name, data in self.attachments.items()
            ]
            return httpx.Response(200, json=made)
        if request.method == "GET":
            data = {"key": key, "version": self.version, "tags": self.tags}
            return httpx.Response(200, json={"data": data})
        self.before_patch()
        if request.headers["If-Unmodified-Since-Version"] != str(self.version):
            return httpx.Response(412)
        self.tags = json.loads(request.content)["tags"]
        self.version += 1
        return httpx.Response(204)

    def _create(self, request: httpx.Request) -> httpx.Response:
        assert len(request.headers["Zotero-Write-Token"]) == 32
        [data] = json.loads(request.content)
        key = f"NEW{len(self.attachments):05d}"
        self.attachments[key] = data
        return httpx.Response(200, json={"success": {"0": key}, "failed": {}})

    def _file(self, request: httpx.Request, key: str) -> httpx.Response:
        assert request.headers["If-None-Match"] == "*"
        if key in self.files:
            return httpx.Response(412)
        form = {name: values[0] for name, values in parse_qs(request.content.decode()).items()}
        if "upload" in form:
            md5, body = self.uploads[form["upload"]]
            assert hashlib.md5(body).hexdigest() == md5
            self.files[key] = body
            return httpx.Response(204)
        self.uploads[key] = (form["md5"], b"")
        answer = {"url": f"https://storage.example.com/{key}", "contentType": "multipart/x",
                  "prefix": "<<", "suffix": ">>", "uploadKey": key}  # fmt: skip
        return httpx.Response(200, json=answer)

    def _store(self, request: httpx.Request) -> httpx.Response:
        key = request.url.path[1:]
        body = request.content
        assert body.startswith(b"<<") and body.endswith(b">>")
        self.uploads[key] = (self.uploads[key][0], body[2:-2])
        return httpx.Response(201)


@pytest.fixture
def zotero() -> FakeZotero:
    return FakeZotero()


@pytest.fixture
def book(tmp_path: Path) -> Path:
    path = tmp_path / "paper é.epub"
    path.write_bytes(b"EPUB bytes")
    return path


def test_a_status_tag_replaces_the_last_one_and_keeps_the_others(zotero: FakeZotero) -> None:
    with zotero.api() as api:
        api.set_status(ITEM, "review")
        api.set_status(ITEM, "sent")
        version = zotero.version
        api.set_status(ITEM, "sent")

    assert zotero.tags == [{"tag": "mine"}, {"tag": "auto", "type": 1}, {"tag": "offprint:sent"}]
    assert zotero.version == version  # Nothing to change, so nothing was written.


def test_a_tag_added_meanwhile_isnt_lost(zotero: FakeZotero) -> None:
    def someone_else() -> None:
        zotero.tags = [*zotero.tags, {"tag": "new"}]
        zotero.version += 1
        zotero.before_patch = lambda: None

    zotero.before_patch = someone_else
    with zotero.api() as api:
        api.set_status(ITEM, "sent")

    assert {"tag": "new"} in zotero.tags and {"tag": "offprint:sent"} in zotero.tags


def test_a_book_becomes_an_attachment(zotero: FakeZotero, book: Path) -> None:
    with zotero.api() as api:
        key = api.create_attachment(ITEM, book.name, "application/epub+zip")
        api.upload(key, book)
        api.upload(key, book)  # Again, after a pass that didn't know it had finished.

    assert zotero.files == {key: b"EPUB bytes"}
    made = zotero.attachments[key]
    assert (made["parentItem"], made["linkMode"], made["filename"]) == (
        ITEM, "imported_file", book.name,
    )  # fmt: skip


def test_an_attachment_whose_answer_got_lost_is_found_again(zotero: FakeZotero, book: Path) -> None:
    with zotero.api() as api:
        first = api.create_attachment(ITEM, book.name, "application/epub+zip")
        assert api.create_attachment(ITEM, book.name, "application/epub+zip") == first
        api.upload(first, book)
        # One with its file is an older book, and one with a title is the user's own.
        zotero.attachments["USERS000"] = {
            "filename": book.name, "title": "My copy", "linkMode": "imported_file",
        }  # fmt: skip
        assert api.create_attachment(ITEM, book.name, "application/epub+zip") == "NEW00002"


def test_the_users_own_tags_stay(zotero: FakeZotero) -> None:
    zotero.tags = [{"tag": "offprint:favourite"}, {"tag": "offprint:review"}]

    with zotero.api() as api:
        api.set_status(ITEM, None)

    assert zotero.tags == [{"tag": "offprint:favourite"}]


def test_an_answer_that_isnt_json(zotero: FakeZotero) -> None:
    zotero.fail[("GET", "current")] = [httpx.Response(200, text="<html>")]

    with zotero.api() as api, pytest.raises(ZoteroApiError, match="wasn't JSON"):
        api.user()


def test_the_text_of_a_protocol_error_isnt_shown() -> None:
    def refuse(_: httpx.Request) -> httpx.Response:
        raise httpx.LocalProtocolError("Illegal header value b'secret '")

    with ZoteroApi("secret ", transport=httpx.MockTransport(refuse)) as api:
        with pytest.raises(ZoteroApiError) as caught:
            api.user()
    assert "secret" not in str(caught.value)


def test_a_key_that_cant_write_stops_before_anything(zotero: FakeZotero) -> None:
    zotero.write = False

    with zotero.api() as api, pytest.raises(ZoteroApiError, match="can't write"):
        api.set_status(ITEM, "sent")

    assert zotero.log == ["GET api.zotero.org/keys/current"]


def test_it_waits_when_asked_to(zotero: FakeZotero) -> None:
    zotero.fail[("GET", ITEM)] = [
        httpx.Response(429, headers={"Retry-After": "5"}),
        httpx.Response(503),
    ]

    with zotero.api() as api:
        api.set_status(ITEM, "sent")

    assert zotero.waits == [5.0, 4.0]


def test_a_long_wait_is_left_to_the_next_pass(zotero: FakeZotero) -> None:
    zotero.fail[("GET", ITEM)] = [httpx.Response(429, headers={"Retry-After": "900"})]

    with zotero.api() as api, pytest.raises(ZoteroApiError, match="HTTP 429"):
        api.set_status(ITEM, "sent")

    assert zotero.waits == []


@pytest.mark.parametrize(
    ("status", "message"), [(403, "isn't valid"), (404, "sync Zotero"), (413, "storage is full")]
)
def test_refusals_say_what_to_do(zotero: FakeZotero, status: int, message: str) -> None:
    zotero.fail[("GET", ITEM)] = [httpx.Response(status)]

    with zotero.api() as api, pytest.raises(ZoteroApiError, match=message) as caught:
        api.set_status(ITEM, "sent")

    assert caught.value.status == status
    assert "secret" not in str(caught.value)


def test_an_item_zotero_refuses_to_create(zotero: FakeZotero) -> None:
    refused = {"success": {}, "failed": {"0": {"code": 400, "message": "bad parent"}}}
    zotero.fail[("POST", "items")] = [httpx.Response(200, json=refused)]

    with zotero.api() as api, pytest.raises(ZoteroApiError, match="bad parent"):
        api.create_attachment(ITEM, "a.epub", "application/epub+zip")


def test_no_network_is_an_error_with_a_reason() -> None:
    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    with ZoteroApi("secret", transport=httpx.MockTransport(down)) as api:
        with pytest.raises(ZoteroApiError, match="couldn't reach Zotero: no route"):
            api.user()
