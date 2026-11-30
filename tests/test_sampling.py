"""Campionamento di verifica: rete simulata, contenuti sintetici, nessuna fonte reale."""

import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from vinnioi.permissions import require_permissions
from vinnioi.sampling import collect, report, require_sampling
from vinnioi.synthetic import synthetic_pdf, synthetic_row
from vinnioi.synthetic_context import synthetic_reservoir_pdf
from vinnioi.synthetic_water import article

NOW = datetime(2026, 11, 30, 12, tzinfo=UTC)
INDEX = "https://www.aicaonline.it/interventi-programmati/"
PDFS = {
    "licata": "https://www.aicaonline.it/interventi_programmati/interventi_licata.pdf",
    "agrigento": "https://www.aicaonline.it/interventi_programmati/interventi_agrigento.pdf",
}
PAGE = "https://www.regione.sicilia.it/la-regione-informa/pubblicati-dati-invasi-mese-novembre-2026"
TABLE = (
    "https://www.regione.sicilia.it/system/files/2026-11/0__2026.11.01_A_Tabella_volumi_invasi.pdf"
)
ARTICLE = "https://www.aicaonline.it/comunicazioni/fixture-sintetica/"
SECRET = "VIA SEGRETA SINTETICA 99"


def approved(**overrides):
    return (
        dict(
            sampling_approved=True,
            sampling_approved_by="titolare-sintetico",
            sampling_approved_on="2026-11-30",
        )
        | overrides
    )


def site(seen=None, *, robots="User-agent: *\nDisallow: /wp-admin/\n", fail=None):
    def handler(request):
        url = str(request.url)
        if seen is not None:
            seen.append(url)
        if fail and fail in url:
            return httpx.Response(503)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=robots)
        if url == INDEX:
            links = "".join(f'<a href="{u}">{name.title()} PDF</a>' for name, u in PDFS.items())
            return httpx.Response(200, text=links)
        for name, pdf in PDFS.items():
            if url == pdf:
                body = synthetic_pdf([[synthetic_row(address=SECRET)]], municipality=name.title())
                return httpx.Response(200, content=body)
        if url == "https://www.aicaonline.it/comunicazioni/":
            return httpx.Response(200, text=f'<a href="{ARTICLE}">Avviso</a>')
        if url == ARTICLE:
            body = article("Titolo riservato sintetico", ["Un guasto interessa Licata."])
            return httpx.Response(200, content=body)
        if url == "https://www.aicaonline.it/turni-idrici-2/":
            return httpx.Response(200, text="<main><p class='vuoto'>layout nuovo</p></main>")
        if url == PAGE:
            return httpx.Response(200, text=f'<a href="{TABLE}">Prospetto</a>')
        if url == TABLE:
            return httpx.Response(200, content=synthetic_reservoir_pdf())
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture(autouse=True)
def no_delay(monkeypatch):
    monkeypatch.setattr("vinnioi.transport.time.sleep", lambda _: None)


@pytest.fixture
def outside(tmp_path_factory):
    # Fuori da ogni repository: tmp di pytest non ha antenati con .git.
    return tmp_path_factory.mktemp("campioni") / "nuovi"


def test_sampling_permission_is_separate_expiring_and_checked_before_network(outside):
    def refuse(request):
        raise AssertionError("Nessuna richiesta senza permesso di campionamento")

    client = httpx.Client(transport=httpx.MockTransport(refuse))
    full_acquisition = dict(
        acquisition_approved=True, retention_approved=True, processing_approved=True
    )
    for registry in (
        {},
        {"aica": full_acquisition},
        {"aica": approved(sampling_approved_by="")},
        {"aica": approved(sampling_approved_on="")},
        {"aica": approved(sampling_approved_on="2026-10-01")},
        {"aica": approved(sampling_approved_on="2026-12-15")},
        {"aica": approved(), "aica_communications": {}},
    ):
        with pytest.raises(PermissionError):
            collect(registry, ["aica", "aica_communications"], outside, client=client, now=NOW)
    assert not outside.exists()
    # Il campionamento non abilita alcun uso della pipeline.
    with pytest.raises(PermissionError):
        require_permissions({"aica": approved()}, "aica", ["acquisition"], now=NOW)
    require_sampling({"aica": approved()}, "aica", now=NOW)


def test_collect_is_bounded_respects_robots_and_writes_a_private_folder(outside):
    seen = []
    registry = {name: approved() for name in ("aica", "aica_communications", "regione_invasi")}
    manifest = collect(
        registry,
        ["aica", "aica_communications", "regione_invasi"],
        outside,
        limit=1,
        reservoir_page=PAGE,
        client=site(seen),
        now=NOW,
    )
    assert manifest["errors"] == {} and manifest["purpose"] == "verification_sampling"
    by_channel = {s["channel"]: s for s in manifest["samples"]}
    # Con limite 1 si prende il capoluogo, non il primo link dell'indice.
    assert by_channel["aica"]["url"] == PDFS["agrigento"]
    assert by_channel["regione_invasi"]["url"] == TABLE
    assert len(manifest["samples"]) == 3
    assert seen.count("https://www.aicaonline.it/robots.txt") == 2  # Uno per connettore.
    assert PDFS["licata"] not in seen
    assert outside.stat().st_mode & 0o777 == 0o700
    for sample in manifest["samples"]:
        assert (outside / sample["file"]).is_file()
    with pytest.raises(ValueError, match="nuova"):
        collect(registry, ["aica"], outside, client=site(), now=NOW)


def test_collect_refuses_repositories_bad_limits_and_unknown_channels(tmp_path, outside):
    registry = {"aica": approved(), "regione_invasi": approved()}
    repository = tmp_path / "repo"
    (repository / ".git").mkdir(parents=True)
    with pytest.raises(ValueError, match="repository"):
        collect(registry, ["aica"], repository / "data" / "campioni", client=site(), now=NOW)
    for kwargs in (dict(limit=0), dict(limit=6)):
        with pytest.raises(ValueError, match="limitato"):
            collect(registry, ["aica"], outside, client=site(), now=NOW, **kwargs)
    with pytest.raises(ValueError, match="non previsto"):
        collect(registry, ["sias_climate"], outside, client=site(), now=NOW)
    with pytest.raises(ValueError, match="comunicato"):
        collect(registry, ["regione_invasi"], outside, client=site(), now=NOW)
    with pytest.raises(ValueError, match="comunicato"):
        collect(registry, ["aica"], outside, reservoir_page=PAGE, client=site(), now=NOW)
    assert not outside.exists()


def test_blocked_or_unreachable_channel_is_recorded_without_stopping_the_others(outside):
    registry = {"aica": approved(), "aica_communications": approved()}
    manifest = collect(
        registry,
        ["aica", "aica_communications"],
        outside,
        client=site(fail="interventi-programmati"),
        now=NOW,
    )
    assert manifest["errors"] == {"aica": "HTTPStatusError"}
    assert [s["channel"] for s in manifest["samples"]] == ["aica_communications"]
    blocked = collect(
        {"aica": approved()},
        ["aica"],
        outside.with_name("robots"),
        client=site(robots="User-agent: *\nDisallow: /\n"),
        now=NOW,
    )
    assert blocked["errors"] == {"aica": "PermissionError"} and not blocked["samples"]


def test_report_describes_structure_without_leaking_content(outside):
    channels = ["aica", "aica_communications", "aica_turnations", "regione_invasi"]
    registry = {name: approved() for name in channels}
    collect(registry, channels, outside, limit=2, reservoir_page=PAGE, client=site(), now=NOW)
    value = report(outside)
    by_channel = {}
    for entry in value["results"]:
        by_channel.setdefault(entry["channel"], []).append(entry)
    intervention = by_channel["aica"][0]
    assert intervention["complete"] and intervention["rows"] == intervention["expected_rows"] == 1
    assert intervention["statuses"] == {"PIANIFICATO": 1}
    assert intervention["structure"][0]["tables"] == 1
    assert intervention["structure"][0]["table_rows"] == [2]
    reservoir = by_channel["regione_invasi"][0]
    assert reservoir["complete"] and reservoir["rows"] == 3
    assert reservoir["reference_date"] == "2026-11-01"
    calendar = by_channel["aica_turnations"][0]
    assert calendar["errors"] == {"calendar_layout_not_recognized": 1}
    assert calendar["structure"]["frequent_classes"] == {"vuoto": 1}
    assert by_channel["aica_communications"][0]["parsed"] is True
    text = json.dumps(value) + (outside / "report.json").read_text()
    for private in (SECRET, "Titolo riservato", "guasto interessa", "INVASO SINTETICO"):
        assert private not in text
    # Un campione alterato dopo la raccolta invalida il rapporto.
    sample = json.loads((outside / "samples.json").read_text())["samples"][0]
    (outside / sample["file"]).write_bytes(b"%PDF-alterato")
    with pytest.raises(ValueError, match="modificato"):
        report(outside)


def test_engine_comparison_script_reports_only_counts_and_field_names(outside):
    pytest.importorskip("pymupdf")
    collect({"aica": approved()}, ["aica"], outside, limit=2, client=site(), now=NOW)
    root = Path(__file__).resolve().parents[1]
    output = subprocess.run(
        [sys.executable, str(root / "scripts/compare_pdf_engines.py"), "--input", str(outside)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    results = json.loads(output)
    assert len(results) == 2 and all(r["identical"] for r in results)
    assert SECRET not in output
