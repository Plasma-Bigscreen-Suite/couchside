"""App settings (JSON) and the credentials (each in its own 0600 file: the MA token, the DeepL key,
the guest Wi-Fi portal's lookup token). Keys in settings.json that are no longer settings (such as
the removed guest_portal_access) are ignored."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from couchside.core.paths import config_dir

log = logging.getLogger(__name__)


@dataclass
class AppSettings:
    server_url: str | None = None
    player_name: str = "Living Room TV"
    qr_caption: str = "Scan to add songs"
    lyrics_enabled: bool = True
    visualizer_enabled: bool = True
    lyrics_size: str = "medium"  # small | medium | large
    lyrics_language: str = "romanized"  # romanized | original | english_only
    lyrics_translate: bool = False  # English translation under each line
    translate_service: str = "google"  # google | deepl | libretranslate
    libretranslate_url: str | None = None
    guest_skips: int = 3
    guest_boosts: int = 2
    guest_max_waiting: int = 3
    guest_cooldown: int = 0  # seconds between a guest's adds
    guest_public_url: str | None = None
    # the guest page's port on this TV; not 8765, which Bigscreen Bridge uses
    guest_port: int = 8780
    # Optional check of joining guests against the guest Wi-Fi portal (docs/guest-portal.md). Its
    # lookup token is a secret of its own (load_secret("portal_token")), never kept here.
    guest_portal_enabled: bool = False
    guest_portal_url: str = "http://guest-wifi-portal:8080"
    guest_portal_timeout: int = 3              # seconds, 1..10
    guest_trusted_proxies: str = ""            # reverse proxies whose X-Forwarded-For counts; "" = none
    autostart_requested: bool = False
    # Not Sendspin's default (8927/8928) so it can't clash with another Sendspin on the host.
    sendspin_port: int = 8937
    # How the speaker reaches Music Assistant (file-only for now): "auto" dials Music
    # Assistant's Sendspin server when its address is known and listens (on sendspin_port,
    # found over mDNS) when it isn't or no server answers; "listen" only ever listens.
    sendspin_connection: str = "auto"
    sendspin_server_port: int = 8927           # Music Assistant's Sendspin server (path /sendspin)
    sendspin_audio_device: str | None = None   # None = Sendspin's default output
    sendspin_delay_ms: int = 0
    visualizer_source: str | None = None       # None = what this TV is playing
    visualizer_intensity: float = 1.0          # 0..2.4: how hard the visualizer hits on a beat
    visualizer_mode: str = "radial"            # radial | flow | bars | edge (also behind Now Playing)
    visualizer_colours: str = "accent"         # accent | rainbow | beat (a new colour on each beat)
    visualizer_edges: bool = False             # edge lights over every picture, not only their own mode
    lyrics_shown: bool = False                 # Now Playing shows the words in place of the cover
    lyrics_visualizer: bool = True             # ...with the visualizer moving behind them
    accent: str = "teal-pink"                  # colour pair (see the controller's ACCENTS)
    # what auto-play picks songs from while guest mode is on: [{"uri", "name", "source"}]
    autoplay_playlists: list[dict] = field(default_factory=list)


MAX_AUTOPLAY_PLAYLISTS = 10
_ENTRY_LIMITS = {"uri": 500, "name": 200, "source": 100}


def clean_playlists(value) -> list[dict]:
    """The auto-play list as stored: each entry exactly {"uri", "name", "source"} (strings, the
    URI not empty), no URI twice, at most 10. Anything else is dropped."""
    out: list[dict] = []
    if not isinstance(value, list):
        return out
    for entry in value:
        if not isinstance(entry, dict):
            continue
        clean = {k: entry.get(k) for k in _ENTRY_LIMITS}
        if (not all(isinstance(v, str) and len(v) <= _ENTRY_LIMITS[k] for k, v in clean.items())
                or not clean["uri"] or any(e["uri"] == clean["uri"] for e in out)):
            continue
        out.append(clean)
        if len(out) == MAX_AUTOPLAY_PLAYLISTS:
            break
    return out


def _settings_path() -> Path:
    return config_dir() / "settings.json"


def _token_path() -> Path:
    return config_dir() / "token"


def load_settings(path: Path | None = None) -> AppSettings:
    path = path or _settings_path()
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return AppSettings()
    except (OSError, ValueError) as e:
        log.warning("Ignoring unreadable settings %s: %s", path, e)
        return AppSettings()
    if not isinstance(data, dict):
        return AppSettings()
    defaults = AppSettings()
    values = {}
    for f in fields(AppSettings):
        if f.name not in data:
            continue
        value = data[f.name]
        default = getattr(defaults, f.name)
        if isinstance(default, bool):
            ok = isinstance(value, bool)
        elif isinstance(default, float):
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
            value = float(value) if ok else value
        elif default is None:
            ok = value is None or isinstance(value, str)
        else:
            ok = isinstance(value, type(default))
        if ok and f.name == "autoplay_playlists":
            value = clean_playlists(value)
        if ok:
            values[f.name] = value
        else:
            log.warning("Ignoring setting %s with wrong type", f.name)
    return AppSettings(**values)


def _atomic_write(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def save_settings(settings: AppSettings, path: Path | None = None) -> None:
    _atomic_write(path or _settings_path(), json.dumps(asdict(settings), indent=2))


def load_token(path: Path | None = None) -> str | None:
    try:
        token = (path or _token_path()).read_text().strip()
    except OSError:
        return None
    return token or None


def save_token(token: str, path: Path | None = None) -> None:
    _atomic_write(path or _token_path(), token.strip(), mode=0o600)


def load_secret(name: str) -> str | None:
    """A credential kept in its own 0600 file next to settings.json (never in it)."""
    return load_token(config_dir() / name)


def save_secret(name: str, value: str) -> None:
    save_token(value, config_dir() / name)


def normalize_server_url(url: str) -> str | None:
    """Turn what a user typed with a remote into an MA base URL (None = use discovery)."""
    url = url.strip().rstrip("/")
    if not url:
        return None
    if "://" not in url:
        url = f"http://{url}"
    if url.startswith("http://") and url.count(":") < 2:  # plain LAN host, no port
        url = f"{url}:8095"
    return url
