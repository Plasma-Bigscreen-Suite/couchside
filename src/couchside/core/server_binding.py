"""Which Music Assistant server the saved token may be sent to. Qt-free.

The token is bound to the address of the server it was used with (kept in
`token_server.json`, 0600, next to the token). Discovery answers come from anyone on the
LAN, so they never move the token on their own: a different address is only used after
the person at the TV says yes. The server ID Music Assistant reports is kept too, as a
consistency hint only; anything announced over mDNS can be made up.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from couchside.core.discovery import MassServer
from couchside.core.paths import config_dir
from couchside.core.settings import _atomic_write

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class TokenBinding:
    # None: a token typed in with discovery on, not used yet; it is bound to the first
    # server it logs in to (as the first setup always worked).
    base_url: str | None
    server_id: str | None = None


@dataclass(frozen=True)
class ServerQuestion:
    """Ask before the token goes to `new_url`."""
    old_url: str | None      # None: an install from before the binding, no address recorded
    new_url: str
    same_id: bool | None     # it announces the stored server ID (None: nothing to compare)


def _binding_path() -> Path:
    return config_dir() / "token_server.json"


def load_binding(path: Path | None = None) -> TokenBinding | None:
    """None when there is no usable file: a token saved before the binding existed."""
    try:
        data = json.loads((path or _binding_path()).read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        log.warning("Ignoring unreadable token binding: %s", e)
        return None
    if not isinstance(data, dict):
        return None
    url, sid = data.get("base_url"), data.get("server_id")
    if not (url is None or (isinstance(url, str) and url)) or not (sid is None or isinstance(sid, str)):
        log.warning("Ignoring token binding with wrong types")
        return None
    return TokenBinding(url, sid or None)


def save_binding(binding: TokenBinding, path: Path | None = None) -> None:
    _atomic_write(path or _binding_path(),
                  json.dumps({"base_url": binding.base_url, "server_id": binding.server_id}), mode=0o600)


def address_key(url: str) -> str:
    """One spelling per address: scheme and host lower case, the default port filled in."""
    parts = urlsplit(url.strip())
    scheme, host = parts.scheme.lower(), (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        return url.strip().rstrip("/").lower()
    port = port or {"http": 80, "https": 443}.get(scheme)
    if ":" in host:
        host = f"[{host}]"
    return f"{scheme}://{host}:{port}{parts.path.rstrip('/')}"


def same_address(a: str | None, b: str | None) -> bool:
    return a is not None and b is not None and address_key(a) == address_key(b)


def pick(binding: TokenBinding | None, servers: list[MassServer], declined: set[str],
         asking: ServerQuestion | None) -> tuple[str | None, ServerQuestion | None]:
    """After discovery: the address the token may go to now (the bound one, or None for an
    install with no address recorded) and the question to show, if any.

    A server announced at the bound address asks nothing (it is retried). Otherwise the
    first announced address not declined this session is asked about; a question already
    on screen stays while its address is still announced, so it does not change under
    the remote."""
    bound = binding.base_url if binding is not None else None
    if bound is not None and any(same_address(s.base_url, bound) for s in servers):
        return bound, None
    candidates = [s for s in servers if address_key(s.base_url) not in declined]
    if asking is not None and any(same_address(s.base_url, asking.new_url) for s in candidates):
        return bound, asking
    if not candidates:
        return bound, None
    new = candidates[0]
    known_id = binding.server_id if binding is not None else None
    return bound, ServerQuestion(old_url=bound, new_url=new.base_url,
                                 same_id=(new.server_id == known_id) if known_id else None)


def question_text(q: ServerQuestion) -> tuple[str, str]:
    """Title and body for the question on the TV."""
    if q.old_url is None:
        return ("Send your login to this Music Assistant?",
                (f"Couchside now remembers which Music Assistant your login belongs to. "
                 f"It found one at {q.new_url}. Choose Use this address only if this is your "
                 f"server; until then nothing is sent to it."))
    if q.same_id is True:
        note = " It gives the same server ID as before, but that can't be checked."
    elif q.same_id is False:
        note = " It gives a different server ID."
    else:
        note = ""
    return ("Use a different Music Assistant?",
            (f"Your login belongs to the Music Assistant at {q.old_url}, which isn't answering. "
             f"Another one announced itself at {q.new_url}.{note} Choose Use this address only "
             f"if you moved your server; Couchside keeps trying the old address."))
