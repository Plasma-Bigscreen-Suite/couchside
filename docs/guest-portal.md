# Guest Wi-Fi check: Couchside and the guest Wi-Fi portal

Couchside can let a phone join the party only when the owner's **guest Wi-Fi portal** lets that
phone in. It is optional and **off by default**; with it off, guest mode works exactly as before
and the portal is never contacted.

With it on, Couchside asks the portal's lookup endpoint about the joining phone:
`GET <portal>/auth/lookup?ip=<the phone's address>` with a token in an `Authorization: Bearer`
header. The portal answers in JSON: whether the device is allowed, its level (`standard` or
`elevated`) and, for a device it knows, the owner's name. An allowed phone joins; a refused one is
kept out; anything else means "Guest verification is unavailable" and the guest can try again. The
check is repeated on every action that changes something, so a device revoked in the portal stops
being able to act within a few seconds. A phone the portal marks `elevated` is an admin without
typing a code (see [Two sources of admin](#two-sources-of-admin)), and the name the portal gives
is the name the guest joins under (see [The guest's name](#the-guests-name)).

Addresses below are examples (RFC 1918 / RFC 5737): guest VLAN `10.0.20.0/24`, TV `192.168.1.40`,
reverse proxy `192.0.2.10`.

## Contents

- [What the portal provides](#what-the-portal-provides)
- [Settings on the TV](#settings-on-the-tv)
- [Setup on the portal: the lookup token and network](#setup-on-the-portal-the-lookup-token-and-network)
- [Setup on the TV: which address is the phone's](#setup-on-the-tv-which-address-is-the-phones)
- [What happens when](#what-happens-when)
- [Design decisions](#design-decisions)
- [Two sources of admin](#two-sources-of-admin)
- [The guest's name](#the-guests-name)
- [Privacy](#privacy)
- [Checking it on the real network](#checking-it-on-the-real-network)

## What the portal provides

`GET /auth/lookup?ip=<address>`, with `Authorization: Bearer <token>`. It is a lookup for one
address, not a ForwardAuth check: Couchside does **not** call `/auth/verify` at all any more (which
no longer returns `X-Guest-Access` or `X-Guest-Name`).

- The endpoint is **off** (`404`) unless the portal has both `GUEST_LOOKUP_TOKENS` and
  `GUEST_LOOKUP_NETWORKS` set.
- It answers only a caller whose TCP peer address is in `GUEST_LOOKUP_NETWORKS` (forwarding headers
  are never read) and that sends one of the tokens in `GUEST_LOOKUP_TOKENS`.
- Answers:

| Answer | Meaning |
|---|---|
| `200 {"allowed": true, "access": "standard", "name": "Maya Chen"}` | a known device; `name` is its owner's name or `null` |
| `200 {"allowed": true, "access": "elevated", "name": "Maya Chen"}` | the same, and the portal marks the device elevated |
| `200 {"allowed": true, "access": "outside-untrusted-networks", "name": null}` | the phone is outside the portal's guest networks (for example the home LAN); no device was looked up |
| `200 {"allowed": false}` | an unknown, revoked or blocked device |
| `400` | bad `ip` |
| `401` | wrong token |
| `403` | the TV is not in `GUEST_LOOKUP_NETWORKS` |
| `404` | the endpoint is off |
| `503` | the portal could not look the device up |

## Settings on the TV

Settings → **Guest mode**, with the remote (OK changes a row; OK on a text field starts typing,
Enter or Back keeps it):

| Setting | Default | Values |
|---|---|---|
| **Guest Wi-Fi check** | Off | Off / On |
| **Portal check timeout** | 3 s | 1, 2, 3, 5, 10 s (any whole number 1–10 is valid in the file) |
| **Guest Wi-Fi portal address** | `http://guest-wifi-portal:8080` | `http://` or `https://`, host and port only: no path, query, user name or password |
| **Portal lookup token** | empty | one of the portal's `GUEST_LOOKUP_TOKENS`; it is only sent to the address above |
| **Trusted reverse proxies** | empty (trust nobody) | addresses or networks, separated by commas or spaces; `0.0.0.0/0` and `::/0` are refused |

The rows below the switch appear once it is on. The note above the address shows the base URL the
TV asks; with the default it is:

```text
http://guest-wifi-portal:8080/auth/lookup
```

Couchside only ever requests that URL: the configured base, the fixed path `/auth/lookup` and the
phone's address as the one query value. `guest-wifi-portal` is the portal's name on its Docker
network; the TV can only use it if your DNS resolves it. Otherwise enter the address the TV can
reach (for example `http://192.168.1.20:8080`, the portal's own address; see the next section for why
not the reverse proxy).

**The token field.** The note under it reads "Portal lookup token — one of the portal's
GUEST_LOOKUP_TOKENS; it is only sent to the address above". Press OK, then paste or type the token;
it shows dots while you type, and Enter saves it. Once saved the field says "Saved — leave empty to
keep it" and never shows the token again. The token is stored in its own file, `portal_token`
(mode 0600), next to `settings.json` (`~/.config/couchside/portal_token`); it is never in
`settings.json`, never logged and never sent to a phone.

The other settings are stored in Couchside's `settings.json` as `guest_portal_enabled`,
`guest_portal_url`, `guest_portal_timeout` and `guest_trusted_proxies`. The old
`guest_portal_access` setting (the "Portal check to pass" row) is gone; a leftover key in
`settings.json` is ignored and disappears on the next save. A hand-edited value that doesn't
validate doesn't fall back to "off": every check is then "unavailable", so nobody joins until it is
fixed. The same holds with the check on and **no token saved**: every check is "unavailable" and
nothing is sent.

## Setup on the portal: the lookup token and network

On the portal, set both:

- `GUEST_LOOKUP_TOKENS`: the token Couchside sends, plain or as `sha256:<hex>` (make that with
  `python -m app.hashtoken`). Enter the same token on the TV under **Portal lookup token**.
- `GUEST_LOOKUP_NETWORKS`: must contain **the TV's address as the portal sees it**. The portal uses
  the TCP peer; forwarding headers are never read. If the TV is `192.168.1.40` on the LAN and
  reaches the portal directly:

  ```ini
  GUEST_LOOKUP_NETWORKS=192.168.1.40/32
  ```

  Add the TV's IPv6 address too if it reaches the portal over IPv6, and give the TV a fixed address
  (a DHCP reservation).

**Use the portal's direct address, not the reverse proxy.** Through a proxy the portal would see
the proxy's address (`192.0.2.10`), and listing the proxy in `GUEST_LOOKUP_NETWORKS` would leave
only the token between any guest and the endpoint.

**`TRUSTED_PROXIES` is no longer needed.** An earlier version of this branch had the TV ask
`/auth/verify`, which meant adding the TV to the portal's `TRUSTED_PROXIES`. That entry is not used
any more: **remove the TV from `TRUSTED_PROXIES`** (the portal's own proxy entry stays).

If the token is wrong the portal answers `401`; if the TV is missing from `GUEST_LOOKUP_NETWORKS`,
`403`; if either variable is unset, `404`. Couchside shows each of these as "Guest verification is
unavailable", never as "denied", so a mistake in the setup locks guests out (it fails closed, not
open) without looking like a refusal of that guest.

**What this means.** The portal's answer now grants admin, and Couchside sends the portal a token.
Whoever can answer at the configured portal address can therefore make any phone an admin and can
read the token. Use the portal's direct address, on a network you trust.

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
`outside-untrusted-networks`: everyone joins as a plain guest and nobody becomes an admin through
the portal. It is still worth checking, because then nobody is refused either. Check this (see the list at the end): the
portal's README notes inter-VLAN traffic is routed, not NAT'd, by default on OPNsense.

## What happens when

The portal's JSON answer to one lookup:

| Portal answer | On join | On a later action |
|---|---|---|
| `allowed: true`, `access: "standard"` | joins as a plain guest, under the portal's name if it gives one (see [The guest's name](#the-guests-name)) | allowed; the pass is remembered for 5 s for that address, with its level |
| `allowed: true`, `access: "elevated"` | joins and is an admin without a code, under the portal's name | allowed; the guest is an admin |
| `allowed: true`, `access: "outside-untrusted-networks"` | joins as a plain guest who types a name (any name sent is ignored) | allowed; a portal-given admin ends |
| `allowed: false` | "This phone isn't allowed to join: sign in to the guest Wi-Fi first, or ask the host" — no session | the guest leaves the party at once (admin rights too); the phone goes back to the join screen with that message; they can join again once the portal allows it |
| `401`, `403`, `404`, `503`, `400` or any other status | "Guest verification is unavailable" with **Try again** — no session | the action is refused with "Guest verification is unavailable"; the guest stays in the party, admin rights included |
| a redirect (`3xx`) | as above (redirects are never followed) | as above |
| a `200` that is not exactly one of the shapes above (extra keys, wrong types, not JSON, over 4096 bytes) | as above | as above |
| timeout (the configured seconds, connection included), connection refused, reset, not HTTP | as above | as above |
| check on but no token saved; the phone's address can't be told (see above) | as above, no request is made | as above |

Checked actions: joining, asking for the guest's name (`api/name`), search, add, skip, boost,
entering an admin code and every admin tool.
Reading the page and the queue (`state`, artwork, the live-update socket) isn't checked: phones
poll `state` every few seconds and it changes nothing. A phone that is turned away gets "Enter your
name first" from `state` and sees the join screen.

## Design decisions

- **5 s positive cache (constant).** A pass is remembered for 5 seconds per address, with the level
  it was given with, so a guest tapping around costs at most one portal request every 5 s. The
  portal itself reuses its IP → MAC table for `FORWARD_AUTH_NEIGHBOR_CACHE_SECONDS` (5 s by
  default), so a revocation already takes up to that long there; Couchside adds at most another 5 s.
  Joins always ask afresh, and denials and failures are never remembered (a denial also wipes a
  remembered pass).
- **Outage on a later action refuses the action but keeps the guest.** A portal restart or a blip
  shouldn't sign the whole party out and make everyone type their name again. It can't be used to
  keep acting during an outage: every action is refused while the portal can't answer, admin
  actions included; the only window is the 5 s pass remembered from the last real answer for that
  address. A wrong token or a TV missing from `GUEST_LOOKUP_NETWORKS` behaves the same way.
- **Bound to the verified address.** Each guest remembers the address the portal last let in. A
  request with that guest's device id from a different address is checked afresh for the new
  address (the remembered pass isn't used) before it is honoured; a refusal there ends the guest's
  place in the party.
- **Bounded waiting.** Each check has one deadline (the timeout) covering connection and answer;
  concurrent checks of the same address share one request; at most 16 different addresses are
  checked at once, and a 17th is "unavailable" at once instead of queueing. At most 4096 bytes of
  the answer are read. Checks run on the app's event loop (asyncio, like the rest of the guest
  server) and never block the TV's UI.
- **Fail closed.** Only a `200` with exactly the documented JSON lets anyone in. Bad hand-edited
  settings and a missing token make every check unavailable.
- **One narrow request.** `GET` of the fixed URL with the token and `User-Agent: Couchside`: no
  `X-Forwarded-For`, no cookies, no redirects, and proxy settings from the environment are ignored.

## Two sources of admin

A guest is an admin when **either** of two things says so, and Couchside keeps them apart:

- **Host-granted:** the 6-digit admin code, or **Promote** on the TV, as before. It lasts until the
  host revokes it or guest mode ends.
- **Portal-granted:** the portal's last fresh answer for the phone said `elevated`. Couchside
  doesn't store a level for later; it applies the portal's level on every fresh answer.

How they interact:

- **Demoted in the portal:** the admin page goes away on the guest's next checked action (within
  about 10 s with the pass cache). Host-granted admin stays.
- **Promoted in the portal:** the guest becomes an admin on their next checked action or when the
  page is reloaded.
- **The remembered 5 s pass** keeps the level it was given with (and still carries no name).
- **Revoke on the TV wins.** A revoked guest stays a plain guest for the rest of the guest-mode
  session whatever the portal says, even after leaving and rejoining, until the host uses Promote
  or the guest redeems a code.
- **Admin endpoints ask the portal first** and then check the admin flag, so a change in the portal
  counts on the very next request. A refusal (`allowed: false`) removes the guest and so their
  admin rights; an outage keeps them but refuses the action.
- Admins still cannot act on other admins.
- The TV shows the existing "<name> is now an admin" toast once per guest per session for a portal
  admin.
- A phone on the home LAN (`outside-untrusted-networks`) is a plain guest and uses the admin code.

## The guest's name

The owner asked that a phone the portal approves gets its name automatically. Couchside reads it
from the same `/auth/lookup` answer that lets the phone in; nothing else is asked.

### What the portal sends

In the `name` field of a `200 {"allowed": true, ...}` for a device it **identified** (`access` is
`standard` or `elevated`) whose owner has a name: the owner's display name as plain JSON text.
`null` when there is none, and always `null` for `outside-untrusted-networks` (no device was looked
up there). A revoked or blocked device gets `{"allowed": false}` and no name.

**Why the person's name, not the device's.** The person's `display_name` comes from the owner's
address book (CardDAV) and the guest proved who they are to sign in (phone number and birthday, or
the owner's approval). The device's name is `nickname or hostname`: the nickname is typed by the
guest when they register the device, the host name is whatever the phone announces over DHCP, so
either could say anything ("Maya's iPhone" on Sam's phone). "Maya's Phone" would add nothing true
to the person's name and doesn't fit the 24 characters a guest name has on the TV.

### What Couchside does with it

- It reads `name` only beside `access` `standard` or `elevated` and ignores it otherwise.
- A name over 1024 characters, or one that isn't text, is treated as no name; the guest still joins:
  a name never decides access.
- It cleans the name for display: Unicode NFC; line breaks, tabs and other spaces become one space;
  control characters, bidi overrides and isolates, zero-width and other invisible format
  characters are dropped; at most 24 characters (the limit for a typed name), cut at a word where it
  can be. An empty result is no name.
- It is plain text everywhere: the guest page sets it with `textContent` only (the page has no
  `innerHTML`), and every text on the TV uses `Text.PlainText`. `<b>Maya</b>` shows as those
  characters.
- Nothing about it is logged, and it isn't kept anywhere but on the guest (like a typed name).
  A remembered 5-second pass carries no name: only a fresh answer does.

### `GET /g/<token>/api/name`

Which name this phone would join under without typing one:

| Situation | Answer |
|---|---|
| check on, portal lets the phone in and names it | `200 {"name": "Maya Chen"}` |
| check on, portal lets it in without a usable name (a device without an owner, a phone outside the guest networks, a name over 1024 characters) | `200 {"name": null}` |
| check on, portal says no | `403 {"error": …, "code": "portal_denied"}` |
| check on, portal can't answer, or the phone's address can't be told | `503 {"error": …, "code": "verification_unavailable"}` |
| check off | `200 {"name": null}`, nobody is asked |
| wrong or old party link | `403`, nobody is asked |

It is about **the caller's own address** only, worked out exactly as for every check (the socket's
peer, or `X-Forwarded-For` only from a trusted reverse proxy). It takes no address, name or device
parameter, and the portal is asked afresh every time (never from the 5-second pass). It is rate
limited like joining (10 at once, then one every 6 s per connecting address). It doesn't need a
device id and changes nothing.

### Joining under it: automatic and fixed

- When the page opens, it asks `api/name`. With a name it joins straight away under it ("Hi Maya
  Chen"); the name field is hidden and the join screen, if it shows (after an error), says
  "You'll show up on the TV as Maya Chen". Without a name the page is as before: the saved name
  joins automatically, or the guest types one.
- The name is **fixed**, not prefilled-and-editable. The owner asked for it to be automatic, and
  an editable field would make it a suggestion that a guest could change into anything, which is no
  better than typing. The server enforces this: on joining it asks the portal afresh, and when the
  portal names the phone, that name is used and whatever the phone posted is ignored, so a guest
  can't claim another person's name by posting it. Without a portal name, the posted name is
  required and checked as before.
- A **typed** name can't be the name another guest has from the portal (compared ignoring case):
  "Someone else at the party has that name — pick another". Two phones of the same person, both
  named by the portal, may share it.
- The name is set when joining. A guest whose address changes is checked again for access (see
  "Bound to the verified address") but keeps their name; joining again (reloading the page) takes
  the portal's current name.
- A revoked device gets `403` from `api/name` at once (no remembered name), and leaves the party on
  its next action as before.

With the check **off**, `api/name` answers `{"name": null}` without asking anyone and joining works
exactly as before.

## Privacy

The only data Couchside sends to the portal is the phone's IP address, in the `ip` query value of a
`GET` to the fixed URL, and the lookup token. It doesn't send the guest's name, device id, cookies,
other headers, or a body; it keeps no cookies from the portal and ignores proxy settings from the
environment. It reads only the status code and at most 4096 bytes of the JSON answer.

The token is stored in its own `0600` file, is only sent to the configured portal address, and is
never logged or sent to a phone.

The name goes only to the phone it belongs to (`api/name`, the join answer) and, like every guest
name, to the TV and to the other guests' pages as "Added by" and in the admins' guest list.

## Checking it on the real network

Automated tests use a stand-in portal on `127.0.0.1` that answers as the real one does. On the real
network, with **Guest Wi-Fi check** on, the token saved on the TV and the TV's address in the
portal's `GUEST_LOOKUP_NETWORKS`:

1. From the TV, `curl -i -H "Authorization: Bearer $(cat ~/.config/couchside/portal_token)" '<portal>/auth/lookup?ip=192.0.2.1'`
   answers `200 {"allowed": true, "access": "outside-untrusted-networks", "name": null}` (192.0.2.1
   is outside the guest networks). A `401` means the token is wrong, a `403` that the portal doesn't
   see the TV's address in `GUEST_LOOKUP_NETWORKS`, a `404` that the endpoint is off.
2. **Registered device** on the guest Wi-Fi: joins as a plain guest (`standard`), under its owner's
   name.
3. **Elevated device** on the guest Wi-Fi: joins and gets the admin panel without a code. Demote it
   in the portal: within about 10 s the panel goes away on its next action.
4. **Unregistered device** on the guest Wi-Fi: refused with the sign-in message.
5. **Portal stopped**: joining shows "Guest verification is unavailable" with Try again; a guest
   already in can't add or skip until it is back (a few seconds after the last pass), but stays in
   the party; starting the portal and Try again works.
6. **Device on the home LAN** (outside the guest networks): joins as a plain guest, types a name,
   and needs the admin code.
7. **Revoke** a joined guest's device in the portal: within about 10 s their next add or skip
   sends them back to the join screen.
8. **Wrong token** (change it on the TV): joining shows "Guest verification is unavailable", not the
   sign-in message.
9. **Automatic name**: from the TV, `curl -s -H "Authorization: Bearer …" '<portal>/auth/lookup?ip=<a registered guest phone's address>'`
   shows the owner's `name`. That phone, opening the QR link, joins as "Hi <name>" without a name
   field, and the TV's queue says "Added by <name>".
10. **Name of someone with an accent or emoji** in the address book (for example "Zoë"): shows
    correctly on the phone and on the TV.
11. **A device without an owner** (or a phone on the home LAN): the name field appears as before.
12. **Revoke** a named guest's device: reloading their page shows the sign-in message, not their name.
13. Confirm the TV sees phones' real guest addresses: with a guest phone's page open, `ss -tn
   'sport = :8780'` on the TV must list the phone's guest-network address (`10.0.20.x`), not the
   router's or a proxy's (see "The TV must see the phone's real guest-network address"). Behind a
   reverse proxy, list the proxy under **Trusted reverse proxies** instead.
