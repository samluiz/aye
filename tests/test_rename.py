"""Moving an installation from the old name, vox2ai, to Aye."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from aye.secrets import KeyringStore

SCRIPTS = Path(__file__).parent.parent / "scripts"


def run_script(name, home, **commands):
    """Run a script with fake desktop commands, so the real session is never touched."""
    fakes = home / "fakes"
    fakes.mkdir(exist_ok=True)
    defaults = dict.fromkeys(("systemctl", "dconf", "gsettings", "gnome-extensions"), "")
    for command, body in (defaults | {"glib-compile-schemas": ""} | commands).items():
        fake = fakes / command
        fake.write_text(f'#!/bin/bash\necho "{command} $*" >> "{home}/log"\n{body}\n')
        fake.chmod(0o755)
    env = {"HOME": str(home), "PATH": f"{fakes}:/usr/bin:/bin"}
    result = subprocess.run(
        ["bash", str(SCRIPTS / name)], env=env, capture_output=True, text=True, timeout=20
    )
    assert result.returncode == 0, result.stderr
    return (home / "log").read_text() if (home / "log").exists() else ""


def write(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_migration_moves_the_users_files_and_removes_the_old_installation(tmp_path):
    write(tmp_path / ".config/vox2ai/config.toml", "mine")
    write(tmp_path / ".config/vox2ai/preferences.md", "notes")
    write(tmp_path / ".local/state/vox2ai/reminders.json", "[]")
    write(tmp_path / ".config/systemd/user/vox2ai.service")
    write(tmp_path / ".local/share/vox2ai/venv/pyvenv.cfg")
    extension = tmp_path / ".local/share/gnome-shell/extensions/vox2ai@samluiz.com"
    write(extension / "metadata.json")
    link = tmp_path / ".local/bin/vox2ai"
    link.parent.mkdir(parents=True)
    link.symlink_to(tmp_path / ".local/share/vox2ai/venv/bin/vox2ai")

    dconf = """[ "$1" = read ] && [[ "$2" == */vox2ai/sound-feedback ]] && echo false; exit 0"""
    log = run_script("migrate_from_vox2ai.sh", tmp_path, dconf=dconf)

    assert (tmp_path / ".config/aye/config.toml").read_text() == "mine"
    assert (tmp_path / ".config/aye/preferences.md").read_text() == "notes"
    assert (tmp_path / ".local/state/aye/reminders.json").read_text() == "[]"
    assert "dconf write /org/gnome/shell/extensions/aye/sound-feedback false" in log
    assert log.count("dconf write") == 1
    assert "systemctl --user disable --now vox2ai.service" in log
    assert not extension.exists()
    assert not link.is_symlink()
    assert not (tmp_path / ".local/share/vox2ai").exists()
    assert not (tmp_path / ".config/vox2ai").exists()
    run_script("migrate_from_vox2ai.sh", tmp_path)  # Running it again changes nothing.
    assert (tmp_path / ".config/aye/config.toml").read_text() == "mine"


def test_migration_never_overwrites_or_deletes_what_it_did_not_create(tmp_path):
    write(tmp_path / ".config/vox2ai/config.toml", "old")
    write(tmp_path / ".config/aye/config.toml", "new")
    write(tmp_path / ".local/share/vox2ai/my-file", "keep")
    write(tmp_path / ".local/bin/vox2ai", "my own script")
    run_script("migrate_from_vox2ai.sh", tmp_path)
    assert (tmp_path / ".config/aye/config.toml").read_text() == "new"
    assert (tmp_path / ".config/vox2ai/config.toml").read_text() == "old"
    assert (tmp_path / ".local/share/vox2ai/my-file").exists()
    assert (tmp_path / ".local/bin/vox2ai").exists()


@pytest.mark.parametrize(
    ("current", "expected"),
    [
        ("@as []", "['aye@samluiz.com']"),
        ("['a@b', 'c@d']", "['a@b', 'c@d', 'aye@samluiz.com']"),
        ("['aye@samluiz.com']", None),
    ],
)
def test_extension_starts_at_the_next_login(tmp_path, current, expected):
    gsettings = f"""[ "$1" = get ] && echo "{current}"; exit 0"""
    log = run_script(
        "enable_gnome_extension.sh",
        tmp_path,
        **{"gnome-extensions": "exit 2", "gsettings": gsettings},
    )
    if expected is None:
        assert "gsettings set" not in log
    else:
        assert f"gsettings set org.gnome.shell enabled-extensions {expected}" in log


def test_api_keys_saved_under_the_old_name_still_work(monkeypatch):
    saved = {("vox2ai", "openai"): "secret"}

    class DeleteError(Exception):
        pass

    def delete(service, key):
        if saved.pop((service, key), None) is None:
            raise DeleteError

    errors = SimpleNamespace(KeyringError=OSError, PasswordDeleteError=DeleteError)
    fake = SimpleNamespace(
        get_password=lambda service, key: saved.get((service, key)),
        set_password=lambda service, key, value: saved.__setitem__((service, key), value),
        delete_password=delete,
        errors=errors,
    )
    monkeypatch.setitem(sys.modules, "keyring", fake)
    store = KeyringStore()
    assert store.get("openai") == "secret"
    assert saved == {("aye", "openai"): "secret"}
    saved[("vox2ai", "openai")] = "stale"
    store.delete("openai")
    assert store.get("openai") is None
