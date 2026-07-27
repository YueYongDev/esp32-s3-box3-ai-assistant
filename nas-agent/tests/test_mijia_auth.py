from pathlib import Path

from app.mijia_auth import MijiaAuthManager


class FakeMijiaAPI:
    def __init__(self, auth_data_path: Path, refreshed: bool = False):
        self.auth_data_path = auth_data_path
        self.refreshed = refreshed
        self.completed = False

    def _get_qr_login_data(self):
        if self.refreshed:
            return {"refreshed": True}
        return {
            "loginUrl": "https://account.test/qr-token",
            "lp": "https://account.test/poll",
        }

    def _complete_qr_login(self, _login_data):
        self.completed = True


def test_mijia_login_generates_qr_and_completes(tmp_path: Path):
    api = FakeMijiaAPI(tmp_path / "auth.json")
    manager = MijiaAuthManager(
        tmp_path / "auth.json",
        api_factory=lambda **_kwargs: api,
        qr_renderer=lambda value: f"data:image/png;base64,{value}",
    )

    started = manager.start_login()
    assert started["status"] in {"pending", "authenticated"}
    assert started["qr_data_url"] in {
        None,
        "data:image/png;base64,https://account.test/qr-token",
    }

    manager._thread.join(timeout=1)
    status = manager.status()
    assert status["status"] == "authenticated"
    assert status["authenticated"] is True
    assert status["qr_data_url"] is None


def test_mijia_login_reuses_valid_credentials(tmp_path: Path):
    auth_path = tmp_path / "auth.json"
    auth_path.write_text("{}", encoding="utf-8")
    api = FakeMijiaAPI(auth_path, refreshed=True)
    manager = MijiaAuthManager(
        auth_path,
        api_factory=lambda **_kwargs: api,
    )

    status = manager.start_login()
    assert status["status"] == "authenticated"
    assert status["qr_data_url"] is None
