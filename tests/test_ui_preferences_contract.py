from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ACCOUNT_API = (ROOT / "app/api/v1/account.py").read_text(encoding="utf-8")
USER_MODEL = (ROOT / "app/core/models/user.py").read_text(encoding="utf-8")
THEME_CONTEXT = (ROOT / "frontend/src/context/ThemeContext.tsx").read_text(encoding="utf-8")
POSITIONS_TABLE = (ROOT / "frontend/src/components/portfolio/PositionsTable.tsx").read_text(encoding="utf-8")
HYDRATOR = (ROOT / "frontend/src/components/BetaProfileInitializer.tsx").read_text(encoding="utf-8")


def test_ui_preferences_are_owned_by_the_authenticated_account():
    assert "theme: Mapped[str | None]" in USER_MODEL
    assert "positions_table_columns: Mapped[list[str] | None]" in USER_MODEL
    assert '@router.get("/preferences/ui")' in ACCOUNT_API
    assert '@router.patch("/preferences/ui")' in ACCOUNT_API
    assert "user.theme = request.theme" in ACCOUNT_API
    assert "user.positions_table_columns = request.positions_table_columns" in ACCOUNT_API


def test_theme_and_position_columns_use_the_server_as_source_of_truth():
    assert "updateUiPreferences({ theme: next })" in THEME_CONTEXT
    assert "getUiPreferences()" in HYDRATOR
    assert "setTheme(theme)" in HYDRATOR
    assert "getUiPreferences()" in POSITIONS_TABLE
    assert "updateUiPreferences({positions_table_columns:next})" in POSITIONS_TABLE
    assert "localStorage.setItem('wealthos.positions.columns.v5'" not in POSITIONS_TABLE
