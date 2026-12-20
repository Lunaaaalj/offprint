"""Zotero settings, from the `[zotero]` section of `~/.config/offprint/config.toml`.

```toml
[zotero]
data_dir = "~/Zotero"     # Settings > Advanced > Files and Folders. This is the default
attach = true             # attach the EPUB to its item in Zotero
attach_report = false     # attach the QA report of a paper that needs review
```

The section is optional. The Web API key is never in the file. It comes from
`OFFPRINT_ZOTERO_KEY`, or from the OS keychain (`keyring set offprint-zotero api-key`).
"""

import os
import re
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from offprint.delivery.config import config_path
from offprint.zotero.errors import ZoteroError

KEYRING_SERVICE = "offprint-zotero"
KEYRING_NAME = "api-key"
_KEY = re.compile(r"[A-Za-z0-9]+")
_KEYS = {"data_dir", "attach", "attach_report"}


@dataclass(frozen=True, slots=True, kw_only=True)
class ZoteroConfig:
    data_dir: Path
    work_dir: Path
    """Where `watch` keeps the books it made and what it has done."""
    attach: bool = True
    attach_report: bool = False


def load_zotero_config(env: Mapping[str, str] | None = None) -> ZoteroConfig:
    env = os.environ if env is None else env
    home = Path(env.get("HOME") or Path.home())
    path = config_path(env)
    try:
        section = tomllib.loads(path.read_text(encoding="utf-8")).get("zotero", {})
    except FileNotFoundError:
        section = {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ZoteroError(f"can't read {path}: {error}") from error
    if not isinstance(section, dict):
        raise ZoteroError(f"{path}: zotero must be a section")
    if "api_key" in section or "key" in section:
        raise ZoteroError(
            f"{path}: the Zotero API key can't be in the config file; use OFFPRINT_ZOTERO_KEY "
            f"or `keyring set {KEYRING_SERVICE} {KEYRING_NAME}`"
        )
    if unknown := sorted(set(section) - _KEYS):
        raise ZoteroError(f"{path}: zotero has no setting {unknown[0]!r}")
    data_dir = section.get("data_dir", str(home / "Zotero"))
    if not isinstance(data_dir, str) or not data_dir.strip():
        raise ZoteroError(f"{path}: zotero.data_dir must be a path")
    for name in ("attach", "attach_report"):
        if not isinstance(section.get(name, False), bool):
            raise ZoteroError(f"{path}: zotero.{name} must be true or false")
    if data_dir.startswith("~/"):
        data_dir = str(home / data_dir[2:])
    share = Path(env.get("XDG_DATA_HOME") or home / ".local" / "share")
    return ZoteroConfig(
        data_dir=Path(data_dir),
        work_dir=Path(env.get("OFFPRINT_WATCH_DIR") or share / "offprint" / "watch"),
        attach=section.get("attach", True),
        attach_report=section.get("attach_report", False),
    )


def zotero_api_key(
    env: Mapping[str, str] | None = None,
    keyring_get: Callable[[str, str], str | None] | None = None,
) -> str | None:
    """The Web API key, or `None` if there isn't one: then nothing is written back to Zotero."""
    env = os.environ if env is None else env
    from keyring.errors import NoKeyringError

    key = env.get("OFFPRINT_ZOTERO_KEY")
    if not key:
        if keyring_get is None:
            import keyring

            keyring_get = keyring.get_password
        try:
            key = keyring_get(KEYRING_SERVICE, KEYRING_NAME)
        except NoKeyringError:
            return None  # A server without a keychain. The key is optional.
        except Exception as error:  # keyring backends fail in many ways, none of them ours
            raise ZoteroError(f"can't read the keychain: {error}") from error
    key = (key or "").strip()
    if key and not _KEY.fullmatch(key):
        # Without showing it: this goes to a terminal or a log.
        raise ZoteroError("the Zotero API key isn't letters and digits only: copy it again")
    return key or None
