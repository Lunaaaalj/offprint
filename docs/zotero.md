# Zotero

Drop a paper into a Zotero collection, and it arrives on your Kindle.

```sh
offprint watch --zotero-collection "→ Kindle" --dry-run       # only list what's new
offprint watch --zotero-collection "→ Kindle"                 # one pass
offprint watch --zotero-collection "→ Kindle" --interval 10m  # keep watching
```

**The first pass takes everything in the collection.** Look at `--dry-run` first, or use `--no-send` to make the books and look at them before a later pass sends them.

## What happens to a paper

1. Its DOI or arXiv id goes to `offprint resolve`. If the item has both, the better source wins.
2. It's converted. If that can't be done, the PDF attached to the item is tried. If nothing better than a PDF was found and a service couldn't be reached, the first two tries only ask again, an hour and then two hours later.
3. A book that passes QA is emailed ([delivery.md](delivery.md)). Any other waits in the review queue ([review.md](review.md)), and is sent on the next pass after it gets through, by `offprint review retry` or by converting it again.
4. With a key, Zotero is told: the item gets the tag `offprint:sent` or `offprint:review`, and the book as an attachment.

The identifiers come from the item's DOI and URL fields, from "Archive ID", or from lines in "Extra" that start like `arXiv: 2401.01234` or `DOI: 10.1234/x`. A file that Zotero links relative to a base directory isn't found.

## Never twice

`watch` remembers what it did with each item in `~/.local/share/offprint/watch/state.json` (`OFFPRINT_WATCH_DIR` moves it), and saves every step before the next. A paper that was sent is only done again if its item points to another one, or if its PDF changed and the book was made from that PDF. "Another one" means that it shares no identifier with the old one, or that the book was made from its arXiv id and that was replaced. Other corrections can be missed, such as a wrong DOI next to the right arXiv id: add the paper as a new item. Editing the title, adding tags, notes or a DOI, or Zotero downloading a PDF later changes nothing.

Two things can still send a paper twice. The same paper in two items counts as two. And if the computer stops in the moment between the mail server taking a book and that being written down, it's sent again.

What fails is tried again after an hour, then two, four, and so on up to a day, and never holds up the other papers. If the state file is damaged, `watch` stops: starting from nothing would send every paper again.

## Setup

Delivery has to work first: see [delivery.md](delivery.md). Nothing else is required. All of these settings are optional, in `~/.config/offprint/config.toml`:

```toml
[zotero]
data_dir = "~/Zotero"     # Settings > Advanced > Files and Folders
attach = true             # attach the book to its item
attach_report = false     # attach the QA report of a paper in review
```

To let it write back to Zotero, make a key at <https://www.zotero.org/settings/keys>, with library access and write access, and store it in the keychain:

```sh
keyring set offprint-zotero api-key     # or set OFFPRINT_ZOTERO_KEY
```

The change reaches your Zotero when it syncs. An attached book counts against your Zotero storage. If that's full, the item still gets its tag, and `watch` says so once and tries again on each pass.

## In the background

On a Mac, save this as `~/Library/LaunchAgents/offprint.watch.plist`, with your own paths (`which offprint`), and run `launchctl load ~/Library/LaunchAgents/offprint.watch.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>offprint.watch</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/you/.local/bin/offprint</string>
    <string>watch</string>
    <string>--zotero-collection</string><string>→ Kindle</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/opt/homebrew/bin:/Library/TeX/texbin:/usr/bin:/bin</string></dict>
  <key>StartInterval</key><integer>600</integer>
  <key>StandardOutPath</key><string>/Users/you/Library/Logs/offprint.log</string>
  <key>StandardErrorPath</key><string>/Users/you/Library/Logs/offprint.log</string>
</dict>
</plist>
```

On Linux, a systemd user timer does the same. In `~/.config/systemd/user/offprint.service`:

```ini
[Service]
Type=oneshot
ExecStart=%h/.local/bin/offprint watch --zotero-collection "→ Kindle"
```

and in `offprint.timer`, started with `systemctl --user enable --now offprint.timer`:

```ini
[Timer]
OnBootSec=2min
OnUnitInactiveSec=10min

[Install]
WantedBy=timers.target
```

A user timer stops when you log out, unless you run `loginctl enable-linger` once.

Both start one pass at a time, so a crash never leaves anything running. Only one `watch` works at once: a second one stops. Neither example has been tried on a real machine yet.

## How it reads Zotero

Zotero asks other programs never to write to its database, and locks it while it's open. So each pass copies `zotero.sqlite`, with the log that holds the latest changes, reads the copy and deletes it. The original is never opened as a database.

Zotero also has a local API. It wasn't used because it only answers while Zotero is open and a setting is on, and this has to work when neither is so. The cost is that the tables aren't a public interface, and can change with a new version. `tests/zotero/zotero_support.py` has the ones this reads, as they are in Zotero 10.
