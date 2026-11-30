"""Qualificazione per canale e per uso, senza interpretare robots come licenza."""

from datetime import UTC, date, datetime
from urllib.parse import urlsplit

from vinnioi.aica import allowed_url
from vinnioi.source_http import CHANNELS, allowed_page


def channel_for_url(url):
    if allowed_url(url) and url.endswith(".pdf"):
        return "aica"
    for channel in CHANNELS:
        if allowed_page(url, channel):
            return channel
    raise PermissionError("Provenienza fuori dai canali qualificati")


def require_permissions(registry, channel, actions, *, now=None):
    now = now or datetime.now(UTC)
    value = registry.get(channel, {})
    if any(value.get(action + "_approved") is not True for action in actions):
        raise PermissionError("Uso non autorizzato per il canale")
    if not value.get("reviewed_by") or not value.get("evidence_sha256"):
        raise PermissionError("Revisione della fonte non verificabile")
    digest = value["evidence_sha256"]
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise PermissionError("Hash evidenza delle condizioni non valido")
    if not value.get("evidence_url", "").startswith("https://"):
        raise PermissionError("Evidenza delle condizioni mancante")
    if not (
        date.fromisoformat(value["checked_on"])
        <= now.date()
        <= date.fromisoformat(value["valid_until"])
    ):
        raise PermissionError("Qualificazione scaduta o futura")
    if "redistribution" in actions:
        parsed = urlsplit(value.get("license_url", ""))
        if parsed.scheme != "https" or not parsed.netloc or not value.get("attribution"):
            raise PermissionError("Licenza e attribuzione obbligatorie")
    return value
