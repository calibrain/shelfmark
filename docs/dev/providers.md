# Providers

A provider is a folder of code that adds a release source, a metadata provider, or both, without
a change to Shelfmark itself. It is written like a built-in one (see the
[Release Sources Plugin Guide](release-sources-plugin-guide.md), the
[Metadata Providers](../../shelfmark/metadata_providers/README.md) readme and the
[Plugin Settings Guide](plugin-settings.md)); only the loading differs.

> **Experimental, and unstable.** The plugin API (`shelfmark.plugin_api`, version 0) promises
> nothing: names, signatures and behaviour may change or break in any release until 2.x.
>
> **A provider is code that runs inside Shelfmark, with its permissions.** It can read your
> settings, API keys and users database and reach your network. Shelfmark does not review it or
> sandbox it. Only add providers you trust, from sources you trust. Shelfmark's own job is to not
> leak your secrets itself.

## Layout

Providers live in `CONFIG_DIR/providers/` (`/config/providers/` in the image). It is not
`/config/plugins/`, which holds the settings files.

```
/config/providers/
  .state.json              which providers are on: {"enabled": ["czech_books"]}
  czech_books/             one folder per provider; the name equals the manifest "id"
    provider.json          required
    __init__.py            required: importing it registers everything
    source.py ...          anything else
```

Only subfolders that contain a `provider.json` count. Names starting with `_` or `.` and loose
files are ignored.

## `provider.json`

```json
{
  "manifest_version": 1,
  "api_version": 0,
  "id": "czech_books",
  "name": "Czech Books",
  "version": "1.2.0",
  "provides": ["release_source", "metadata_provider"],
  "description": "Search databazeknih.cz and download from <site>.",
  "author": "someone",
  "homepage": "https://example.test",
  "languages": ["cs", "sk"]
}
```

| Field | Required | |
|---|---|---|
| `id` | yes | lowercase letter, then lowercase letters, digits or `_` (2 to 41 characters); must equal the folder name |
| `name`, `version` | yes | `version` is an opaque string; a different value means a different release |
| `provides` | yes | one or both of `release_source`, `metadata_provider` |
| `manifest_version` | no (1) | a value newer than Shelfmark understands makes the provider invalid |
| `api_version` | no (0) | the `shelfmark.plugin_api.API_VERSION` the provider was written for; a higher one than Shelfmark has makes it invalid |
| `description`, `author`, `homepage`, `languages` | no | shown to the admin; `languages` are ISO 639-1 codes |

Unknown fields are ignored. An invalid provider is logged and never imported.

## Turning a provider on

A provider is **off by default** and is not imported while it is off, so nothing it would register
exists: no source, no settings tab. To turn one on, list its id in `.state.json` and restart:

```json
{ "enabled": ["czech_books"] }
```

A missing or malformed `.state.json` means every provider is off. (A page in the settings UI for
this is planned.)

## Writing one

Import from `shelfmark.plugin_api` and nothing else. It re-exports the classes and registration
decorators a provider needs, and the few helpers (`setup_logger`, `get_supported_formats_for`,
`TMP_DIR`, `config`) it cannot do without. Anything not exported there is internal and may
disappear. A provider's `__init__.py` imports its modules, and importing them registers the
source, handler and settings tab.

- **Release source**: `@register_source(name)` on a `ReleaseSource` and `@register_handler(name)`
  on a `DownloadHandler`. `Release.source` must equal the registered name. `is_available()` runs
  every time the sources are listed, so it must not do network I/O. Raise
  `SourceUnavailableError` from `search()` for expected failures. `download()` writes into
  `TMP_DIR` and returns the path.
- **Metadata provider**: `@register_provider(name)` on a `MetadataProvider`, and
  `@register_provider_kwargs(name)` for its constructor arguments. Shelfmark treats it as enabled
  when `config.get("<NAME>_ENABLED")` is true, so its settings tab needs that checkbox.
- **Settings**: `register_settings(name, display_name, ...)`. The tab name must be unique, so
  prefix it with the provider id. Values are saved in `/config/plugins/<name>.json` like any other
  tab. Shelfmark places a provider's tabs itself, so `order` is ignored: they come after the
  built-in ones, in the order of the provider ids. A tab of a provider that provides only a
  metadata provider goes in the Metadata Providers group; other tabs stay among the release
  sources. A `group` you name yourself is kept.
- **Outgoing requests**: fetch a website through `get_public_session()` (a `requests` session with
  Shelfmark's proxy, Tor and DNS settings, that only reaches public addresses, so a redirect
  cannot lead it onto your LAN). The one exception is a mirror the user configured in Shelfmark:
  it stays reachable even if it resolves to a private address, and a redirect to it is not
  blocked. A provider that uses plain `requests` ignores those settings, and from a network that
  blocks a site it will not get through. A service you configured yourself, which may live on the
  LAN, is reached with plain `requests`.
- **Reading settings**: read them inside your methods, not while the module is imported. The
  settings of your tabs are readable with `config.get` once every provider has been loaded, not before.
- **Secrets**: do not give a Test button the form's `current_values` if the tab holds a password.
  The core only protects the built-in tabs from sending a stored secret to an address the user
  just edited.

A provider cannot bring dependencies the image does not have.

## What the loader does

At startup, after the built-ins are registered, each enabled and valid provider is imported once,
as the package `shelfmark_providers.<id>`, in order of id.

- A provider that raises while importing is logged with its traceback, marked failed, and
  everything it had registered is removed. The others still load.
- A provider may not replace anything already registered: not a built-in or another provider's
  source, handler, settings tab or group, on-save hook, or metadata provider. It is rejected
  whole.
- A provider that registers a release source without a download handler is rejected: the source
  could be searched but never downloaded.
- A source whose constructor or `is_available()` raises is left out of the source list.
- An unexpected error from a provider source's `search()` is reported as a failed search for that
  source, not a server error.
- `GET /api/release-sources` marks provider sources with `"external": true`.

It does not sandbox the code, limit imports, bound run time or memory, or load or unload at
runtime: restart to change what is on.
