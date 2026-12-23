from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = (ROOT / "frontend" / "src" / "components" / "BootstrapGate.tsx").read_text(encoding="utf-8")
ROUTER = (ROOT / "frontend" / "src" / "AppRouter.tsx").read_text(encoding="utf-8")


def test_daily_refresh_runs_automatically_without_blocking_authenticated_pages():
    assert "/account/daily-refresh" in BOOTSTRAP
    assert "if (!response.ok) throw new Error" in BOOTSTRAP
    assert "refreshInBackground()" in BOOTSTRAP
    assert "wealthos-data-refreshed" in BOOTSTRAP
    assert "}, 500)" in BOOTSTRAP
    assert "wealthos-daily-refresh-date" not in BOOTSTRAP
    assert "localStorage.getItem" not in BOOTSTRAP


def test_obsolete_delayed_browser_sync_is_removed():
    assert "distribution-sync-next-at" not in ROUTER
    assert "syncDistributionAnnouncements" not in ROUTER
