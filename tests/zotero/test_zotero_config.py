"""The `[zotero]` section and the key, which is never in the file."""

from pathlib import Path

import pytest
from keyring.errors import NoKeyringError

from offprint.zotero import ZoteroError, load_zotero_config, zotero_api_key


def environment(tmp_path: Path, text: str | None) -> dict[str, str]:
    path = tmp_path / "config.toml"
    if text is not None:
        path.write_text(text)
    return {"HOME": "/home/a", "OFFPRINT_CONFIG_FILE": str(path)}


def test_everything_has_a_default(tmp_path: Path) -> None:
    config = load_zotero_config(environment(tmp_path, None))

    assert config.data_dir == Path("/home/a/Zotero")
    assert config.work_dir == Path("/home/a/.local/share/offprint/watch")
    assert (config.attach, config.attach_report) == (True, False)


def test_settings(tmp_path: Path) -> None:
    text = '[zotero]\ndata_dir = "~/Library/Zotero"\nattach = false\nattach_report = true\n'

    config = load_zotero_config(environment(tmp_path, text))

    assert config.data_dir == Path("/home/a/Library/Zotero")
    assert (config.attach, config.attach_report) == (False, True)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('[zotero]\napi_key = "x"', "can't be in the config file"),
        ("[zotero]\ncolection = 1", "no setting 'colection'"),
        ("[zotero]\ndata_dir = 1", "data_dir must be a path"),
        ('[zotero]\nattach = "yes"', "attach must be true or false"),
        ("zotero = 1", "must be a section"),
        ("[zotero", "can't read"),
    ],
)
def test_mistakes_are_named(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(ZoteroError, match=message):
        load_zotero_config(environment(tmp_path, text))


def test_where_the_key_comes_from() -> None:
    asked: list[tuple[str, str]] = []

    def keychain(service: str, name: str) -> str:
        asked.append((service, name))
        return " pasted\r\n"

    def broken(*_: str) -> str:
        raise RuntimeError("locked")

    assert zotero_api_key({"OFFPRINT_ZOTERO_KEY": "k"}, broken) == "k"
    assert zotero_api_key({}, keychain) == "pasted"
    assert asked == [("offprint-zotero", "api-key")]
    assert zotero_api_key({}, lambda *_: None) is None
    with pytest.raises(ZoteroError, match="keychain: locked"):
        zotero_api_key({}, broken)


def test_a_key_that_cant_be_one_isnt_shown() -> None:
    with pytest.raises(ZoteroError, match="copy it again") as caught:
        zotero_api_key({"OFFPRINT_ZOTERO_KEY": "se cret"})

    assert "cret" not in str(caught.value)


def test_a_computer_without_a_keychain_has_no_key() -> None:
    def none(*_: str) -> str:
        raise NoKeyringError

    assert zotero_api_key({}, none) is None
