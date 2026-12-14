from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = (ROOT / "frontend" / "src" / "components" / "BootstrapGate.tsx").read_text(encoding="utf-8")
ROUTER = (ROOT / "frontend" / "src" / "AppRouter.tsx").read_text(encoding="utf-8")


def test_daily_refresh_finishes_before_authenticated_pages_mount():
    assert "/account/daily-refresh" in BOOTSTRAP
    authenticated_branch = BOOTSTRAP.split("if (response.ok)", 1)[1].split("else if", 1)[0]
    assert authenticated_branch.index("await refreshForToday()") < authenticated_branch.index("setMode('ready')")


def test_obsolete_delayed_browser_sync_is_removed():
    assert "distribution-sync-next-at" not in ROUTER
    assert "syncDistributionAnnouncements" not in ROUTER
