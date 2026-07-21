"""The global 500 handler must attach CORS headers, because Starlette's
ServerErrorMiddleware sits outside CORSMiddleware — otherwise a real server
error reaches the browser as a misleading 'CORS policy' block."""
from app.main import _cors_headers_for
from app.config import settings


class _Req:
    def __init__(self, origin):
        self.headers = {"origin": origin} if origin else {}


def test_allowed_origin_is_reflected(monkeypatch):
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["https://front.example.com"])
    h = _cors_headers_for(_Req("https://front.example.com"))
    assert h["Access-Control-Allow-Origin"] == "https://front.example.com"
    assert h.get("Vary") == "Origin"


def test_disallowed_origin_gets_no_header(monkeypatch):
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["https://front.example.com"])
    assert _cors_headers_for(_Req("https://evil.example.com")) == {}


def test_wildcard_allows_any(monkeypatch):
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["*"])
    assert _cors_headers_for(_Req("https://anything.example.com")) == {"Access-Control-Allow-Origin": "*"}


def test_no_origin_header_no_cors(monkeypatch):
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["https://front.example.com"])
    assert _cors_headers_for(_Req(None)) == {}
