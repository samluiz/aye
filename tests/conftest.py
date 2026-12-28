"""Keep the tests away from the real user's files, session bus and running apps."""

import pytest


@pytest.fixture(autouse=True)
def isolated_user(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    for variable in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DOWNLOAD_DIR"):
        monkeypatch.setenv(variable, str(home / variable))
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={home}/no-bus")
    monkeypatch.setenv("AT_SPI_BUS_ADDRESS", f"unix:path={home}/no-bus")
