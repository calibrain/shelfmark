# OpenID Connect (OIDC) Authentication

## Callback URL

```
https://<your-shelfmark-domain>/api/auth/oidc/callback
```

With a subpath (`URL_BASE=/shelfmark/`):

```
https://<your-shelfmark-domain>/shelfmark/api/auth/oidc/callback
```

The callback URL is constructed from the incoming request, so your reverse proxy must forward `X-Forwarded-Proto` and `X-Forwarded-Host` correctly, including the external port when it is not the protocol default. PKCE (S256) is used automatically.

## Settings

Configure in **Settings → Security → Authentication Method → OIDC**.

| Setting | Description | Default |
|---------|-------------|---------|
| Discovery URL | `/.well-known/openid-configuration` endpoint | — |
| Client ID | OAuth2 client ID | — |
| Client Secret | OAuth2 client secret | — |
| Scopes | Scopes to request. The group claim is added automatically when admin group authorization and **Request Group Claim as Scope** are enabled | `openid email profile` |
| Group Claim Name | Claim containing user groups | `groups` |
| Display Name Claim | Claim used for the user's display name (falls back to `name` if missing) | `name` |
| Avatar Claim | Claim holding the URL of the user's avatar image, saved at each login and shown in place of their initials. Only `http` and `https` URLs are used, and the image host must have a public address, unless it is the identity provider itself (the scheme, host and port of the Discovery URL). A custom claim missing from the ID token is looked up in the userinfo response; the default, `picture`, is not | `picture` |
| Admin Group Name | Group granted admin access. Leave empty for database-only roles | — |
| Use Admin Group for Authorization | Toggle group-based admin detection | `true` |
| Request Group Claim as Scope | Automatically request the Group Claim Name as a scope when admin group authorization is enabled. Disable if your provider returns the group claim without accepting it as a scope (e.g. Tailscale tsidp). If the group claim is already listed in **Scopes** (older versions added it there automatically), remove it there too: turning this off in the UI does that for you, but setting `OIDC_REQUEST_GROUP_SCOPE=false` as an environment variable does not | `true` |
| Auto-Provision Users | Create accounts on first login | `true` |
| Login Button Label | Custom text for the sign-in button | — |

Use **Test Connection** to verify discovery, client configuration, and the provider's token signing keys (JWKS) before attempting login.

> **Authentik users:** make sure your provider has a **Signing Key** selected (e.g. the default self-signed certificate). Without one, Authentik serves an empty JWKS document and every login fails with an OIDC callback error, even though the discovery document looks healthy.

## Account Linking

On login, Shelfmark matches the OIDC identity to a user account in this order:

1. **OIDC subject** — a user who has logged in through this provider before.
2. **Email** — a local account with the same (unique) email address. This only happens when the provider also asserts `email_verified: true` for the address; an unverified email would let anyone claim a local account by registering its address at the IdP.
3. Otherwise, a new account is created when **Auto-Provision Users** is enabled (username conflicts get a numeric suffix), or the login is rejected with "Account not found" when it is disabled.

Linking by email removes the local account's password and signs out its open sessions, so from then on the user logs in through OIDC only. Admins keep their password as a fallback. An account that loses its password also loses its saved delivery email address and notification routes, so set them again after signing in. While OIDC or Calibre-Web login is on, only an admin can change a local account's email address.

If the `email_verified` claim is missing or `false`, email linking is silently skipped — a common surprise when the address was never verified at the identity provider (e.g. Keycloak's **Email verified** toggle on the user, or Authentik accounts created without email verification). Make sure the `email` scope is requested and the address is marked verified in your IdP.

## Environment Variables

These optional environment variables control login page behavior when OIDC is enabled.

| Variable | Description | Default |
|----------|-------------|---------|
| `HIDE_LOCAL_AUTH` | Hide the username/password login option, so only the OIDC button is shown | `false` |
| `DISABLE_LOCAL_AUTH` | Disable username/password login and remove the local-admin prerequisite for OIDC. Implies `HIDE_LOCAL_AUTH`; with `AUTH_METHOD=builtin`, everyone is locked out until auth env vars are changed. | `false` |
| `OIDC_AUTO_REDIRECT` | Automatically redirect to the OIDC provider instead of showing the login page | `false` |

If `DISABLE_LOCAL_AUTH` and `OIDC_AUTO_REDIRECT` are both enabled, users are redirected straight to the OIDC provider. On failure they return to the login page with an error message but no password fallback.

## Using an outbound proxy?

With a proxy set under Settings → Network, Shelfmark fetches your provider's discovery document and signing keys (JWKS) through it, unless the provider's address is local: a LAN IP, a Docker service name, or a `.local`/`.lan` host. A provider on your LAN that you reach by a public hostname isn't local by its name, so add that hostname to **No Proxy**.

If you are locked out because the proxy can't reach your provider, set `NO_PROXY` as an environment variable on the container and restart. It takes precedence over the saved setting, and replaces it rather than adding to it, so include any hosts you had saved there too.

## Troubleshooting

- **No token signing keys (empty JWKS)** — The provider's JWKS endpoint returned no keys, so ID tokens can't be verified. In Authentik this happens when the provider has no **Signing Key** selected; pick one (e.g. the default self-signed certificate) and try again.
- **Issuer validation failed** — The issuer in the token doesn't match the discovery document. Check your provider's external URL / issuer configuration.
- **Callback URL mismatch** — Reverse proxy isn't forwarding `X-Forwarded-Proto` or `X-Forwarded-Host`, so the constructed callback URL doesn't match what's registered in the provider.
- **Account not found** — Auto-provision is disabled and the user hasn't been pre-created by an admin. If you pre-created the account with a matching email, see [Account Linking](#account-linking): the provider must send `email_verified: true` for linking to happen.
- **Login created a duplicate account instead of linking to my local one** — Email linking requires a verified email; see [Account Linking](#account-linking). With `DEBUG=true`, the log notes when linking is skipped because the address isn't verified.
