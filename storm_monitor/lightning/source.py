"""Interfaccia di una fonte di fulmini."""

from collections.abc import Callable
from typing import Protocol

from storm_monitor.lightning.alarm import Strike


class LightningSource(Protocol):
    """Fonte di fulmini in tempo reale.

    Una fonte che smette di dare segnali di vita deve chiamare da sé
    `on_status(False)`: la macchina a stati non ha un tempo massimo e, senza
    quella chiamata, considererebbe la fonte ancora attiva e mostrerebbe
    «Sereno» senza dati. L'assenza di fulmini non è un guasto.

    Se `run` termina o solleva un'eccezione, il servizio segna la fonte come
    assente e la riavvia. Le funzioni ricevute vanno chiamate dal ciclo asyncio.

    `delay_s` è il ritardo massimo con cui un fulmine può arrivare mentre la fonte
    è attiva: «sereno» e cessato allarme aspettano altrettanto.
    """

    delay_s: float

    async def run(
        self, on_strike: Callable[[Strike], None], on_status: Callable[[bool], None]
    ) -> None: ...
