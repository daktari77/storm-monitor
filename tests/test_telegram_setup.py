"""Collegamento del bot: scelta della chat e file delle credenziali."""

import runpy
from pathlib import Path

from storm_monitor.notify import _read_credentials

SETUP = runpy.run_path(str(Path(__file__).parents[1] / "deploy/telegram_setup.py"))


def test_only_private_chats_are_chosen():
    def message(chat_id, kind):
        return {"message": {"chat": {"id": chat_id, "type": kind}}}

    updates = [message(1, "private"), message(2, "private"), message(-3, "group"), {"edited": {}}]
    assert SETUP["find_chat"](updates)["id"] == 2
    assert SETUP["find_chat"]([message(-3, "group")]) is None


def test_saved_file_is_private_and_readable_by_the_app(tmp_path):
    target = tmp_path / "storm-monitor/telegram.json"
    for chat_id in (1, 42):
        SETUP["save"](target, {"token": "123:abc", "chat_id": chat_id})
    assert target.stat().st_mode & 0o777 == 0o600
    assert _read_credentials(target).chat_id == 42
    assert [p.name for p in target.parent.iterdir()] == ["telegram.json"]
