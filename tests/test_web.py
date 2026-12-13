from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture(autouse=True)
def no_llm_env(monkeypatch, tmp_path):
    for name in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def client(catalog_path):
    with TestClient(create_app(Settings(catalog_path=catalog_path))) as c:
        yield c


def test_index_renders_form_and_assets(client):
    res = client.get("/")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/html")
    html = res.text
    for control in (
        'id="location"',
        'id="max_cost"',
        'Budget <span class="label-note">(for two)</span>',
        'id="cuisine"',
        'list="cuisine-options"',
        'id="min_rating"',
        'id="additional_preferences"',
        'maxlength="500"',
        "Any locality",
        "Recommend",
        "Aurelia",
        "Finding your table",
        "Bengaluru",
        "<title>Aurelia · Bengaluru</title>",
    ):
        assert control in html
    assert "{{" not in html
    template = Path(__file__).resolve().parents[1] / "app" / "web" / "templates" / "index.html"
    assert "{{ city }}" not in template.read_text(encoding="utf-8")
    assert "Bengaluru" in template.read_text(encoding="utf-8")
    assert 'href="/static/styles.css"' in html
    assert 'src="/static/config.js"' in html
    assert 'src="/static/app.js"' in html
    assert 'href="/static/favicon.svg"' in html
    assert 'href="/static/favicon-32.png"' in html
    assert 'href="/favicon.ico"' in html


def test_favicon_is_served(client):
    svg = client.get("/static/favicon.svg")
    png = client.get("/static/favicon-32.png")
    ico = client.get("/favicon.ico")
    apple = client.get("/static/apple-touch-icon.png")
    assert svg.status_code == 200
    assert png.status_code == 200
    assert ico.status_code == 200
    assert apple.status_code == 200
    assert svg.headers["content-type"].startswith("image/svg+xml")
    assert png.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert ico.content[:4] == b"\x00\x00\x01\x00"
    assert apple.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_static_assets_served(client):
    js = client.get("/static/app.js")
    css = client.get("/static/styles.css")
    config = client.get("/static/config.js")
    assert js.status_code == 200
    assert css.status_code == 200
    assert config.status_code == 200
    assert "/api/recommendations" in js.text
    assert "AURELIA_API_BASE" in js.text
    assert "AURELIA_API_BASE" in config.text


def test_js_never_uses_inner_html(client):
    assert "innerHTML" not in client.get("/static/app.js").text


def test_index_works_without_llm_settings(client):
    assert client.get("/").status_code == 200
    assert client.get("/api/meta").status_code == 200


def test_api_allows_cross_origin_frontend(client):
    res = client.get("/api/meta", headers={"Origin": "https://aurelia.example.onrender.com"})
    assert res.status_code == 200
    assert res.headers["access-control-allow-origin"] == "*"
