"""Campionamento di verifica: pochi documenti reali, solo in locale, per collaudare i parser.

Non è acquisizione: niente archivio, storico, export o pubblicazione. Ha un permesso
proprio per canale (`sampling_approved`), che scade e non abilita nessun altro uso.
Il rapporto contiene conteggi, codici di errore e struttura dei documenti, mai testo
libero, indirizzi o titoli: si può condividere senza diffondere i contenuti.
"""

import argparse
import json
import tomllib
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

from vinnioi.aica import INDEX_URL, discover
from vinnioi.context_sources import ContextFetcher, discover_reservoir_tables
from vinnioi.events import discover_articles, parse_article
from vinnioi.integration_cli import INDEXES
from vinnioi.municipalities import normalize
from vinnioi.object_storage import sha256
from vinnioi.pdf import PDF_ERRORS, open_pdf, page_text, page_words
from vinnioi.reservoirs import parse_reservoir_table
from vinnioi.source_http import CHANNELS, PageFetcher
from vinnioi.table_parser import HEADERS, parse_interventions
from vinnioi.transport import Fetcher
from vinnioi.turnations import parse_calendar

SAMPLE_CHANNELS = ("aica", "aica_communications", "aica_turnations", "siciliacque_notices")
ALL_CHANNELS = (*SAMPLE_CHANNELS, "regione_invasi")
VALIDITY_DAYS = 30
MAX_DOCUMENTS = 5


def require_sampling(registry: dict, channel: str, *, now=None) -> None:
    """Permesso distinto da acquisizione, conservazione, elaborazione e ridistribuzione."""
    value = registry.get(channel, {})
    if value.get("sampling_approved") is not True or not value.get("sampling_approved_by"):
        raise PermissionError("Campionamento di verifica non approvato per il canale")
    try:
        approved = date.fromisoformat(value.get("sampling_approved_on", ""))
    except ValueError as error:
        raise PermissionError("Data di approvazione del campionamento mancante") from error
    today = (now or datetime.now(UTC)).date()
    if not approved <= today <= approved + timedelta(days=VALIDITY_DAYS):
        raise PermissionError("Approvazione del campionamento scaduta o futura")


def _private_folder(output: Path) -> Path:
    output = output.expanduser().resolve()
    if output.exists():
        raise ValueError("Usare una directory nuova per i campioni")
    for parent in output.parents:
        if (parent / ".git").exists():
            # I documenti di terzi non entrano mai in un repository, nemmeno ignorati.
            raise ValueError("La directory dei campioni deve stare fuori da ogni repository git")
    return output


def collect(
    registry: dict,
    channels: list[str],
    output: Path,
    *,
    limit: int = 3,
    reservoir_page: str | None = None,
    client=None,
    now=None,
) -> dict:
    if limit not in range(1, MAX_DOCUMENTS + 1):
        raise ValueError(f"Campione limitato a 1-{MAX_DOCUMENTS} documenti per canale")
    if not channels or set(channels) - set(ALL_CHANNELS):
        raise ValueError("Canale non previsto per il campionamento")
    if ("regione_invasi" in channels) != (reservoir_page is not None):
        raise ValueError("Il canale degli invasi richiede l'URL del comunicato, e viceversa")
    # Tutti i permessi prima della prima richiesta e prima di creare la directory.
    for channel in channels:
        require_sampling(registry, channel, now=now)
    folder = _private_folder(output)
    at = now or datetime.now(UTC)
    session = client or httpx.Client()
    samples, errors = [], {}
    folder.mkdir(mode=0o700, parents=True)

    def save(channel, url, content, kind, **extra):
        name = f"{len(samples):02d}-{sha256(content)[:12]}.{kind}"
        (folder / channel).mkdir(mode=0o700, exist_ok=True)
        (folder / channel / name).write_bytes(content)
        samples.append(
            dict(
                channel=channel,
                url=url,
                file=f"{channel}/{name}",
                sha256=sha256(content),
                bytes=len(content),
                **extra,
            )
        )

    try:
        for channel in channels:
            try:
                if channel == "aica":
                    fetcher = Fetcher(session, approved=True)
                    documents = discover(fetcher.fetch(INDEX_URL).decode("utf-8"))
                    # Il capoluogo ha il documento più lungo: prima quello, poi gli altri.
                    documents.sort(key=lambda d: normalize(d.comune) != "agrigento")
                    for document in documents[:limit]:
                        save(
                            channel,
                            document.url,
                            fetcher.fetch(document.url),
                            "pdf",
                            municipality=document.comune,
                        )
                elif channel == "regione_invasi":
                    fetcher = ContextFetcher(session, channel=channel, approved=True)
                    page = fetcher.fetch(reservoir_page).decode("utf-8")
                    for url in discover_reservoir_tables(page, page_url=reservoir_page)[:1]:
                        save(channel, url, fetcher.fetch(url), "pdf")
                else:
                    fetcher = PageFetcher(session, channel=channel, approved=True)
                    index = INDEXES[channel]
                    content = fetcher.fetch(index)
                    if channel == "aica_turnations":
                        save(channel, index, content, "html")
                        continue
                    urls = discover_articles(
                        content.decode("utf-8"), index_url=index, channel=channel
                    )
                    for url in urls[:limit]:
                        save(channel, url, fetcher.fetch(url), "html")
            except (httpx.HTTPError, ValueError, PermissionError) as error:
                # Un canale irraggiungibile o cambiato non blocca il collaudo degli altri.
                errors[channel] = type(error).__name__
    finally:
        if client is None:
            session.close()
    manifest = dict(
        purpose="verification_sampling",
        collected_at=at.isoformat(),
        channels=channels,
        samples=samples,
        errors=errors,
    )
    (folder / "samples.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def _pdf_structure(content: bytes) -> list[dict]:
    """Forma del documento senza contenuti: tabelle, colonne e intestazioni riconosciute."""
    pages = []
    try:
        with open_pdf(content) as document:
            for page in document.pages:
                tables = page.find_tables()
                words = page_words(page)
                headers = []
                for table in tables:
                    cells = table.rows[0].cells if table.rows else []
                    first = [
                        normalize(
                            " ".join(
                                w[4]
                                for w in words
                                if cell
                                and cell[0] <= (w[0] + w[2]) / 2 < cell[2]
                                and cell[1] <= (w[1] + w[3]) / 2 < cell[3]
                            )
                        )
                        for cell in cells
                    ]
                    # Intestazione nota: riportata. Sconosciuta: solo il numero di colonne.
                    headers.append(first if first == HEADERS else len(cells))
                pages.append(
                    dict(
                        tables=len(tables),
                        table_rows=[len(table.rows) for table in tables],
                        headers=headers,
                        words=len(words),
                        text_lines=len(page_text(page).splitlines()),
                    )
                )
    except PDF_ERRORS as error:
        return [dict(error=type(error).__name__)]
    return pages


def _html_structure(content: bytes) -> dict:
    soup = BeautifulSoup(content, "html.parser")
    classes = Counter(name for tag in soup.find_all(class_=True) for name in tag.get("class", []))
    return dict(
        tables=len(soup.find_all("table")),
        articles=len(soup.find_all("article")),
        time_elements=len(soup.find_all("time")),
        data_attributes=sorted(
            {key for tag in soup.find_all(True) for key in tag.attrs if key.startswith("data-")}
        )[:40],
        frequent_classes=dict(classes.most_common(40)),
    )


def _counts(values) -> dict:
    return dict(sorted(Counter(str(v) for v in values).items()))


def report(folder: Path) -> dict:
    folder = folder.expanduser().resolve()
    manifest = json.loads((folder / "samples.json").read_text())
    at = datetime.fromisoformat(manifest["collected_at"])
    results = []
    for sample in manifest["samples"]:
        content = (folder / sample["file"]).read_bytes()
        if sha256(content) != sample["sha256"]:
            raise ValueError("Campione modificato dopo la raccolta")
        channel, url = sample["channel"], sample["url"]
        entry = dict(channel=channel, sample=sample["sha256"][:12], bytes=sample["bytes"])
        try:
            if channel == "aica":
                parsed = parse_interventions(
                    content, source_url=url, municipality=sample["municipality"], observed_at=at
                )
                entry.update(
                    complete=parsed.complete,
                    errors=parsed.errors,
                    rows=len(parsed.rows),
                    expected_rows=parsed.expected_rows,
                    validation=_counts(r.validation_status for r in parsed.rows),
                    issues=_counts(i for r in parsed.rows for i in r.issues),
                    statuses=_counts(r.reported_status for r in parsed.rows),
                    networks=_counts(r.network_type for r in parsed.rows),
                    rows_without_address=sum(r.address is None for r in parsed.rows),
                    structure=_pdf_structure(content),
                )
            elif channel == "regione_invasi":
                table = parse_reservoir_table(content, source_url=url, acquired_at=at)
                entry.update(
                    complete=table.complete,
                    errors=table.errors,
                    rows=len(table.rows),
                    reference_date=table.reference_date and table.reference_date.isoformat(),
                    declared_total_mcm=table.declared_total_mcm,
                    validation=_counts(r.validation_status for r in table.rows),
                    issues=_counts(i for r in table.rows for i in r.issues),
                    structure=_pdf_structure(content),
                )
            elif channel == "aica_turnations":
                calendar = parse_calendar(content, source_url=url, acquired_at=at)
                entry.update(
                    complete=calendar.complete,
                    errors=_counts(calendar.errors),
                    rows=len(calendar.rows),
                    rows_with_date=sum(r.date is not None for r in calendar.rows),
                    municipalities=len({r.municipality_istat_code for r in calendar.rows} - {None}),
                    validation=_counts(r.validation_status for r in calendar.rows),
                    issues=_counts(i for r in calendar.rows for i in getattr(r, "issues", [])),
                    structure=_html_structure(content),
                )
            else:
                event = parse_article(
                    content, source_id=CHANNELS[channel][0], source_url=url, acquired_at=at
                )
                entry.update(parsed=event is not None, structure=_html_structure(content))
                if event:
                    entry.update(
                        categories=sorted(event.categories),
                        validation=str(event.validation_status),
                        issues=sorted(event.issues),
                        has_publication_date=event.published_on is not None,
                        municipalities=len(event.municipalities),
                        restoration_confirmed=event.restoration_confirmed,
                    )
        except (ValueError, *PDF_ERRORS) as error:
            entry.update(failed=type(error).__name__)
        results.append(entry)
    value = dict(
        purpose="verification_sampling",
        collected_at=manifest["collected_at"],
        collection_errors=manifest["errors"],
        results=results,
    )
    (folder / "report.json").write_text(json.dumps(value, indent=2) + "\n")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, default=Path("config/sources.toml"))
    sub = parser.add_subparsers(dest="command", required=True)
    gather = sub.add_parser("collect")
    gather.add_argument("--output", type=Path, required=True)
    gather.add_argument("--channel", action="append", choices=ALL_CHANNELS, required=True)
    gather.add_argument("--limit", type=int, default=3)
    gather.add_argument("--reservoir-page")
    summary = sub.add_parser("report")
    summary.add_argument("--input", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "report":
        print(json.dumps(report(args.input), indent=2))
        return
    manifest = collect(
        tomllib.loads(args.registry.read_text()),
        args.channel,
        args.output,
        limit=args.limit,
        reservoir_page=args.reservoir_page,
    )
    print(
        json.dumps(
            dict(
                samples=_counts(s["channel"] for s in manifest["samples"]),
                errors=manifest["errors"],
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
