# Browser Sandbox

The built-in bypasser starts Chrome with its sandbox off, because Docker's default seccomp profile blocks the calls the sandbox needs. You can turn the sandbox on. Chrome then runs each page's renderer in its own process and network namespaces, behind Chrome's own system call filter. No extra capabilities are needed.

## Turn it on

1. Save [`shelfmark-browser-seccomp.json`](https://raw.githubusercontent.com/calibrain/shelfmark/main/compose/shelfmark-browser-seccomp.json) next to your compose file.
2. Add it to the service, along with the setting:

   ```yaml
   services:
     shelfmark:
       environment:
         BYPASS_BROWSER_SANDBOX: "true"
       security_opt:
         - seccomp=./shelfmark-browser-seccomp.json
   ```

3. Recreate the container (`docker compose up -d`).

The setting is also under **Settings -> Cloudflare Bypass -> Run Browser with Sandbox**, and needs a restart when changed there.

## Turn it off

Set `BYPASS_BROWSER_SANDBOX` to `"false"` and recreate the container, or remove the variable and turn the setting off in Settings. Removing the variable alone leaves the sandbox on, because Shelfmark saves values from the environment into its config. Turn it off before you remove the profile.

## What you trade

- The profile applies to the whole container, so Shelfmark and anything else running in it can create these namespaces too. That exposes more of the host kernel in exchange for isolating the renderer.
- The file is a copy of [Docker's default profile](https://github.com/moby/profiles/blob/a0fa70805f742f7da15b367770d802ea2a86c68b/seccomp/default.json), with `clone` and `unshare` also allowed to create user, process and network namespaces, and `chroot` allowed when the container has dropped that capability (`cap_drop: [ALL]`). It doesn't change when Docker updates its own profile, so download it again when you upgrade Shelfmark.

## When it has no effect

- Running as root (`PUID=0`). Chrome can't sandbox as root, so it starts without the sandbox and the log says so.
- The lite image and an external bypasser. Shelfmark doesn't start a browser itself in either case.

## If the browser doesn't start

With the setting on and no profile, Chrome won't start and the log says the container is not allowed to create the namespaces the sandbox needs. Check the `security_opt` line and recreate the container.

This is tested with Docker on Ubuntu 24.04, on amd64 and arm64. Podman and Kubernetes have not been tested, and a host can restrict user namespaces itself. If the browser still doesn't start, turn the setting off.
