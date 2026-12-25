# Users & Requests

Configure in **Settings → Users & Requests**.

## Authentication Methods

Shelfmark supports four authentication methods, configured in **Settings → Security**.

### Local

You create user accounts directly in Shelfmark with a username and password. At least one local admin account must exist before this mode can be enabled.

### Proxy Authentication

Your reverse proxy handles authentication and passes the username to Shelfmark via a header (e.g. `Remote-User`). Accounts are created automatically on first sign-in. If a local user with the same username already exists, the proxy identity will be linked to that account rather than creating a duplicate. Admin status can optionally be derived from a groups header.

### OIDC (OpenID Connect)

Users sign in through your identity provider. Accounts are created automatically on first login (unless auto-provisioning is disabled, in which case you need to pre-create them). If a local user with a matching verified email already exists, the OIDC identity will be linked to that account on first sign-in. Admin status can optionally be derived from a group claim.

A local admin account is required as a fallback. See [OIDC](oidc.md) for provider setup.

### Calibre-Web Database

User accounts are synced from your Calibre-Web `app.db`. If a local user with a matching email already exists, the CWA identity will be linked to that account. Roles are kept in sync with CWA. Users removed from CWA are cleaned up on the next sync.

Requires mounting the folder that holds your Calibre-Web `app.db` to `/auth` (read-only is fine). Mounting `app.db` alone hides `app.db-wal`, where recent account changes wait, so Shelfmark would not see a new password until Calibre-Web checkpoints it. The mount gives Shelfmark read access to the whole folder, including the `.key` file Calibre-Web uses to encrypt its stored passwords.

### If a method's requirements go missing

Once a method is selected, Shelfmark keeps requiring sign-in even if that method's requirements go missing later (a deleted local admin, a missing `app.db`, incomplete OIDC settings, or an unrecognized `AUTH_METHOD` value). It never falls back to "No Authentication" on its own. While Local or OIDC authentication is active, the last local admin can't be deleted or demoted.

If you're locked out, start the container once with `AUTH_METHOD=none`, create a local admin under **Settings → Users**, then remove the override. Keep Shelfmark off the public internet while the override is set.

## Per-User Settings

Admins can configure per-user settings by editing a user in the user management panel. Non-admin users can also edit their own settings through **My Account** (accessible from the user menu). Admins control which sections are visible in My Account via the **Visible Self-Settings Sections** option.

There are five categories of per-user settings:

### Delivery Preferences

Override where a user's downloads are sent. Options depend on the global output mode configuration:

- **Output mode** — Folder, Email (SMTP), or Grimmory (API)
- **Destination** — A custom folder path for this user's ebook downloads
- **Audiobook destination** — A custom folder path for audiobook downloads
- **Grimmory library/path** — Per-user Grimmory target (when using Grimmory output mode)
- **Email recipient** — Per-user email address (when using Email output mode)

### Search Preferences

Override how a user searches, on top of the global search defaults:

- **Search mode** — Direct or Universal for this user
- **Default book languages** — The languages a user's searches fall back to when they don't pick one themselves. Useful for a shared instance where readers want different languages.
- **Metadata providers** — Book, audiobook, and combined-mode provider for this user
- **Default release sources** — The release tab opened first for books and audiobooks

### Notifications

Users can configure personal notification routes, separate from the global notification settings. Each route targets a URL (e.g. an Apprise-compatible endpoint) and can be scoped to specific event types or all events.

Route URLs can use `{User}` and `{Email}` in their path or query, filled in from each user's account when a notification is sent. A route is skipped for users without the value it needs, or whose value contains spaces or any of `, ; / \ "` (or is only dots, such as `..`), since those would split it into several targets or change the URL path. The default routes an admin sets under **Settings > Notifications > Default Routes for Users** apply to every user who hasn't set routes of their own and can use any service, so one default such as `mailtos://user:pass@smtp.example.com?to={Email}` reaches each user at their own address. The service a default points to then receives each user's email address, so only use one you trust with it. Routes a user sets themselves stay limited to the personal-route services, e.g. `ntfys://ntfy.sh/shelfmark-{User}`. They only reach public addresses and don't follow redirects, so a server that redirects `http` to `https` needs `ntfys://` or `gotifys://` in the route.

The global notification routes on the Notifications tab have no user to fill these in for, so a global route that contains `{User}` or `{Email}` is skipped, and the log says so. Put per-user addresses in **Default Routes for Users**, just below them on the same tab.

### Download Client Categories (admin API only)

Give a user their own download client category, so their torrents and usenet jobs stay apart from everyone else's. There is no UI for these yet: an admin sets them with `PUT /api/admin/users/<id>`, for example `{"settings": {"QBITTORRENT_CATEGORY": "sam-books"}}`. The keys are the ones in [Environment Variables](environment-variables.md):

- **Book and audiobook category** — `<CLIENT>_CATEGORY` and `<CLIENT>_CATEGORY_AUDIOBOOK` for qBittorrent, Transmission, Deluge, NZBGet and SABnzbd
- **rTorrent labels** — `RTORRENT_LABEL` and `RTORRENT_AUDIOBOOK_LABEL`
- **qBittorrent tags** — `QBITTORRENT_TAG`, a list; an empty list sends the download with no tags

For an audiobook, Shelfmark uses the first of these that is set: the user's audiobook category, the user's book category, the global audiobook category, the global book category. A user who sets only a book category gets their audiobooks there too, not in the shared audiobook category. A value set in the environment beats a user's override of the same key.

What each client does with a user's category:

- **qBittorrent** creates a category it does not have yet.
- **Transmission** and **rTorrent** take any label; nothing has to exist first.
- **Deluge** creates a label it does not have yet. Labels need Deluge's Label plugin, and may use only lowercase letters, digits, `_`, `-` and `.`: any other label, such as `Sam Books`, is refused for a user. As the global setting it is accepted, but leaves the download with no label, and the log warns.
- **NZBGet** keeps a category it does not have under that name. Add it in NZBGet if it needs its own folder, and keep that folder at a path Shelfmark can see (see [Configuration](configuration.md)).
- **SABnzbd** files a job whose category it does not have under its Default (`*`) category. Add each user's category in SABnzbd first, spelled exactly as in Shelfmark.

A torrent the client already has, such as one another user started, is joined as it is: it keeps the category and tags it already has, and the log says so. SABnzbd only joins a job already in this user's category, so two users with different categories get a job each. NZBGet deletes a second copy of an NZB it already has, whatever its category, so a second request for the same release while the first is in NZBGet fails.

The global **Torrent Completion Action** still runs after each import, on a joined torrent too. **Change Category** replaces the user's category (in Transmission it adds a label), and **Remove** takes the torrent out of the client.

The global **NZB Completion Action** does the same for usenet: with **Move**, the default, Shelfmark deletes the job and its files from NZBGet or SABnzbd once it has imported them. If another program imports from a user's category, choose **Copy** first, or the files may be gone before it reads them.

### Request Policy (admin-only)

Admins can override the default ebook/audiobook modes and request rules for individual users. See [Per-User Overrides](#per-user-overrides) below.

---

## Clearing the activity list

**Clear Completed** in the activity list clears finished downloads and their requests, and also finished requests that never had a download, such as a request closed because the book was already in the library. Pending and rejected requests are left alone.

## Requests

The request system controls whether users can download directly or need admin approval first.

### Policy Modes

Each content type (ebook, audiobook) has a default mode that sets the baseline:

| Mode | Behaviour |
|------|-----------|
| **Download** | Users download directly, no approval needed |
| **Request Release** | Users pick a specific release, then submit it for admin approval |
| **Request Book** | Users request the book itself — an admin picks the release and fulfils it (or [automatic downloads](hardcover-sync.md#automatic-downloads) do, with **Also fulfil users' book requests** on) |
| **Blocked** | No downloads or requests allowed |

### Settings

| Setting | Description | Default |
|---------|-------------|---------|
| Enable Requests | Master toggle. When off, everyone downloads directly | Off |
| Default Ebook Mode | Baseline mode for all ebook sources | Download |
| Default Audiobook Mode | Baseline mode for all audiobook sources | Download |
| Request Rules | Per-source overrides (see below) | None |
| Max Pending Requests Per User | Open request limit per user | 20 |
| Allow Notes on Requests | Let users attach a note when submitting | On |
| Allow book requests alongside downloads | Let users who can download also request a book without choosing a release, for a book nobody has released yet or one no source has. The request waits for an admin, and the user gets the Requests tab to follow or cancel it. Admins can always do this | Off |

### Request Rules

The rules matrix lets you override the mode for specific source + content type combinations. Rules can only be **equal to or more restrictive** than the content-type default — they cannot grant more access than the baseline.

For example, if the default ebook mode is "Download", a rule can restrict a specific source to "Request Release" or "Blocked", but not the other way around. If no rule matches, the content-type default applies.

Rules cannot use "Request Book". Sources whose browse results are already concrete releases are also treated as "Request Release" when the default mode is "Request Book", since there is no book-level request to make for them.

### Per-User Overrides

Admins can override the default ebook/audiobook modes and request rules for individual users. Per-user rules are overlaid on the global rules, not replacing them.

### Request Lifecycle

1. User submits a request (book or release level, depending on the resolved policy mode)
2. Request appears in the admin request queue as **pending**
3. Admin either **fulfils** (queues a download) or **rejects** the request
4. For fulfilled requests, delivery state is tracked through the download pipeline
5. If delivery fails and the download cannot be retried, the request goes back to pending automatically so an admin can approve it again with a different release. An admin can also reopen a rejected request
6. Users can cancel their own pending requests
7. An admin can **reopen** a rejected request, from the Requests tab or from History. It goes back to pending with what the user originally asked for, and shows in the activity list again even if the user had dismissed it. A fulfilled request whose download failed or was cancelled can be reopened the same way: it goes back to pending without its release, and the next automatic search skips the release that failed (an admin can still pick it by hand).

An admin sees who declined a request and when on its card, with the admin note if one was given.

A fulfilled request downloads as the person who made it, not the admin who approved it, so `{User}` in a destination or naming template gives the requester's name.

A search result that already has a pending request carries an amber **Requested** pill for each format it was requested in. The pill comes from the pending requests in your Activity sidebar, so users see it for their own requests and admins for everyone's. It goes once no pending request for that book and format is left.

### Retrying a failed release

When a release fails for a request and the request goes back to pending, its owner can press **Download** on that release again, if their [policy](#policy-modes) lets them download it directly. The download goes through the request, so the request doesn't stay pending.

This also works after the failed download has left the download queue (an hour by default, or a restart), and for requests an admin made for themselves. If by then two of a user's pending requests failed on the same release, the download isn't linked to either. With login off, a Download isn't linked this way.

### Rejected view

A button next to History opens **Rejected**: every rejected request, including ones cleared from the activity list, each with **Reopen**. A card can be hidden from this view, and **Show hidden (N)** in its header brings hidden ones back, so a request is never out of reach. Hiding here is separate from clearing a card in Activity.

Every card shows the format as a coloured pill: **Audiobook** or **Ebook** on a request, or the file format (EPUB, M4B, MP3) once a release is chosen or downloaded. Audio is violet and ebooks are orange.

Admin actions taken by scripts or automation carry an admin note starting `[auto]`, for example `[auto] Already in the library.`, so they can be told apart from decisions a person made.
