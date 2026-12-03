"""How a failed DepotDownloader run is classified.

The type decides what the panel does next: SteamAuthError clears the saved login
and opens the sign-in dialog, a RuntimeError shows the message, and no verdict
(None) retries. Messages below are the bundled DepotDownloader build's own text.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from aoe4replay import depot


def _run(monkeypatch, output: str) -> None:
    monkeypatch.setattr(depot.tools, "ensure_depotdownloader", lambda cfg: "depot.exe")
    monkeypatch.setattr(depot, "_login_state_dir", lambda cfg: Path(tempfile.mkdtemp()))
    monkeypatch.setattr(depot, "_run_capturing", lambda *a, **k: (1, output))
    depot._run_with_retry(object(), ["-app", "x"])


@pytest.mark.parametrize(
    "output",
    [
        "Access token was rejected (Expired).",
        "Unable to login to Steam3: InvalidPassword",
        "LogOn requires a username and password or access token to be set in 'details'.",
        "Logon requires a webauth token",
        "STEAM GUARD! Please enter your 2-factor auth code from your authenticator app: ",
    ],
)
def test_a_dead_login_still_asks_to_reconnect(monkeypatch, output) -> None:
    with pytest.raises(depot.SteamAuthError):
        _run(monkeypatch, output)


def test_missing_privileges_for_an_app_is_not_a_dead_login(monkeypatch) -> None:
    output = (
        "Insufficient privileges to get access token for app 1466860\n"
        "App 1466860 (Age of Empires IV) is not available from this account."
    )
    with pytest.raises(RuntimeError) as caught:
        _run(monkeypatch, output)
    assert not isinstance(caught.value, depot.SteamAuthError)
    assert "can't access the Age of Empires IV files" in str(caught.value)


def test_missing_privileges_line_alone_is_not_fatal() -> None:
    # Seen for an app id on its own, it decides nothing: a retry stays possible.
    line = "Insufficient privileges to get access token for app 228980"
    assert not depot._is_auth_failure(line)
    assert depot._fatal_download_error(line) is None


def test_rate_limit_keeps_the_saved_login(monkeypatch) -> None:
    output = "Unable to login to Steam3: RateLimitExceeded\nAccess token was rejected (Expired)."
    with pytest.raises(RuntimeError) as caught:
        _run(monkeypatch, output)
    assert not isinstance(caught.value, depot.SteamAuthError)
    assert "rate-limiting" in str(caught.value)


def test_rate_limit_alone_is_reported_as_such(monkeypatch) -> None:
    with pytest.raises(RuntimeError) as caught:
        _run(monkeypatch, "Unable to login to Steam3: RateLimitExceeded")
    assert not isinstance(caught.value, depot.SteamAuthError)
    assert "rate-limiting" in str(caught.value)
