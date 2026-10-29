# Multiple audiobook libraries

Shelfmark can offer a library dropdown when downloading or requesting audiobooks. Destinations are configured by administrators and work with any folder-based library manager, including Audiobookshelf. No library names, paths, or server addresses are built in.

## Configure destinations

1. Mount each library directory into the Shelfmark container and make it writable by the Shelfmark process.
2. Open **Settings → Downloads → Audiobooks → Additional Audiobook Destinations**.
3. Add a unique, stable **ID**, a display **Name**, and the absolute **Path as seen inside Shelfmark** for each library. For example:

   | ID | Name | Path |
   | --- | --- | --- |
   | fiction | Fiction | /audiobooks/fiction |
   | language | Language learning | /audiobooks/languages |

4. Optionally click **Test Destination** to verify Shelfmark can write to the default destination and every configured additional destination, then **Save**. Users can now choose an **Audiobook library** in release selection or request confirmation. The choice also applies to the audiobook half of a combined book/audiobook download and to all books in a selected pack.

The table is saved as `AUDIOBOOK_DESTINATIONS` in the downloads settings. Configure it through Settings; it is not an environment variable. IDs accept 1–64 letters, digits, underscores, and hyphens, starting with a letter or digit. Paths are literal absolute paths and must be writable at delivery time. Existing audiobook naming and file organization settings apply to every destination.

## Default behavior and access

An empty table keeps the existing interface and routing. **Default** uses the existing audiobook destination, including per-user overrides and source routing. Selecting a named destination explicitly takes precedence over those defaults. Every user permitted to download or request audiobooks can select every listed destination; the table does not define per-library permissions. Only administrators can edit it. The public destination list contains only IDs and names; paths remain administrator settings.

## Requests, retries, and configuration changes

The selected ID stays with requests, approvals, automatic fulfilment, download history, and retries. Pending audiobook request reviews show the chosen library, and administrators choosing an alternate release can also change it. Keep IDs stable when renaming libraries. Changing a path for an existing ID changes where subsequent deliveries for that ID go, including queued jobs. Do not reuse an ID for a different library while jobs or requests still refer to it.

Removing a selected destination causes requests/downloads to fail visibly instead of falling back to another library. Restore the ID or choose another library when approving a request. A failed delivery retains its source for retry; normal successful-download cleanup remains unchanged.

## Audiobookshelf

Point each destination at a folder belonging to the corresponding Audiobookshelf library. The two containers may see different paths, but they must mount the same host directory. Enable Audiobookshelf's folder watcher or schedule scans to import delivered books. The selector routes files; it does not create Audiobookshelf libraries, trigger API scans, or change the separate Library Check configuration.
