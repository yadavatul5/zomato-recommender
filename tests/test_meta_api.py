import pytest
from fastapi.testclient import TestClient

from app.catalog.store import CatalogMissingError
from app.config import Settings
from app.main import create_app
from tests.conftest import write_fixture_catalog


@pytest.fixture(autouse=True)
def no_llm_env(monkeypatch, tmp_path):
    for name in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # no stray .env


@pytest.fixture
def client(catalog_path):
    app = create_app(Settings(catalog_path=catalog_path))
    with TestClient(app) as c:
        yield c


def test_health(client):
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok", "catalog_loaded": True}


def test_meta_contract_without_llm_settings(client):
    res = client.get("/api/meta")
    assert res.status_code == 200
    body = res.json()
    assert set(body) == {
        "city",
        "locations",
        "cuisines",
        "budget_bands",
        "rating_min",
        "rating_max",
        "catalog_rows",
    }
    assert body["city"] == "Bengaluru"
    assert body["locations"] == [
        "Banashankari",
        "Indiranagar",
        "Koramangala 5th Block",
        "Whitefield",
    ]
    assert "Chinese" in body["cuisines"]
    assert body["rating_min"] == 0
    assert body["rating_max"] == 5
    assert body["catalog_rows"] == 5
    assert body["budget_bands"] == [
        {"id": "low", "label": "Under ₹500 for two"},
        {"id": "medium", "label": "₹500–₹1,499 for two"},
        {"id": "high", "label": "₹1,500 and above for two"},
    ]


def test_budget_labels_follow_config(catalog_path, tmp_path):
    path = tmp_path / "custom" / "catalog.parquet"
    write_fixture_catalog(path, low_max=299, medium_max=2499)
    app = create_app(Settings(catalog_path=path, budget_low_max=299, budget_medium_max=2499))
    with TestClient(app) as c:
        labels = [b["label"] for b in c.get("/api/meta").json()["budget_bands"]]
    assert labels == [
        "Under ₹300 for two",
        "₹300–₹2,499 for two",
        "₹2,500 and above for two",
    ]


def test_startup_fails_when_catalog_missing(tmp_path):
    app = create_app(Settings(catalog_path=tmp_path / "missing.parquet"))
    with pytest.raises(CatalogMissingError, match=r"python -m app\.catalog\.ingest"):
        with TestClient(app):
            pass


def test_startup_fails_on_threshold_mismatch(catalog_path):
    from app.catalog.store import CatalogError

    app = create_app(Settings(catalog_path=catalog_path, budget_low_max=100))
    with pytest.raises(CatalogError, match="budget thresholds"):
        with TestClient(app):
            pass


def test_static_mount_exists(client):
    assert client.get("/static/does-not-exist.css").status_code == 404
