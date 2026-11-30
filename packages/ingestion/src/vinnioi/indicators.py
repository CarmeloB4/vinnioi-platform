"""Indicatori descrittivi dello storico: contano ciò che le fonti pubblicano.

Nessun indicatore misura la salute della rete o la qualità del servizio. I valori
dipendono da copertura e continuità delle fonti; ogni valore porta con sé la sua base.
Gli indirizzi restano privati: delle località ricorrenti si pubblica soltanto il numero.
"""

import json
from statistics import median

from vinnioi.context_store import context_rows, initialize_context

CAVEATS = [
    "Il numero di interventi pubblicati non misura lo stato della rete.",
    "L'assenza di osservazioni non indica l'assenza di disservizi.",
    "I tempi di ripristino esistono solo dove la fonte dichiara entrambe le date.",
    "Un progetto finanziato non equivale a un lavoro eseguito.",
    "Le ordinanze senza revoca nota non sono necessariamente ancora in vigore.",
]


def compute_indicators(store) -> dict:
    connection = store.connection
    initialize_context(connection)
    population = dict(
        connection.execute("SELECT municipality_istat_code, residents FROM population").fetchall()
    )
    reference = connection.execute("SELECT min(reference_date) FROM population").fetchone()[0]
    municipal = {
        code: dict(
            municipality_istat_code=code,
            municipality=name,
            technical_interventions=0,
            interventions_per_1000_residents=None,
            recurring_locations=0,
            events=0,
            events_by_category={},
            confirmed_restorations=0,
            turnation_changes=0,
            documented_restoration_times=0,
            median_days_to_restoration=None,
            investment_projects=0,
            investment_public_cost_eur=0.0,
            investment_payments_eur=0.0,
            ordinances=0,
            ordinances_without_known_revocation=0,
        )
        for code, name in connection.execute("""SELECT municipality_istat_code, municipality
            FROM municipalities ORDER BY municipality_istat_code""").fetchall()
    }
    for code, count in connection.execute("""SELECT municipality_istat_code, count(*)
        FROM interventions WHERE validation_status='validated'
        AND municipality_istat_code IS NOT NULL GROUP BY 1""").fetchall():
        row = municipal[code]
        row["technical_interventions"] = count
        if population.get(code):
            row["interventions_per_1000_residents"] = round(count * 1000 / population[code], 2)
    # Località ricorrenti: stesso indirizzo normalizzato con più codici intervento distinti.
    for code, count in connection.execute("""SELECT municipality_istat_code, count(*) FROM (
        SELECT municipality_istat_code, lower(trim(address)) AS place
        FROM interventions WHERE validation_status='validated' AND address IS NOT NULL
        AND address_quality IN ('as_reported', 'human_reviewed')
        AND municipality_istat_code IS NOT NULL
        GROUP BY 1, 2 HAVING count(DISTINCT intervention_id) > 1) GROUP BY 1""").fetchall():
        municipal[code]["recurring_locations"] = count
    durations: dict[str, list[float]] = {}
    for code, days in connection.execute("""SELECT municipality_istat_code,
        date_diff('second', published_at, resolved_at) / 86400.0 FROM interventions
        WHERE validation_status='validated' AND restoration_confirmed
        AND published_at IS NOT NULL AND resolved_at IS NOT NULL
        AND resolved_at >= published_at AND municipality_istat_code IS NOT NULL""").fetchall():
        durations.setdefault(code, []).append(days)
    for code, values in durations.items():
        municipal[code]["documented_restoration_times"] = len(values)
        municipal[code]["median_days_to_restoration"] = round(median(values), 1)
    monthly: dict[str, dict] = {}

    def month(key):
        return monthly.setdefault(
            key, dict(month=key, events=0, confirmed_restorations=0, interventions_first_seen=0)
        )

    for (raw,) in connection.execute(
        "SELECT payload FROM water_events WHERE validation_status='validated'"
    ).fetchall():
        event = json.loads(raw)
        if event["published_on"]:
            entry = month(event["published_on"][:7])
            entry["events"] += 1
            entry["confirmed_restorations"] += event["restoration_confirmed"]
        for mention in event["municipalities"]:
            if mention["relationship"] != "explicit_service_area":
                continue
            row = municipal[mention["istat_code"]]
            row["events"] += 1
            row["confirmed_restorations"] += event["restoration_confirmed"]
            for category in event["categories"]:
                row["events_by_category"][category] = row["events_by_category"].get(category, 0) + 1
    for key, count in connection.execute("""SELECT strftime(first_seen_at, '%Y-%m'), count(*)
        FROM interventions WHERE validation_status='validated' GROUP BY 1""").fetchall():
        month(key)["interventions_first_seen"] = count
    for code, count in connection.execute("""SELECT w.municipality_istat_code, count(*)
        FROM turnation_observations o JOIN water_turnations w USING(turnation_id)
        WHERE o.change_type='changed' AND w.municipality_istat_code IS NOT NULL
        GROUP BY 1""").fetchall():
        municipal[code]["turnation_changes"] = count
    for project in context_rows(connection, "investment_project"):
        # Costo e pagamenti sono attribuiti per intero a ogni comune citato: non sommarli.
        for code in project["municipality_istat_codes"]:
            row = municipal[code]
            row["investment_projects"] += 1
            row["investment_public_cost_eur"] += project["public_cost_eur"] or 0
            row["investment_payments_eur"] += project["payments_eur"] or 0
    ordinances = context_rows(connection, "municipal_ordinance")
    revoked = {o["revokes_ordinance_id"] for o in ordinances if o["revokes_ordinance_id"]}
    for ordinance in ordinances:
        row = municipal[ordinance["municipality_istat_code"]]
        row["ordinances"] += 1
        if ordinance["kind"] != "revoca" and ordinance["ordinance_id"] not in revoked:
            row["ordinances_without_known_revocation"] += 1
    for row in municipal.values():
        for field in ("investment_public_cost_eur", "investment_payments_eur"):
            row[field] = round(row[field], 2)
    statuses = dict(
        connection.execute("""SELECT coalesce(reported_status, 'NON DICHIARATO'), count(*)
            FROM interventions WHERE validation_status='validated' GROUP BY 1""").fetchall()
    )
    readings = context_rows(connection, "reservoir_reading")
    series: dict[str, dict] = {}
    for reading in readings:
        entry = series.setdefault(
            reading["reference_date"],
            dict(
                reference_date=reading["reference_date"],
                reservoirs=0,
                volume_mcm=0.0,
                capacity_mcm=0.0,
                previous_year_volume_mcm=0.0,
            ),
        )
        entry["reservoirs"] += 1
        entry["volume_mcm"] += reading["volume_mcm"]
        entry["capacity_mcm"] += reading["capacity_mcm"] or 0
        entry["previous_year_volume_mcm"] += reading["previous_year_volume_mcm"] or 0
    reservoir_series = []
    for entry in sorted(series.values(), key=lambda value: value["reference_date"]):
        entry = {k: round(v, 2) if isinstance(v, float) else v for k, v in entry.items()}
        entry["fill_ratio"] = (
            round(entry["volume_mcm"] / entry["capacity_mcm"], 3) if entry["capacity_mcm"] else None
        )
        reservoir_series.append(entry)
    return dict(
        municipal=list(municipal.values()),
        monthly=[monthly[key] for key in sorted(monthly)],
        interventions_by_declared_status=statuses,
        reservoir_series=reservoir_series,
        basis=dict(
            validated_interventions=sum(statuses.values()),
            validated_events=connection.execute(
                "SELECT count(*) FROM water_events WHERE validation_status='validated'"
            ).fetchone()[0],
            population_municipalities=len(population),
            population_reference_date=reference.isoformat() if reference else None,
            investment_projects=len(context_rows(connection, "investment_project")),
            ordinances=len(ordinances),
            reservoir_readings=len(readings),
        ),
        caveats=CAVEATS,
    )
