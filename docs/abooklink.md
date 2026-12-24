# abook.link

abook.link is an invite-only audiobook community whose releases are Usenet posts. Its API offers catalogue search and an *unlock* (a "thank") that returns a search string and archive password — but no NZB. Shelfmark's abook.link source unlocks the post when you download it, finds the article headers in the newsgroup, builds the NZB itself and hands it to your Usenet download client together with the archive password.

## What you get

| Column | Source |
|--------|--------|
| Format | Release details, e.g. `M4B` |
| Size | Release details (archive size) |
| Board | abook.link board name, e.g. `Science Fiction` |
| Posted | Date the release was posted |

The source is audiobook-only. Searching the catalogue is free; nothing is unlocked until you click download.

## Requirements

- An abook.link account and an API key with the **Look up and unlock** permission.
- A Usenet provider account with **direct NNTP access** to the newsgroup (default `alt.binaries.mp3.abooks`) and enough retention for older posts.
- A Usenet download client configured in Shelfmark (**Settings > Download Clients**): SABnzbd or NZBGet.

## Setup

1. On abook.link, open **Settings > Security > API keys**, create a key with **Look up and unlock**, and copy it. Keys start with `abook_`; the expiry is chosen when creating the key (30 days, 90 days, 180 days or 1 year).
2. In Shelfmark, open **Settings > abook.link**, enable the source and paste the key into **API Key**, then click **Test Connection** — it reports the key's scopes and your unlock allowance.
3. Under **Usenet header search**, enter your provider's NNTP server: host, port (563 with SSL, or 119 plain — plain connections send your NNTP username and password in cleartext), username and password. The newsgroup defaults to `alt.binaries.mp3.abooks`; leave it unless abook.link announces a change.

The NNTP credentials are only used to read article headers. Downloads still go through the Usenet client configured in Shelfmark.

## How it works

- **Search** calls the abook.link catalogue only (`catalogue:read`). Up to 12 results get a free per-release detail lookup for format, size, narrator, cover and description.
- **Download** first checks the local settings, the download client and cancellation, then unlocks the post (one thank, counted once per post). It connects to your NNTP server and reads headers only (`GROUP`, `XHDR Date`, `XOVER`): a binary search on article dates brackets the post's date (±1 day, widening to −5/+2 days), subjects are matched literally against the unlock's search string, and only file groups with a complete set of segments are used.
- The NZB is built locally and submitted with the archive password, which SABnzbd and NZBGet pass to their unpacker. If an incomplete file group was left out of the NZB, the warning remains in the completed task's final message; review missing files before adding the book to your library.

## Limits and behaviour

| Limit | Value |
|-------|-------|
| Searches | Free (catalogue reads) |
| Unlocks | One per download click; re-downloading an already-thanked post is free |
| Daily unlocks | 50 new unlocks per rolling 24 hours (API key default, shown on abook.link) |
| API requests | 60 per minute across all of your keys; Shelfmark waits out one short `Retry-After` and backs off on longer ones |
| Detail lookups | At most 12 per search (attempts, not only successes) |
| Header scan | Searches the post's date window in 25,000-article `XOVER` chunks; 5-minute overall timeout; cancelling the download stops the scan |

Search strings and archive passwords are held in memory only and never logged; the API key and NNTP password are stored in Shelfmark's masked settings.

The archive password travels in the request body (a SABnzbd multipart field or an NZBGet RPC parameter). The SABnzbd API key is sent in the request URL query string, so it can appear in SABnzbd or reverse-proxy access logs; NZBGet uses HTTP Basic authentication. Use an **HTTPS** download-client URL whenever it is reachable over a network — plain HTTP sends these values in cleartext; only use HTTP for a trusted loopback or private Docker network. Likewise, use NNTP over SSL/TLS (port 563) unless the news server is on a trusted private network; plain NNTP (port 119) sends the NNTP username and password in cleartext.

NZBGet's JSON-RPC interface does not unescape archive password values, so Shelfmark rejects passwords containing quotation marks, backslashes, control characters or non-ASCII characters with a clear error rather than sending an altered password. SABnzbd has no such limitation.

## Troubleshooting

| Message | Cause / fix |
|---------|-------------|
| `abook.link rejected the API key` | Key is invalid, expired or lacks the **Look up and unlock** permission — create a fresh key. |
| `No usenet download client is configured` | Configure SABnzbd or NZBGet in **Settings > Download Clients** as a Usenet client. |
| `NNTP server is not configured` | Fill in the **Usenet header search** section. |
| `Usenet header search failed: Could not connect…` / `TLS handshake…` | The NNTP connection is direct and does not use Shelfmark's HTTP proxy setting. Check host, port, SSL choice and provider firewall. |
| `Usenet header search failed: NNTP rejected 'AUTHINFO USER…'` / `'AUTHINFO PASS ***'` | Wrong NNTP username or password (use the news-server login from your provider, not the website login). |
| `Usenet header search failed: News server returned no article dates` | The provider does not support `XHDR Date` in this group; try your primary provider. |
| `No complete Usenet headers found around the post date` | The post has aged out of your provider's retention, or the headers available do not contain a complete segment set. Try a provider with more retention. |
| `abook.link daily unlock limit reached - retry after …` | The key's 50 unlocks/24 h are used up; wait until the shown time. |
| `NZBGet's JSON-RPC interface cannot preserve archive passwords…` | The release's archive password contains characters NZBGet's JSON-RPC cannot carry unchanged; use SABnzbd for that release. |
| `Could not reach abook.link` | Network or proxy problem reaching `https://abook.link`; check **Settings > Network**. |