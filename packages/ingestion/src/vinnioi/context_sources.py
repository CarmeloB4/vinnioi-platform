"""Canali di contesto: allowlist per percorso e qualificazione separata per editore."""

import re
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup

from vinnioi.transport import Fetcher

# canale -> (source_id, host). Le ordinanze hanno un canale per Comune: ordinances_<ISTAT>.
CONTEXT_CHANNELS = {
    "regione_invasi": ("regione_adb", "www.regione.sicilia.it"),
    "sias_climate": ("sias", "www.sias.regione.sicilia.it"),
    "opencoesione_projects": ("opencoesione", "opencoesione.gov.it"),
}
SOURCE_NAMES = {
    "regione_adb": "Regione Siciliana, Autorità di Bacino del Distretto Idrografico",
    "sias": "SIAS, Servizio Informativo Agrometeorologico Siciliano",
    "opencoesione": "OpenCoesione, Dipartimento per le politiche di coesione",
    "comune": "Albi pretori dei Comuni",
}
_PATHS = {
    "regione_invasi": (
        r"/la-regione-informa/pubblicati-dati-invasi-[a-z0-9-]+",
        r"/(?:system|sites/default)/files/\d{4}-\d{2}/[A-Za-z0-9_.-]*[Vv]olumi_invasi[A-Za-z0-9_.-]*\.pdf",
    ),
    "sias_climate": (r"/[A-Za-z0-9_./-]*",),
    "opencoesione_projects": (
        r"/it/dati/progetti/[a-z0-9_-]+/",
        r"/(?:it/opendata|media/opendata)/[A-Za-z0-9_./-]*",
    ),
}
ORDINANCE_CHANNEL = re.compile(r"^ordinances_(084\d{3})$")


def _plain(parsed) -> bool:
    return (
        parsed.scheme == "https"
        and not parsed.fragment
        and not parsed.query
        and not parsed.username
        and "%" not in parsed.path
        and not any(part in {".", ".."} for part in unquote(parsed.path).split("/"))
    )


def allowed_context_url(url: str, channel: str, registry: dict | None = None) -> bool:
    parsed = urlsplit(url)
    if not _plain(parsed):
        return False
    if ORDINANCE_CHANNEL.match(channel):
        # L'host dell'albo è dichiarato nel registro del singolo Comune, mai dedotto.
        host = (registry or {}).get(channel, {}).get("host")
        return bool(host) and parsed.netloc == host
    if channel not in CONTEXT_CHANNELS or parsed.netloc != CONTEXT_CHANNELS[channel][1]:
        return False
    return any(re.fullmatch(pattern, parsed.path) for pattern in _PATHS[channel])


def context_channel_for_url(url: str, registry: dict | None = None) -> str:
    for channel in CONTEXT_CHANNELS:
        if allowed_context_url(url, channel):
            return channel
    for channel in registry or {}:
        if ORDINANCE_CHANNEL.match(channel) and allowed_context_url(url, channel, registry):
            return channel
    raise PermissionError("Provenienza fuori dai canali di contesto qualificati")


def discover_reservoir_tables(html: str, *, page_url: str) -> list[str]:
    """Soli allegati tabellari del comunicato mensile; i grafici non sono acquisiti."""
    found = []
    for anchor in BeautifulSoup(html, "html.parser").select("a[href]"):
        url = urljoin(page_url, anchor["href"])
        if (
            allowed_context_url(url, "regione_invasi")
            and url.endswith(".pdf")
            and "tabella" in url.lower()
            and url not in found
        ):
            found.append(url)
    if not found:
        raise ValueError("Nessun prospetto tabellare: possibile variazione del markup")
    return found


class ContextFetcher(Fetcher):
    """Unico connettore remoto di contesto: il comunicato mensile sugli invasi."""

    def __init__(self, client, *, channel: str, approved: bool):
        super().__init__(client, approved)
        if channel != "regione_invasi":
            raise ValueError("Nessun connettore remoto qualificato per questo canale")
        self.channel = channel

    def fetch(self, url: str) -> bytes:
        if not allowed_context_url(url, self.channel):
            raise ValueError("URL fuori dall'allowlist del canale")
        from urllib.robotparser import RobotFileParser

        from vinnioi.transport import USER_AGENT

        if self.robots is None:
            host = CONTEXT_CHANNELS[self.channel][1]
            raw = self._get(f"https://{host}/robots.txt", 512_000).decode("utf-8")
            if "<html" in raw.lower() or "user-agent:" not in raw.lower():
                raise PermissionError("robots.txt non interpretabile")
            self.robots = RobotFileParser()
            self.robots.parse(raw.splitlines())
        if not self.robots.can_fetch(USER_AGENT, url):
            raise PermissionError("Acquisizione vietata da robots.txt")
        self.delay = max(self.delay, self.robots.crawl_delay(USER_AGENT) or 0)
        return self._get(url, 5_000_000)
