from __future__ import annotations

import base64
import io
import threading
import time
from pathlib import Path
from typing import Any, Callable

import qrcode
from mijiaAPI import mijiaAPI


def _render_qr_data_url(value: str) -> str:
    qr = qrcode.QRCode(box_size=8, border=2)
    qr.add_data(value)
    qr.make(fit=True)
    output = io.BytesIO()
    qr.make_image(fill_color="black", back_color="white").save(output, format="PNG")
    encoded = base64.b64encode(output.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


class MijiaAuthManager:
    """Own the stateful Mijia QR login flow used by the admin console."""

    def __init__(
        self,
        auth_path: Path,
        api_factory: Callable[..., Any] = mijiaAPI,
        qr_renderer: Callable[[str], str] = _render_qr_data_url,
    ):
        self.auth_path = auth_path
        self._api_factory = api_factory
        self._qr_renderer = qr_renderer
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._status = "authenticated" if auth_path.exists() else "not_authenticated"
        self._message = "米家账号已绑定" if auth_path.exists() else "尚未登录米家账号"
        self._qr_data_url: str | None = None
        self._expires_at: int | None = None

    def status(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot()

    def start_login(self) -> dict[str, Any]:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self._snapshot()

            try:
                api = self._api_factory(auth_data_path=self.auth_path)
                login_data = api._get_qr_login_data()
                if login_data.get("refreshed"):
                    self._status = "authenticated"
                    self._message = "米家登录仍然有效，已刷新凭证"
                    self._qr_data_url = None
                    self._expires_at = None
                    return self._snapshot()

                self._qr_data_url = self._qr_renderer(login_data["loginUrl"])
                self._status = "pending"
                self._message = "请在 2 分钟内使用米家 App 扫描二维码"
                self._expires_at = int(time.time()) + 120
                self._thread = threading.Thread(
                    target=self._complete_login,
                    args=(api, login_data),
                    daemon=True,
                    name="mijia-qr-login",
                )
                self._thread.start()
            except Exception as exc:
                self._status = "error"
                self._message = f"无法发起米家登录：{exc}"
                self._qr_data_url = None
                self._expires_at = None
            return self._snapshot()

    def _complete_login(self, api: Any, login_data: dict[str, Any]) -> None:
        try:
            api._complete_qr_login(login_data)
        except Exception as exc:
            with self._lock:
                self._status = "error"
                self._message = f"米家登录失败：{exc}"
                self._qr_data_url = None
                self._expires_at = None
            return

        with self._lock:
            self._status = "authenticated"
            self._message = "米家账号登录成功，可以开始控制设备"
            self._qr_data_url = None
            self._expires_at = None

    def _snapshot(self) -> dict[str, Any]:
        return {
            "status": self._status,
            "message": self._message,
            "authenticated": self._status == "authenticated",
            "qr_data_url": self._qr_data_url if self._status == "pending" else None,
            "expires_at": self._expires_at,
        }
