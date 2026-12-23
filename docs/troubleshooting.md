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

## A Test button asks for a password again

Saved password fields come back empty, and leaving one empty keeps what is saved. If you change a service's address (or, for email, the connection security or certificate setting) and press its Test button, enter the password or API key again. A saved one is not sent to an address that hasn't been saved.

## Reporting an issue

Open an issue on [GitHub](https://github.com/calibrain/shelfmark/issues) and fill in the bug report template. A description of what you expected, the steps to reproduce it and the debug bundle are what make a problem findable.
