"""Dataset di contesto: anteprima minimizzata e gateway fail-closed separato.

Il dataset operativo (schema 3) e la sua firma restano invariati. Il contesto ha un
proprio candidato, una propria revisione e un proprio manifest firmato: pubblicare gli
invasi non richiede e non implica alcuna approvazione dei dati AICA, e viceversa.
"""

import hmac
import json
from datetime import UTC, date, datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl

from vinnioi.archive import encode
from vinnioi.context_sources import ORDINANCE_CHANNEL, context_channel_for_url
from vinnioi.context_store import context_rows, initialize_context
from vinnioi.curated import PII
from vinnioi.indicators import compute_indicators
from vinnioi.municipalities import municipalities
from vinnioi.object_storage import sha256
from vinnioi.permissions import channel_for_url, require_permissions
from vinnioi.publication import (
    AUTOMATIC_ACTOR,
    AUTOMATIC_CHECKS,
    NothingToPublish,
    PublicationReview,
    require_automatic,
    sign_manifest,
)

USES = ["acquisition", "retention", "processing", "redistribution"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReservoirSummary(Strict):
    reading_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    reservoir_key: str
    label_original: str
    reference_date: date
    capacity_mcm: float | None
    volume_mcm: float
    previous_month_volume_mcm: float | None
    previous_year_volume_mcm: float | None
    usage_original: str | None
    has_footnote: bool
    volume_basis: Literal["gross_declared"]
    source_url: HttpUrl


class ClimateSummary(Strict):
    observation_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    station: str
    station_key: str
    municipality_istat_code: str | None
    period: str
    precipitation_mm: float | None
    mean_temperature_c: float | None
    estimated_by_source: bool
    source_url: HttpUrl


class InvestmentSummary(Strict):
    project_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_project_id: str
    cup: str | None
    title: str
    theme_original: str | None
    programming_cycle: str | None
    municipality_istat_codes: list[str]
    declared_status: str | None
    public_cost_eur: float | None
    payments_eur: float | None
    start_date: date | None
    planned_end_date: date | None
    actual_end_date: date | None
    data_reference_date: date | None
    project_url: HttpUrl | None
    source_url: HttpUrl


class OrdinanceSummary(Strict):
    ordinance_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    municipality_istat_code: str
    act_number: str
    issued_on: date
    kind: Literal["divieto_uso_potabile", "limitazione_uso", "revoca", "altro"]
    title: str
    scope_note: str | None
    revokes_ordinance_id: str | None
    health_judgement: Literal[False]
    source_url: HttpUrl


class ContextQuality(Strict):
    last_success_at: AwareDatetime | None
    review_records: int
    errors: int
    excluded_needs_review: int


class ContextDataset(Strict):
    schema_name: Literal["vinnioi-context"] = "vinnioi-context"
    schema_version: Literal[1] = 1
    generated_at: AwareDatetime
    publication_approved: Literal[False] = False
    data_origin: Literal["real", "synthetic", "empty"]
    reservoirs: list[ReservoirSummary] = Field(default_factory=list)
    climate: list[ClimateSummary] = Field(default_factory=list)
    investments: list[InvestmentSummary] = Field(default_factory=list)
    ordinances: list[OrdinanceSummary] = Field(default_factory=list)
    indicators: dict | None = None
    # Canali operativi (AICA, Siciliacque) da cui derivano gli indicatori pubblicati.
    indicator_channels: list[str] = Field(default_factory=list)
    quality: ContextQuality


class PublishedContext(ContextDataset):
    publication_approved: Literal[True] = True
    data_origin: Literal["real"] = "real"


SECTIONS = {
    "reservoirs": ("reservoir_reading", ReservoirSummary),
    "climate": ("climate_observation", ClimateSummary),
    "investments": ("investment_project", InvestmentSummary),
    "ordinances": ("municipal_ordinance", OrdinanceSummary),
}


def context_preview(store, *, include_indicators: bool = True) -> ContextDataset:
    connection = store.connection
    initialize_context(connection)
    origins = {
        row[0]
        for row in connection.execute("""SELECT data_origin FROM context_runs
            UNION SELECT data_origin FROM ingestion_runs""").fetchall()
    }
    if len(origins) > 1:
        raise ValueError("Storico con origini miste: anteprima rifiutata")
    sections = {
        name: [
            {field: row[field] for field in model.model_fields}
            for row in context_rows(connection, kind)
        ]
        for name, (kind, model) in SECTIONS.items()
    }
    last = connection.execute("""SELECT observed_at, report FROM context_runs
        WHERE status='completed' ORDER BY observed_at DESC LIMIT 1""").fetchone()
    report = json.loads(last[1]) if last else {}
    channels = set()
    if include_indicators:
        # Gli indicatori sugli interventi ereditano i vincoli di riuso dei canali operativi.
        for (url,) in connection.execute("""SELECT DISTINCT source_url FROM source_documents
            WHERE source_id IN ('aica', 'siciliacque')""").fetchall():
            channels.add(channel_for_url(url))
    return ContextDataset(
        generated_at=datetime.now(UTC),
        data_origin=next(iter(origins)) if origins else "empty",
        indicators=compute_indicators(store) if include_indicators else None,
        indicator_channels=sorted(channels),
        quality=dict(
            last_success_at=last[0].isoformat() if last else None,
            review_records=report.get("review_records", 0),
            errors=report.get("errors", 0),
            excluded_needs_review=connection.execute(
                "SELECT count(*) FROM context_records WHERE validation_status='needs_review'"
            ).fetchone()[0],
        ),
        **sections,
    )


def validate_context_candidate(raw: dict, registry: dict, *, now=None, allow_partial=False):
    """Restituisce dataset normalizzato e canali richiesti. Qualsiasi dubbio ferma tutto.

    allow_partial: l'ultimo run può avere documenti scartati; i record restano validati.
    """
    now = now or datetime.now(UTC)
    data = ContextDataset.model_validate(raw).model_dump(mode="json")
    if data["data_origin"] != "real" or data["publication_approved"]:
        raise ValueError("Occorre un candidato reale non ancora approvato")
    generated = datetime.fromisoformat(data["generated_at"].replace("Z", "+00:00"))
    if generated > now:
        raise ValueError("Generazione futura")
    if data["quality"]["errors"] and not allow_partial:
        raise ValueError("Ultimo run di contesto con errori: candidato non approvabile")
    known = {m["municipality_istat_code"] for m in municipalities()}
    channels = set(data["indicator_channels"])
    if data["indicators"] is None and channels:
        raise ValueError("Canali degli indicatori senza indicatori")
    for section, identifier in (
        ("reservoirs", "reading_id"),
        ("climate", "observation_id"),
        ("investments", "project_id"),
        ("ordinances", "ordinance_id"),
    ):
        ids = [row[identifier] for row in data[section]]
        if len(set(ids)) != len(ids):
            raise ValueError("Identificativo duplicato")
        for row in data[section]:
            channel = context_channel_for_url(row["source_url"], registry)
            expected = {
                "reservoirs": "regione_invasi",
                "climate": "sias_climate",
                "investments": "opencoesione_projects",
            }.get(section) or f"ordinances_{row['municipality_istat_code']}"
            if channel != expected:
                raise ValueError("Canale non coerente con il tipo di record")
            channels.add(channel)
            codes = row.get("municipality_istat_codes") or [row.get("municipality_istat_code")]
            if any(code is not None and code not in known for code in codes):
                raise ValueError("Comune non qualificato")
            for key in ("reference_date", "issued_on", "data_reference_date"):
                if row.get(key) and date.fromisoformat(row[key]) > generated.date():
                    raise ValueError("Data di riferimento futura")
            if row.get("period") and row["period"] > generated.strftime("%Y-%m"):
                raise ValueError("Periodo climatico futuro")
            # Campi liberi: blocco conservativo oltre alla revisione umana obbligatoria.
            for key in ("title", "scope_note", "label_original", "usage_original", "station"):
                if isinstance(row.get(key), str) and PII.search(row[key]):
                    raise ValueError("Possibili dati personali: minimizzazione richiesta")
    revocable = {row["ordinance_id"] for row in data["ordinances"]}
    if any(
        row["revokes_ordinance_id"] and row["revokes_ordinance_id"] not in revocable
        for row in data["ordinances"]
    ):
        raise ValueError("Revoca di un'ordinanza non presente nel dataset")
    if not channels:
        raise NothingToPublish("Candidato di contesto vuoto")
    return data, channels


def publish_context(
    candidate: bytes,
    registry: dict,
    review: PublicationReview | None,
    *,
    key: bytes,
    backup_id: str,
    now=None,
):
    """review=None: modalità automatica, con interruttore per ogni canale presente."""
    now = now or datetime.now(UTC)
    automatic = review is None
    if not automatic and (
        review.candidate_sha256 != sha256(candidate)
        or review.backup_id != backup_id
        or review.registry_sha256 != sha256(encode(registry))
    ):
        raise ValueError("Revisione non corrispondente a candidato, snapshot o registro")
    if not automatic and review.reviewed_at > now:
        raise ValueError("Revisione futura")
    data, channels = validate_context_candidate(
        json.loads(candidate), registry, now=now, allow_partial=automatic
    )
    generated = datetime.fromisoformat(data["generated_at"].replace("Z", "+00:00"))
    if not automatic and review.reviewed_at < generated:
        raise ValueError("Revisione precedente al candidato")
    permissions = {}
    for channel in sorted(channels):
        value = require_permissions(registry, channel, USES, now=now)
        if automatic:
            require_automatic(registry, channel)
        permissions[channel] = {
            k: value[k]
            for k in (
                "license_url",
                "attribution",
                "valid_until",
                "evidence_sha256",
                "evidence_url",
            )
        }
        if ORDINANCE_CHANNEL.match(channel):
            # L'host qualificato viaggia nel manifest firmato: il portale lo riverifica.
            permissions[channel]["host"] = value["host"]
    data["publication_approved"] = True
    dataset = encode(PublishedContext.model_validate(data).model_dump(mode="json"))
    authorization = dict(
        gateway_version=1,
        dataset_kind="context",
        approved=True,
        dataset_sha256=sha256(dataset),
        approved_by=AUTOMATIC_ACTOR if automatic else review.actor,
        approved_at=(now if automatic else review.reviewed_at).isoformat(),
        channels=permissions,
        backup_id=backup_id,
        candidate_sha256=sha256(candidate),
        registry_sha256=sha256(encode(registry)),
        privacy_reviewed=not automatic,
        facts_reviewed=not automatic,
        review_mode="automatic" if automatic else "human",
    )
    if automatic:
        authorization["automatic_checks"] = AUTOMATIC_CHECKS
    authorization["signature"] = sign_manifest(authorization, key)
    return dataset, encode(authorization)


def verify_context_release(dataset: bytes, authorization: bytes, key: bytes, *, now=None):
    """Firma, hash, scadenze e contratto: stessa verifica in staging, fetch e deploy."""
    manifest = json.loads(authorization)
    signature = manifest.pop("signature")
    if not hmac.compare_digest(signature, sign_manifest(manifest, key)):
        raise ValueError("Firma del gateway non verificata")
    if manifest.get("dataset_kind") != "context":
        raise ValueError("Manifest non relativo al dataset di contesto")
    if manifest["dataset_sha256"] != sha256(dataset):
        raise ValueError("Hash dataset non verificato")
    now = now or datetime.now(UTC)
    if datetime.fromisoformat(manifest["approved_at"]) > now:
        raise ValueError("Approvazione futura")
    for value in manifest["channels"].values():
        if date.fromisoformat(value["valid_until"]) < now.date():
            raise PermissionError("Autorizzazione scaduta")
    raw = json.loads(dataset)
    if raw.get("publication_approved") is not True:
        raise ValueError("Dataset non approvato")
    raw["publication_approved"] = False
    registry = {
        channel: {"host": value["host"]}
        for channel, value in manifest["channels"].items()
        if "host" in value
    }
    automatic = manifest.get("review_mode") == "automatic"
    if automatic == (manifest["privacy_reviewed"] and manifest["facts_reviewed"]):
        raise ValueError("Modalità di revisione incoerente nel manifest")
    if automatic and manifest["approved_by"] != AUTOMATIC_ACTOR:
        raise ValueError("Pubblicazione automatica con autore non previsto")
    _, channels = validate_context_candidate(raw, registry, now=now, allow_partial=automatic)
    if channels - set(manifest["channels"]):
        raise PermissionError("Canale del dataset senza permesso nel manifest")
    return manifest
