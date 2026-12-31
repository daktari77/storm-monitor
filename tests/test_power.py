"""Spegnimento: comando inviato, rifiuti e blocco fuori dal monitor installato."""

import asyncio

import pytest

from storm_monitor import power


async def test_disabled_outside_the_installed_service(monkeypatch):
    monkeypatch.delenv("STORM_POWER_OFF", raising=False)

    async def never(*_args, **_kwargs):
        raise AssertionError("comando lanciato")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", never)
    with pytest.raises(power.PowerOffRefused, match="installato"):
        await power.power_off()


@pytest.mark.parametrize(
    ("command", "message"),
    [
        (("true",), None),
        (("false",), "rifiutato"),
        (("/non/esiste",), "non riuscito"),
        (("sleep", "30"), "non risponde"),
    ],
)
async def test_result_of_the_command(monkeypatch, command, message):
    monkeypatch.setenv("STORM_POWER_OFF", "1")
    monkeypatch.setattr(power, "COMMAND", command)
    monkeypatch.setattr(power, "TIMEOUT_S", 0.3)
    if message is None:
        await power.power_off()
    else:
        with pytest.raises(power.PowerOffRefused, match=message):
            await power.power_off()
