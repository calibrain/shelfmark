# Custom Scripts

Shelfmark can run an executable you provide after a download task completes successfully. The script runs after the selected output has finished (for example: transfer to the folder destination, upload to Grimmory, or send by email). For folder output it can also run before delivery, to [check the files and block them](#run-before-folder-delivery).

## Quick Start (Recommended)

1. Put your script on the machine that runs Shelfmark.
1. Make it executable.
1. Set it in Shelfmark (Settings -> Advanced -> Custom Script Path).

Example:

```bash
chmod +x /path/to/your/scripts/post_process.sh
```

### Docker Users

If you run Shelfmark in Docker, the script must exist inside the container. The easiest way is to mount a folder of scripts, then point Shelfmark at the container path in the UI.

```yaml
services:
  shelfmark:
    image: ghcr.io/calibrain/shelfmark:latest
    volumes:
      - /path/to/your/scripts:/scripts:ro
```

Then set:

- Settings -> Advanced -> Custom Script Path: `/scripts/post_process.sh`

<details>
<summary>Docker Compose: Configure Via Environment Variables (Optional)</summary>

```yaml
services:
  shelfmark:
    environment:
      - CUSTOM_SCRIPT=/scripts/post_process.sh
      - CUSTOM_SCRIPT_PATH_MODE=absolute
      - CUSTOM_SCRIPT_JSON_PAYLOAD=true
      - CUSTOM_SCRIPT_PRE_DELIVERY=false
```

</details>

## Script Behaviour

When enabled, Shelfmark runs your script once per successful task (and once more if you turn on [Run Before Folder Delivery](#run-before-folder-delivery)):

```bash
<custom_script_path> "<target_path>"
```

- `$1` is always set to the target path.
- If **Custom Script JSON Payload** is enabled, Shelfmark writes a JSON document to stdin (UTF-8).
- If JSON payload is disabled, stdin is empty (EOF).
- Timeout: 300 seconds (5 minutes)
- Exit code: `0` = success; anything else = the task is marked as **Error**
- Concurrency: downloads can run in parallel, so your script may be invoked concurrently for different tasks.
- Runtime: the script runs inside the Shelfmark container (if you use Docker) under the same user as Shelfmark.

## Run Before Folder Delivery

Configure in: Settings -> Advanced -> Also Run Before Folder Delivery (off by default)

Turn this on to check a download before it reaches your library, for example to compare an audiobook's embedded title with the one you requested. It applies to folder output only.

The same script then runs twice per download. `phase` in the JSON payload tells the runs apart:

1. `pre_transfer`: before anything is copied, moved or hardlinked into the destination.
1. `post_transfer`: after delivery, as described above.

**A script that does not check `phase` does its work twice**, the first time on files that are not in your library yet. Update it before turning this on.

In the `pre_transfer` run:

- Exit code `0` delivers the files. Anything else, including a timeout or a script that cannot be started, blocks the delivery.
- A blocked download is marked as **Error**, with the first 100 characters of the script's stderr as the reason. Nothing is written to the destination and the download is kept. **Retry** runs the script again on the kept files.
- The timeout is 60 seconds.
- The JSON payload is always sent, even if **Custom Script JSON Payload** is disabled.
- `$1` and `paths.target` are the downloaded file, or the folder holding the files when there are several. The path is always absolute, whatever the Custom Script Path Mode.
- `paths.source_paths` lists the files about to be delivered. It replaces `paths.final_paths`, and there is no `transfer` section.

Good to know:

- **Do not change, move or delete the files.** They can be the ones your torrent client is seeding.
- A download with several books gets one run, so blocking it blocks all of them.
- Archives are extracted first, except when hardlinking is enabled for torrents. The script then gets the archive itself.
- There is no way to deliver a blocked download as it is. Change the script or turn the option off, then retry.
- Direct downloads are kept in Shelfmark's temporary folder, so recreating the container can lose them.
- If you use automatic downloads, a blocked one counts as a failed download, so another release may be tried later.
- The Shelfmark image has no tool for reading audio tags. Mount one that your script can use, such as a static `ffprobe` build.

Example (Python), comparing the embedded title using an `ffprobe` you mounted at `/scripts/ffprobe`:

```python
#!/usr/bin/env python3
import json
import subprocess
import sys


def embedded_titles(path):
    result = subprocess.run(
        ["/scripts/ffprobe", "-v", "error", "-show_entries", "format_tags=title,album", "-of", "json", path],
        capture_output=True,
        text=True,
        check=True,
    )
    tags = json.loads(result.stdout).get("format", {}).get("tags", {})
    return [value for key, value in tags.items() if key.lower() in ("title", "album")]


def simplify(text):
    return "".join(c for c in text.lower() if c.isalnum())


raw = sys.stdin.read()
payload = json.loads(raw) if raw.strip() else {}

if payload.get("phase") == "pre_transfer":
    if "audiobook" in (payload["task"]["content_type"] or "").lower():
        wanted = payload["task"]["title"]
        found = embedded_titles(payload["paths"]["source_paths"][0])
        if found and not any(simplify(wanted) in simplify(title) for title in found):
            sys.exit(f'expected "{wanted}", found "{found[0]}"')
    sys.exit(0)

# Anything you want to do after delivery goes here.
```

This is a loose check: "Dune" also matches "Dune Messiah". Files without tags are let through.

## Proxy Settings

Your script inherits Shelfmark's environment. With a [proxy](proxy.md) set, that includes `HTTP_PROXY`, `HTTPS_PROXY` and `NO_PROXY` from startup, so tools such as `curl` send requests through the proxy.

A call from a script to a container named in one of Shelfmark's service settings (`QBITTORRENT_URL`, `PROWLARR_URL` and so on) goes direct. The script's `NO_PROXY` lists each of those names on its own, which `curl` matches, as well as with its port.

`NO_PROXY` has no way to say "any name without a dot", so a container that no service setting names still goes through the proxy. So does a service whose name is also a public suffix, such as `app`, `dev` or `io`, because a bare `app` would also bypass the proxy for every `.app` site. For those, add the name to **No Proxy**, or tell the tool in the script:

```bash
curl --noproxy calibre-web http://calibre-web:8083/
```

## The Target Path (`$1`)

Shelfmark chooses a "best single path" for the task:

- If the output produced exactly one local file: that file path.
- If the output produced multiple local files: a directory path (the common parent directory of those files).

What the target path refers to depends on the output mode:

- Folder output (`output.mode=folder`, `phase=post_transfer`): the final imported file or folder inside your destination.
- Grimmory output (`output.mode=booklore`, `phase=post_upload`): the local file or folder that was uploaded (the destination is remote).
- Email output (`output.mode=email`, `phase=post_email`): the file that was sent, or the folder holding the files when there were several.

By default, `$1` is an absolute path inside the Shelfmark container (or on your host, if you are not using Docker).

## JSON Payload (stdin)

Configure in: Settings -> Advanced -> Custom Script JSON Payload

When enabled, Shelfmark sends a versioned JSON payload to your script via stdin (and still passes `$1`). This is the recommended way to write robust scripts, especially for multi-file imports (audiobooks) and output-specific context (like Grimmory).

- The JSON payload always includes absolute paths in `paths.*`, even if you set Custom Script Path Mode to `relative` for `$1`.
- `output.mode` tells you which output ran.
- `output.details` is output-specific. For Grimmory output (the mode value is still `booklore`), `output.details.booklore` includes connection details such as `base_url`, `library_id`, and `path_id`. For email output, `output.details.email` has `to`, `label`, `host`, `port`, and `security`.
- `phase` indicates when the script is running. Current values: `pre_transfer` (folder output, [before delivery](#run-before-folder-delivery)), `post_transfer` (folder output), `post_upload` (Grimmory output), `post_email` (email output).
- `transfer` is only included for outputs that do a local transfer (for example the folder output).

If JSON payload is disabled, stdin is empty (EOF), except in the `pre_transfer` run. Don't `cat` stdin unless you've enabled the payload.

Example payload shape:

```json
{
  "version": 1,
  "phase": "post_transfer",
  "task": {
    "task_id": "abc123",
    "source": "direct",
    "title": "Foundation",
    "author": "Isaac Asimov"
  },
  "output": {
    "mode": "folder",
    "organization_mode": "organize"
  },
  "paths": {
    "destination": "/data/library/books",
    "target": "/data/library/books/Isaac Asimov/Foundation/Foundation.epub",
    "final_paths": [
      "/data/library/books/Isaac Asimov/Foundation/Foundation.epub"
    ]
  },
  "transfer": {
    "op_counts": {"copy": 1, "move": 0, "hardlink": 0},
    "use_hardlink": false,
    "is_torrent": false,
    "preserve_source": false
  }
}
```

Example (bash + python3) (JSON payload must be enabled):

```bash
payload="$(cat)"
target="$1"
PAYLOAD="$payload" TARGET="$target" python3 - <<'PY'
import json
import os
import sys

payload = json.loads(os.environ["PAYLOAD"])

print(f"target={os.environ['TARGET']}", file=sys.stderr)
print(
    f"mode={payload['output']['mode']} title={payload['task']['title']}",
    file=sys.stderr,
)
for path in payload["paths"]["final_paths"]:
    print(path, file=sys.stderr)
PY
```

Example (Python) (works whether JSON payload is enabled or not):

```python
#!/usr/bin/env python3
import json
import sys

target = sys.argv[1]
raw = sys.stdin.read()
payload = json.loads(raw) if raw.strip() else None

print(f"target={target}", file=sys.stderr)
if payload:
    print(f"mode={payload['output']['mode']} phase={payload['phase']}", file=sys.stderr)
```

<details>
<summary>Advanced Options</summary>

### Absolute vs Relative Target Paths

Configure in: Settings -> Advanced -> Custom Script Path Mode

This setting controls what gets passed as `$1`:

- `absolute` (default): pass an absolute path.
- `relative`: pass a path relative to the output's "destination root", and run the script with `$PWD` set to that root.

For folder output, the destination root is your configured destination folder. For Grimmory output, it's the local upload folder. For email output, it's the folder holding the files that were sent.

Example (folder destination is `/data/library/books`, and the imported file ended up in `Isaac Asimov/Foundation/Foundation.epub`):

```bash
# Absolute mode:
$PWD is unchanged
$1 = /data/library/books/Isaac Asimov/Foundation/Foundation.epub

# Relative mode:
$PWD = /data/library/books
$1 = Isaac Asimov/Foundation/Foundation.epub
```

Note: if the target is the destination folder itself, `relative` mode may pass `.`.

</details>

## Notes And Caveats

- **Hardlinks and torrents:** if you use hardlinking to keep seeding, avoid scripts that modify file contents, since hardlinked files share data with the seeding copy.
- **Grimmory output mode:** scripts run after upload. `$1` will point at the local uploaded file (or staging folder).
- **Email output mode:** scripts run after the message is sent. `$1` will point at the file that was sent (or the folder holding the files).
