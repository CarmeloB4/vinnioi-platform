"""Gateway fail-closed: contratto minimizzato, revisione legata ai byte e manifest HMAC."""

import hashlib
import hmac
import json
import re
from datetime import UTC, date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from vinnioi.archive import encode
from vinnioi.frontend_data import FrontendDataset
from vinnioi.municipalities import municipalities
from vinnioi.object_storage import sha256
from vinnioi.permissions import channel_for_url, require_permissions
from vinnioi.quality import KNOWN_STATUSES

CATEGORIES = {
    "guasto",
    "interruzione",
    "manutenzione_programmata",
    "riduzione_portata",
    "emergenza_idrica",
    "potabilita",
    "ripristino_confermato",
}
PII = re.compile(
    r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b[A-Z]{6}\d{2}[A-Z]\d{2}[A-Z]\d{3}[A-Z]\b|"
    r"\b(?:\+39\s*)?\d[\d .-]{7,}\d\b",
    re.I,
)


class PublicationReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidate_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    backup_id: str = Field(pattern=r"^[a-f0-9-]{36}$")
    registry_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    actor: str = Field(min_length=3)
    reviewed_at: AwareDatetime
    privacy_reviewed: Literal[True]
    facts_reviewed: Literal[True]
    approved: Literal[True]
    reason: str = Field(min_length=20)


class PublishedDataset(FrontendDataset):
    publication_approved: Literal[True] = True
    data_origin: Literal["real"] = "real"


class NothingToPublish(ValueError):
    """Nessun record pubblicabile: per un ciclo automatico è un esito, non un guasto."""


AUTOMATIC_ACTOR = "automatic-policy-v1"
# Controlli deterministici che sostituiscono la revisione umana nella modalità automatica.
AUTOMATIC_CHECKS = [
    "channel_permissions",
    "automatic_publication_opt_in",
    "validated_records_only",
    "provenance_allowlist",
    "personal_data_patterns",
    "snapshot_integrity",
]


def require_automatic(registry: dict, channel: str) -> None:
    """Interruttore per fonte, deciso dal titolare: senza, serve la revisione umana."""
    if registry.get(channel, {}).get("automatic_publication_approved") is not True:
        raise PermissionError("Pubblicazione automatica non approvata per il canale")


def validate_candidate(raw: dict, *, now=None, allow_partial: bool = False):
    """allow_partial: candidato che esclude i record in revisione e ne dichiara il numero."""
    now = now or datetime.now(UTC)
    data = FrontendDataset.model_validate(raw).model_dump(mode="json")
    if data["data_origin"] != "real" or data["publication_approved"]:
        raise ValueError("Occorre un candidato reale non ancora approvato")
    generated = datetime.fromisoformat(data["generated_at"].replace("Z", "+00:00"))
    if generated > now:
        raise ValueError("Generazione futura")
    update = data["last_update"]
    if allow_partial:
        if update["status"] not in {"completed", "partial"}:
            raise ValueError("Ultimo run non riuscito: candidato non approvabile")
    elif update["errors"] or update["review_records"] or update["status"] != "completed":
        raise ValueError("Qualità del candidato non approvabile")
    for field in ("last_attempt_at", "last_success_at", "last_source_observed_at"):
        if (
            update[field]
            and datetime.fromisoformat(update[field].replace("Z", "+00:00")) > generated
        ):
            raise ValueError("Aggiornamento successivo alla generazione")
    known = {m["municipality_istat_code"]: m["municipality"] for m in municipalities()}
    entities = set()
    urls = set()
    by_municipality = {}
    for collection, identifier in (
        ("recent_events", "event_id"),
        ("technical_interventions", "intervention_id"),
        ("turnations", "turnation_id"),
    ):
        ids = set()
        for row in data[collection]:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", row[identifier]):
                raise ValueError("Permalink non sicuro")
            if row[identifier] in ids:
                raise ValueError("Identificativo duplicato")
            ids.add(row[identifier])
            entity = {
                "recent_events": "water_event",
                "technical_interventions": "technical_intervention",
                "turnations": "turnation",
            }[collection]
            entities.add((entity, row[identifier]))
            url = row["source_url"]
            channel = channel_for_url(url)
            urls.add(url)
            codes = row.get("municipality_istat_codes", [row.get("municipality_istat_code")])
            if any(code not in known for code in codes):
                raise ValueError("Comune non qualificato")
            if "municipality" in row and row["municipality"] != known[codes[0]]:
                raise ValueError("Comune e codice non coerenti")
            if collection == "recent_events":
                expected_source = "siciliacque" if channel == "siciliacque_notices" else "aica"
                if row["source_id"] != expected_source or channel not in CHANNEL_EVENT:
                    raise ValueError("Fonte evento incoerente")
                if row["validation_status"] != "validated" or row["reliability"] == "needs_review":
                    raise ValueError("Evento da revisionare")
                if not row["categories"] or set(row["categories"]) - CATEGORIES:
                    raise ValueError("Categoria sconosciuta")
                if row["restoration_confirmed"] != ("ripristino_confermato" in row["categories"]):
                    raise ValueError("Conferma di ripristino incoerente")
                if row["network_level"] not in {"adduction", "local_distribution", "unspecified"}:
                    raise ValueError("Livello rete sconosciuto")
                acquired = datetime.fromisoformat(row["acquired_at"].replace("Z", "+00:00"))
                if acquired > generated or (
                    row["published_on"]
                    and date.fromisoformat(row["published_on"])
                    > acquired.astimezone(ZoneInfo("Europe/Rome")).date()
                ):
                    raise ValueError("Tempo evento incoerente")
                for code in codes:
                    by_municipality.setdefault(code, []).append(row[identifier])
            elif collection == "technical_interventions":
                if channel != "aica" or row["reported_status"] not in KNOWN_STATUSES:
                    raise ValueError("Stato o canale tecnico sconosciuto")
                if datetime.fromisoformat(row["last_seen_at"].replace("Z", "+00:00")) > generated:
                    raise ValueError("Osservazione tecnica futura")
            elif (
                channel != "aica_turnations"
                or row["validation_status"] != "validated"
                or not row["date"]
                or row["actual_delivery_confirmed"]
            ):
                raise ValueError("Turnazione non validata o priva di data")
            if collection == "turnations":
                if (
                    row["valid_from"]
                    and row["valid_until"]
                    and row["valid_from"] > row["valid_until"]
                ):
                    raise ValueError("Intervallo calendario incoerente")
                if (row["valid_from"] and row["date"] < row["valid_from"]) or (
                    row["valid_until"] and row["date"] > row["valid_until"]
                ):
                    raise ValueError("Turno fuori validità")
            # Campi liberi ammessi solo dopo revisione umana; blocco aggiuntivo conservativo.
            for key, value in row.items():
                if key not in {
                    identifier,
                    "source_url",
                    "calendar_version",
                    "acquired_at",
                    "last_seen_at",
                    "published_on",
                    "date",
                    "valid_from",
                    "valid_until",
                }:
                    if isinstance(value, str) and PII.search(value):
                        raise ValueError(
                            "Possibili dati personali: revisione/minimizzazione richiesta"
                        )
    if {k: sorted(v) for k, v in data["events_by_municipality"].items()} != {
        k: sorted(v) for k, v in by_municipality.items()
    }:
        raise ValueError("Indice eventi/comuni incoerente")
    for row in data["timeline"]:
        if (row["entity_type"], row["entity_id"]) not in entities:
            raise ValueError("Timeline senza entità pubblicabile")
        if datetime.fromisoformat(row["observed_at"].replace("Z", "+00:00")) > generated:
            raise ValueError("Timeline futura")
    for row in data["territorial_indicators"]:
        if (
            row["municipality_istat_code"] not in known
            or row["service_status"] != "unknown"
            or row["operator_coverage"] != "unknown"
        ):
            raise ValueError("Indicatore territoriale non qualificato")
    return data, urls


CHANNEL_EVENT = {"aica_communications", "siciliacque_notices"}


def sign_manifest(manifest, key):
    if len(key) < 32:
        raise ValueError("Chiave HMAC di almeno 32 byte obbligatoria")
    return hmac.new(key, encode(manifest), hashlib.sha256).hexdigest()


def publish_candidate(
    candidate: bytes,
    registry: dict,
    review: PublicationReview | None,
    *,
    key: bytes,
    backup_id: str,
    now=None,
):
    """review=None pubblica in modalità automatica: nessuna persona ha letto il candidato.

    Richiede l'interruttore automatico di ogni canale presente e accetta soltanto un
    candidato che contiene record validati. Il manifest lo dichiara in chiaro.
    """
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
    data, urls = validate_candidate(json.loads(candidate), now=now, allow_partial=automatic)
    generated = datetime.fromisoformat(data["generated_at"].replace("Z", "+00:00"))
    if not automatic and review.reviewed_at < generated:
        raise ValueError("Revisione precedente al candidato")
    if automatic and not urls:
        raise NothingToPublish("Candidato automatico senza record pubblicabili")
    permissions, channels = {}, {}
    for url in sorted(urls):
        channel = channel_for_url(url)
        value = require_permissions(
            registry, channel, ["acquisition", "retention", "processing", "redistribution"], now=now
        )
        if automatic:
            require_automatic(registry, channel)
        channels[channel] = {
            k: value[k]
            for k in (
                "license_url",
                "attribution",
                "valid_until",
                "evidence_sha256",
                "evidence_url",
            )
        }
        source = "siciliacque" if channel == "siciliacque_notices" else "aica"
        permissions[source] = {"redistribution_approved": True, "license_url": value["license_url"]}
    data["publication_approved"] = True
    dataset = encode(PublishedDataset.model_validate(data).model_dump(mode="json"))
    authorization = dict(
        gateway_version=1,
        approved=True,
        dataset_sha256=sha256(dataset),
        approved_by=AUTOMATIC_ACTOR if automatic else review.actor,
        approved_at=(now if automatic else review.reviewed_at).isoformat(),
        source_permissions=permissions,
        channels=channels,
        backup_id=backup_id,
        candidate_sha256=sha256(candidate),
        registry_sha256=sha256(encode(registry)),
        # Vero solo se una persona ha letto il candidato: mai in modalità automatica.
        privacy_reviewed=not automatic,
        facts_reviewed=not automatic,
        review_mode="automatic" if automatic else "human",
    )
    if automatic:
        authorization["automatic_checks"] = AUTOMATIC_CHECKS
    authorization["signature"] = sign_manifest(authorization, key)
    return dataset, encode(authorization)


def verify_release(dataset, authorization, key, *, now=None):
    manifest = json.loads(authorization)
    signature = manifest.pop("signature")
    if not hmac.compare_digest(signature, sign_manifest(manifest, key)):
        raise ValueError("Firma del gateway non verificata")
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
    automatic = manifest.get("review_mode") == "automatic"
    if automatic == (manifest["privacy_reviewed"] and manifest["facts_reviewed"]):
        raise ValueError("Modalità di revisione incoerente nel manifest")
    if automatic and manifest["approved_by"] != AUTOMATIC_ACTOR:
        raise ValueError("Pubblicazione automatica con autore non previsto")
    validate_candidate(raw, now=now, allow_partial=automatic)
    return manifest
