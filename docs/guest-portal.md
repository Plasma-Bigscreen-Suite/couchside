# Guest Wi-Fi check: Couchside and the guest Wi-Fi portal

Couchside can let a phone join the party only when the owner's **guest Wi-Fi portal** lets that
phone in. It is optional and **off by default**; with it off, guest mode works exactly as before
and the portal is never contacted.

With it on, Couchside asks the portal about the joining phone the same way Traefik ForwardAuth
does: `GET /auth/verify?required_access=standard` (or `elevated`) with the phone's address in
`X-Forwarded-For`. A `200` lets the phone join; a `403` keeps it out; anything else means
"Guest verification is unavailable" and the guest can try again. The check is repeated on every
action that changes something, so a device revoked in the portal stops being able to act within a
few seconds.

Addresses below are examples (RFC 1918 / RFC 5737): guest VLAN `10.0.20.0/24`, TV `192.168.1.40`,
reverse proxy `192.0.2.10`.

## Contents

- [What the portal provides](#what-the-portal-provides)
- [Settings on the TV](#settings-on-the-tv)
- [Setup on the portal: TRUSTED_PROXIES](#setup-on-the-portal-trusted_proxies)
- [Setup on the TV: which address is the phone's](#setup-on-the-tv-which-address-is-the-phones)
- [What happens when](#what-happens-when)
- [Design decisions](#design-decisions)
- [Access level and guest name](#access-level-and-guest-name)
- [Privacy](#privacy)
- [Checking it on the real network](#checking-it-on-the-real-network)

## What the portal provides

From the portal's source (`portal/app/routes/forwardauth.py`, `app/forwardauth.py`,
`app/security.py`, README "Traefik ForwardAuth: standard and elevated access"):

- `/auth/verify[?required_access=standard|elevated]`, any method. No parameter means standard;
  an unknown, repeated or misspelled parameter is `400`.
- It answers only when the TCP peer is in `TRUSTED_PROXIES` **and** an `X-Forwarded-For` header
  is present. Otherwise it is `403`.
- The client is found by walking `X-Forwarded-For` right to left, skipping trusted hops
  (`resolve_client_ip`). If every hop is a proxy, `403`.
- Clients **outside** `FORWARD_AUTH_UNTRUSTED_NETWORKS` (the LAN, the internet) pass both checks:
  `200` with `X-Guest-Access: outside-untrusted-networks`.
- Inside those networks the device is found by IP → MAC (OPNsense ARP/NDP) and its owner's level is
  read from the database on every check: `200` with `X-Guest-Access: standard|elevated` when the
  level satisfies the check, `403` when the device is unknown, revoked, blocked or lacks the level.
- `503` when the neighbour lookup or the database fails ("access is denied, never assumed").
- Cookies, the session and every other client header are ignored; `X-Forwarded-Uri` is ignored.
- Elevated access "is not an admin role anywhere".

## Settings on the TV

Settings → **Guest mode**, with the remote (OK changes a row; OK on a text field starts typing,
Enter or Back keeps it):

| Setting | Default | Values |
|---|---|---|
| **Guest Wi-Fi check** | Off | Off / On |
| **Portal check to pass** | Standard | Standard / Elevated: which of the portal's two checks a phone must pass |
| **Portal check timeout** | 3 s | 1, 2, 3, 5, 10 s (any whole number 1–10 is valid in the file) |
| **Guest Wi-Fi portal address** | `http://guest-wifi-portal:8080` | `http://` or `https://`, host and port only: no path, query, user name or password |
| **Trusted reverse proxies** | empty (trust nobody) | addresses or networks, separated by commas or spaces; `0.0.0.0/0` and `::/0` are refused |

The rows below the switch appear once it is on. The note above the address shows the exact URL the
TV asks. With the defaults these are:

```text
http://guest-wifi-portal:8080/auth/verify?required_access=standard
http://guest-wifi-portal:8080/auth/verify?required_access=elevated
```

Couchside only ever requests that URL: the configured base, the fixed path `/auth/verify` and the
fixed query. `guest-wifi-portal` is the portal's name on its Docker network; the TV can only use it
if your DNS resolves it. Otherwise enter the address the TV can reach (for example
`http://192.168.1.20:8080`, or the portal's HTTPS host name through your proxy).

They are stored in Couchside's `settings.json` as `guest_portal_enabled`, `guest_portal_url`,
`guest_portal_access`, `guest_portal_timeout` and `guest_trusted_proxies`. A hand-edited value
that doesn't validate doesn't fall back to "off": every check is then "unavailable", so nobody
joins until it is fixed.

## Setup on the portal: TRUSTED_PROXIES

The portal only answers callers in its `TRUSTED_PROXIES`. Add **the source address the portal
sees for Couchside's own request**:

- Usually this is **the television's address on the network path to the portal**: if the TV is
  `192.168.1.40` on the LAN and reaches the portal directly,

  ```ini
  TRUSTED_PROXIES=192.168.1.20/32,192.168.1.40/32
  ```

  (the first entry being your existing reverse proxy). Add the TV's IPv6 address too if it reaches
  the portal over IPv6. Give the TV a fixed address (a DHCP reservation).
- If Couchside reaches the portal **through** something that changes the source address (a
  reverse proxy, a NAT, Docker's userland proxy), the portal sees **that** address instead, and that
  is the one to add (and that hop must pass Couchside's `X-Forwarded-For` through unchanged).

If the TV is missing from `TRUSTED_PROXIES`, the portal answers `403` to every check, so every
guest is refused (it fails closed, not open).

**What this means.** An address in `TRUSTED_PROXIES` is a party the portal trusts to say who the
client is. The portal applies `TRUSTED_PROXIES` to every request, not only `/auth/verify`
(`app/security.py client_ip`). Anything that can send requests from the TV's address (software on
the TV, or a device that takes over its address) can therefore make the portal believe a request
comes from any address it names:

- ask `/auth/verify` about any address, learning whether that device is registered and whether its
  owner is elevated;
- have the portal's guest pages attribute its requests to another guest device's address (for
  example to dodge per-address login rate limits);
- claim an address inside `ADMIN_ALLOWED_NETWORKS` for the portal's network check (the admin login
  and API tokens still apply).

So trust the TV only as much as your reverse proxy: one `/32` (and `/128`), a reserved address, the
TV on the LAN rather than on the guest VLAN, and keep its software up to date. If that is not
acceptable, leave the check off.

## Setup on the TV: which address is the phone's

Couchside works out the phone's address itself and sends only that:

- **No reverse proxy (the default):** leave **Trusted reverse proxies** empty. The phone's address
  is the TCP connection's peer. Any `X-Forwarded-For`, `Forwarded`, `X-Real-IP` or other forwarding
  header a phone sends is ignored and never passed on.
- **Behind a reverse proxy** (the **Guest page public URL** points at it): enter the proxy's
  address(es). Only for connections from those addresses is `X-Forwarded-For` read, right to left,
  skipping trusted hops, as the portal does; the first other hop is the phone. `Forwarded` and
  `X-Real-IP` are never read. Configure the proxy to append (or overwrite with) the address it sees.

Couchside is stricter than the portal in one way: if the header names nobody but proxies, if a hop
isn't an IP address (a host name, `addr:port`, brackets, junk), or a trusted proxy sends no header at
all, Couchside asks nobody and the phone gets "Guest verification is unavailable".

**The TV must see the phone's real guest-network address.** If the path from the guest VLAN to the
TV is masqueraded (NAT), or a reverse proxy is in front and not listed as trusted, every phone seems
to come from the router or the proxy. That address is outside the guest networks, so the portal says
`outside-untrusted-networks` and **everyone passes**. Check this (see the list at the end): the
portal's README notes inter-VLAN traffic is routed, not NAT'd, by default on OPNsense.

## What happens when

The answer of the **selected** check only (Couchside never asks both):

| Portal answer | On join | On a later action |
|---|---|---|
| `200` with `X-Guest-Access` (standard, elevated or outside-untrusted-networks) | joins | allowed; the pass is remembered for 5 s for that address |
| `403` | "This phone isn't allowed to join: sign in to the guest Wi-Fi first, or ask the host" — no session | the guest leaves the party at once (admin rights too); the phone goes back to the join screen with that message; they can join again once the portal allows it |
| `400`, `503`, `500` or any other status | "Guest verification is unavailable" with **Try again** — no session | the action is refused with "Guest verification is unavailable"; the guest stays in the party |
| a redirect (`3xx`) | as above (redirects are never followed) | as above |
| `200` without a known `X-Guest-Access` (not the portal answering) | as above | as above |
| timeout (the configured seconds, connection included), connection refused, reset, not HTTP | as above | as above |
| the phone's address can't be told (see above) | as above, no request is made | as above |

Checked actions: joining, search, add, skip, boost, entering an admin code and every admin tool.
Reading the page and the queue (`state`, artwork, the live-update socket) isn't checked: phones
poll `state` every few seconds and it changes nothing. A phone that is turned away gets "Enter your
name first" from `state` and sees the join screen.

## Design decisions

- **5 s positive cache (constant).** A pass is remembered for 5 seconds per address, so a guest
  tapping around costs at most one portal request every 5 s. The portal itself reuses its
  IP → MAC table for `FORWARD_AUTH_NEIGHBOR_CACHE_SECONDS` (5 s by default), so a revocation
  already takes up to that long there; Couchside adds at most another 5 s. Joins always ask afresh,
  and denials and failures are never remembered (a denial also wipes a remembered pass).
- **Outage on a later action refuses the action but keeps the guest.** A portal restart or a blip
  shouldn't sign the whole party out and make everyone type their name again. It can't be used to
  keep acting during an outage: every action is refused while the portal can't answer; the only
  window is the 5 s pass remembered from the last real `200` for that address.
- **Bound to the verified address.** Each guest remembers the address the portal last let in. A
  request with that guest's device id from a different address is checked afresh for the new
  address (the remembered pass isn't used) before it is honoured; a `403` there ends the guest's
  place in the party.
- **Bounded waiting.** Each check has one deadline (the timeout) covering connection and answer;
  concurrent checks of the same address share one request; at most 16 different addresses are
  checked at once, and a 17th is "unavailable" at once instead of queueing. Checks run on the app's
  event loop (asyncio, like the rest of the guest server) and never block the TV's UI.
- **Fail closed.** Only a `200` from the portal lets anyone in. Bad hand-edited settings make every
  check unavailable.
- **Elevated is not admin.** Admin rights still come only from the host's admin code or from
  promotion on the TV. A portal answer never grants admin; a portal denial removes the guest
  (and so their admin rights) like any other guest.

## Access level and guest name

Couchside doesn't show or store a level. A `200` only says that the selected check passed, and a
phone on the home LAN passes **both** checks (`outside-untrusted-networks`), so two `200`s don't
make anyone an "elevated guest" and Couchside never calls both endpoints. The portal's
`X-Guest-Access` value is only required to be one of the documented three (a sign that the portal
answered) and goes to the debug log; it is not shown anywhere.

**Guest name:** the guest types their name after the check passes, as before, and "Added by"
uses it. The portal has no lookup of a name for one device or address that Couchside could
legitimately call. Its API (`portal/app/routes/api.py`, README "Portal API") needs a bearer token
from `API_TOKENS` and a caller inside `ADMIN_ALLOWED_NETWORKS`; the only way to a name would be
`GET /api/devices`, which returns **every** device with its owner's name, MAC address and current IP
(`app/devices.py device_payload`), and the same token can approve, revoke and block devices. That
is far more than Couchside needs, and the TV would have to hold a Home Assistant-level credential,
so it is not used.

## Privacy

The only data Couchside sends to the portal is the phone's IP address, as the single value of
`X-Forwarded-For`, in a `GET` to the fixed URL. It doesn't send the guest's name, device id, cookies,
headers, query or body; it keeps no cookies from the portal and ignores proxy settings from the
environment. It reads only the status code and the `X-Guest-Access` header.

## Checking it on the real network

Automated tests use a stand-in portal on `127.0.0.1` that answers as the real one does. On the real
network, with **Guest Wi-Fi check** on and the TV in the portal's `TRUSTED_PROXIES`:

1. From the TV, `curl -i -H 'X-Forwarded-For: 192.0.2.1' '<portal>/auth/verify?required_access=standard'`
   answers `200` with `X-Guest-Access: outside-untrusted-networks` (192.0.2.1 is outside the guest
   networks). A `403` means the portal doesn't see the TV's address as trusted.
2. **Registered standard device** on the guest Wi-Fi: joins with Standard; is refused with
   Elevated.
3. **Elevated device** on the guest Wi-Fi: joins with both; has no admin panel until given the
   admin code.
4. **Unregistered device** on the guest Wi-Fi: refused with the sign-in message.
5. **Portal stopped**: joining shows "Guest verification is unavailable" with Try again; a guest
   already in can't add or skip until it is back (a few seconds after the last pass), but stays in
   the party; starting the portal and Try again works.
6. **Device on the home LAN** (outside the guest networks): passes both checks (by the portal's
   design) and joins as a plain guest.
7. **Revoke** a joined guest's device in the portal: within about 10 s their next add or skip
   sends them back to the join screen.
8. Confirm the TV sees phones' real guest addresses: with a guest phone's page open, `ss -tn
   'sport = :8780'` on the TV must list the phone's guest-network address (`10.0.20.x`), not the
   router's or a proxy's (see "The TV must see the phone's real guest-network address"). Behind a
   reverse proxy, list the proxy under **Trusted reverse proxies** instead.
