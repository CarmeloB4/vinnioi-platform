"""Contratti Phase 6: risorse, clima, investimenti e ordinanze come contesto dichiarato.

Nessuno di questi record descrive lo stato del servizio idrico: un invaso pieno non
prova l'erogazione, un progetto finanziato non prova un lavoro eseguito, un'ordinanza
è un atto del Comune e non un giudizio sanitario di Vinnioi.
"""

from datetime import date as CalendarDate
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, model_validator

from vinnioi.interventions import ValidationStatus

Origin = Literal["real", "synthetic"]
ISTAT = r"^084\d{3}$"
SHA = r"^[a-f0-9]{64}$"
KEY = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"


class ContextRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_url: HttpUrl
    document_hash: str = Field(pattern=SHA)
    acquired_at: AwareDatetime
    validation_status: ValidationStatus = ValidationStatus.REVIEW
    issues: list[str] = Field(default_factory=list)
    data_origin: Origin = "real"
    parser_version: str = "0.4.0"


class ReservoirReading(ContextRecord):
    reading_id: str
    source_id: Literal["regione_adb"] = "regione_adb"
    reservoir_key: str = Field(pattern=KEY)
    label_original: str  # Diga e corso d'acqua come scritti nel prospetto.
    reference_date: CalendarDate
    capacity_mcm: float | None = Field(default=None, ge=0)
    volume_mcm: float = Field(ge=0)
    previous_month_volume_mcm: float | None = Field(default=None, ge=0)
    previous_year_volume_mcm: float | None = Field(default=None, ge=0)
    usage_original: str | None = None
    # Il prospetto dichiara volumi al lordo di interrimenti e quote non disponibili.
    volume_basis: Literal["gross_declared"] = "gross_declared"
    has_footnote: bool = False


class ReservoirTable(BaseModel):
    rows: list[ReservoirReading] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    complete: bool = False
    reference_date: CalendarDate | None = None
    declared_total_mcm: float | None = None
    layout: str = "adb_prospetto_v1"
    document_hash: str = Field(pattern=SHA)
    source_url: HttpUrl
    acquired_at: AwareDatetime


class ClimateObservation(ContextRecord):
    observation_id: str
    source_id: Literal["sias"] = "sias"
    station: str = Field(min_length=2, max_length=80)
    station_key: str = Field(pattern=KEY)
    municipality_istat_code: str | None = Field(default=None, pattern=ISTAT)
    period: str = Field(pattern=r"^\d{4}-(?:0[1-9]|1[0-2])$")
    precipitation_mm: float | None = Field(default=None, ge=0, le=2000)
    mean_temperature_c: float | None = Field(default=None, ge=-30, le=55)
    # Valore stimato dalla fonte (es. metodi geostatistici), non misurato dalla stazione.
    estimated_by_source: bool = False

    @model_validator(mode="after")
    def _has_measure(self):
        if self.precipitation_mm is None and self.mean_temperature_c is None:
            raise ValueError("Osservazione climatica senza misure")
        return self


class InvestmentProject(ContextRecord):
    project_id: str
    source_id: Literal["opencoesione"] = "opencoesione"
    source_project_id: str = Field(min_length=1, max_length=120)
    cup: str | None = Field(default=None, pattern=r"^[A-Z0-9]{15}$")
    title: str = Field(min_length=1, max_length=400)
    theme_original: str | None = None
    programming_cycle: str | None = None
    municipality_istat_codes: list[str] = Field(min_length=1)
    declared_status: str | None = None  # Dicitura della fonte, non avanzamento accertato.
    public_cost_eur: float | None = Field(default=None, ge=0)
    payments_eur: float | None = Field(default=None, ge=0)
    start_date: CalendarDate | None = None
    planned_end_date: CalendarDate | None = None
    actual_end_date: CalendarDate | None = None
    data_reference_date: CalendarDate | None = None
    project_url: HttpUrl | None = None


class MunicipalOrdinance(ContextRecord):
    ordinance_id: str
    source_id: Literal["comune"] = "comune"
    municipality_istat_code: str = Field(pattern=ISTAT)
    act_number: str = Field(min_length=1, max_length=40)
    issued_on: CalendarDate
    kind: Literal["divieto_uso_potabile", "limitazione_uso", "revoca", "altro"]
    title: str = Field(min_length=5, max_length=200)
    scope_note: str | None = Field(default=None, max_length=200)
    revokes_ordinance_id: str | None = None
    reliability: Literal["human_curated"] = "human_curated"
    curated_by: str = Field(min_length=3)
    # Vinnioi riporta l'atto: non valuta la potabilità né la durata effettiva del divieto.
    health_judgement: Literal[False] = False

    @model_validator(mode="after")
    def _revocation(self):
        if (self.kind == "revoca") != (self.revokes_ordinance_id is not None):
            raise ValueError("Solo una revoca indica l'ordinanza revocata, e deve indicarla")
        return self


class ContextReviewDecision(BaseModel):
    """Decisione umana su un record di contesto, legata all'esatta versione del contenuto."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal[
        "reservoir_reading", "climate_observation", "investment_project", "municipal_ordinance"
    ]
    record_id: str = Field(pattern=SHA)
    content_sha256: str = Field(pattern=SHA)
    decision: Literal["approve", "reject"]
    actor: str = Field(min_length=3)
    reason: str = Field(min_length=10)
    decided_at: AwareDatetime


class Population(BaseModel):
    model_config = ConfigDict(extra="forbid")
    municipality_istat_code: str = Field(pattern=ISTAT)
    residents: int = Field(gt=0)
    reference_date: CalendarDate
    source_url: HttpUrl
    document_hash: str = Field(pattern=SHA)
    data_origin: Origin = "real"
