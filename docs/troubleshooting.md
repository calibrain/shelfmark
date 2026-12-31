# Troubleshooting

Start with the logs, then attach a debug bundle if you open an issue.

## Logs

Shelfmark writes its log to the container output, so `docker logs shelfmark` shows it. With `ENABLE_LOGGING` on (the default) it also writes log files under `LOG_ROOT/shelfmark/` (`/var/log/shelfmark/` by default), including `shelfmark.log` and the startup logs.

`LOG_LEVEL` sets how much is written (`INFO` by default). Set it to `DEBUG` to see what a search or download is doing. See the [Environment Variables](environment-variables.md) reference for both settings.

## Debug bundle

Set `DEBUG=true` on the container and restart it. A **DEBUG** button then appears in the interface. It generates a zip with logs, configuration and environment details, with sensitive values redacted. Have a look through it before you post it publicly, then attach it when you open an issue.

The full image also records the browser's screen during a bypass while Debug mode is on. ffmpeg isn't in the image, so the container installs it in the background at startup, which needs network access. Bypasses that run before it finishes aren't recorded. The log says when the install succeeds, fails or gives up after 120 seconds. In non-root mode it can't install anything, so the log warns that bypasses won't be recorded and everything else works as normal.

## Chromium startup diagnostics

With `DEBUG=true`, each internal browser launch reserves its own
`LOG_ROOT/shelfmark/chrome_browser-<random>.log` instead of reusing one file.
A failed launch's log is not overwritten by the next successful launch. At each
launch, Shelfmark keeps the new file and the nine most recently modified previous
matching regular files; older matching files are removed. Retention is best effort
if filesystem operations fail, is by file count rather than size, and does not run
while Debug mode is off. The old `chrome_browser.log` and unrelated files are left
alone. Copy evidence you need before further launches age it out.

Files are created exclusively with owner-only permissions on POSIX systems;
Windows access follows the directory's ACLs. Symlink log entries are not followed
or pruned. Keep the log directory and its parents writable only by trusted users.
Chromium reopens the reserved path itself, so an actor able to replace directory
entries could interfere with it. Debug logs may contain URLs, browsing details or
other sensitive data: inspect and redact them before sharing, including in a debug
bundle. Shelfmark reports the log path, not its contents.

Logging or retention failures do not prevent browser startup. A file can remain
empty if Chromium fails before its logger starts; process stderr may still be
unavailable. These logs preserve diagnostic evidence, but do not fix or establish
the cause of intermittent Chromium startup failures.

## "File not found" when downloading from Activity

Activity only sends the file Shelfmark delivered. It answers `File not found` when:

- the download finished before you upgraded to Shelfmark 1.8.0
- the file has changed since, for example because another tool wrote metadata into it
- the file has been moved, replaced or deleted

The log has a line starting `Local download refused` that says why. A refusal doesn't touch your files, so a book that is still in your destination folder or library can be opened from there.

## Direct Download since Anna's Archive went down

Anna's Archive has lost access to its servers and may not come back. Follow [#1881](https://github.com/calibrain/shelfmark/issues/1881) for what happens next. Changing its mirror URL doesn't help. Shelfmark therefore leaves it off, including after an upgrade: it does not search, check or download from it, and your saved mirrors and donator key are kept. To switch it on, tick **Use Anna's Archive** under **Settings > Mirrors**, or set `AA_ENABLED=true`.

Direct Download, including the **Direct** search mode, can still search OceanofPDF, for ebooks. Turn on **Enable Direct Download Source** under **Download Sources**, add the OceanofPDF URL under **Mirrors**, keep the bypass enabled, and check that OceanofPDF is on under **Download Sources > Slow downloads**. The Z-Library, LibGen and Welib mirrors only download results that were found through Anna's Archive, so adding them does not give Direct Download anything to search.

The other release sources search on their own and are used in **Universal** search mode: Libgen search (ebooks and comics, using your LibGen mirrors), Prowlarr, Jackett, Newznab, IRC, Soulseek, Webshare.cz, Z-Library and AudiobookBay.

## A Test button or a save asks for a password again

Saved password fields come back empty, and leaving one empty keeps what is saved. If you change a service's address (or, for email, the port, connection security or certificate setting, or for Deluge, the port) and press its Test button, enter the password or API key again. A saved one is not sent to an address that hasn't been saved. If it is set through an environment variable you can't type it in, so save the change first and then test.

Saving works the same way, in Settings and in the onboarding wizard. A save that changes one of those addresses and leaves the password or API key empty is refused, and the message asks for it again. Nothing is written until it is entered. A password or key set through an environment variable is not asked for.

## A saved API key is blank, or a notification URL shows `(removed)`

The settings page doesn't show the API key of a Newznab indexer, and in a notification route URL it shows `(removed)` in place of the part that is a credential. What is saved is still there. Leave a key box empty, or leave a `(removed)` URL as it is, and saving or pressing Test keeps the saved value.

A saved key doesn't follow an indexer to a new address, so if you change an indexer's address, enter its key again. The save is not refused if you leave it empty, and unless another saved indexer already uses the new address, that indexer is saved without a key. If Shelfmark can't tell which saved row an empty key or a `(removed)` URL belongs to, for example two indexers with the same address and different keys, or two routes whose URLs look the same once masked, it asks for that key or URL again instead of guessing. Type the full value and save.

To remove an indexer's key, delete the indexer and save, then add it again without a key. Doing both in one save brings the saved key back. If other indexers share its address, delete all of them in the first save, then add them back and enter the key of each one that keeps one.

## A release is listed under another edition's title

For a book found through Hardcover, a release search on Prowlarr, Newznab and Jackett can also try up to four other edition titles, in your search languages and for the format you are after (ebook or audiobook). They are only sent to indexers that returned nothing for the usual titles. A manual query is sent as you typed it, so if you know the title an indexer uses, search for that.

## WireGuard or Tor fails with an iptables error

On some hosts the legacy iptables tables are not loaded and a container cannot load them, so the kill-switch fails with `can't initialize iptables table 'filter': Table does not exist`. When `USING_WIREGUARD` or `USING_TOR` is set and the container starts as root, Shelfmark checks this at startup and switches `iptables`, and separately `ip6tables`, to the nft backend if legacy does not work and nft does. The log shows `[*] iptables-legacy is not usable on this kernel; using iptables-nft.` when it does. If neither backend works the error stays as it was.

## Reporting an issue

Open an issue on [GitHub](https://github.com/calibrain/shelfmark/issues) and fill in the bug report template. A description of what you expected, the steps to reproduce it and the debug bundle are what make a problem findable.
