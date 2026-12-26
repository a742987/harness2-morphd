import re
from unittest.mock import Mock

from morphd.consumer import api


def test_dashboard_and_tab_share_versioned_icon():
    root = api._ui_root()
    html = (root / "index.html").read_text(encoding="utf-8")
    match = re.search(r'href="(/assets/favicon-[\w-]+\.svg)"', html)
    assert match
    icon = match[1]
    assert (root / icon.lstrip("/")).is_file()
    scripts = re.findall(r'src="/(assets/[^"]+\.js)"', html)
    assert any(icon in (root / script).read_text(encoding="utf-8") for script in scripts)


def test_only_build_assets_are_immutable(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "_ui_root", lambda: tmp_path)
    monkeypatch.setattr(api.mimetypes, "guess_type", lambda _: ("image/svg+xml", None))
    (tmp_path / "assets").mkdir()
    for name in ("index.html", "favicon.svg", "assets/favicon-abc123.svg"):
        (tmp_path / name).write_bytes(b"test")
    for url in ("/", "/favicon.svg", "/assets/favicon-abc123.svg"):
        handler = Mock()
        api.ApiHandler._static(handler, url)
        cache = handler._send.call_args.kwargs["headers"]["Cache-Control"]
        if url.startswith("/assets/"):
            assert "immutable" in cache
        else:
            assert cache == "no-store"
