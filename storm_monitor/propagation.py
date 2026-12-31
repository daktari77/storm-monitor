"""Stima semplice delle condizioni HF per banda, dal flusso solare e dall'indice K.

Non è una previsione per tratta: il flusso (SFI) dice quanto la ionosfera regge le
frequenze alte, il K quanto è disturbata. K da 4 a meno di 5 abbassa ogni banda di un
livello, K da 5 in su (tempesta geomagnetica) le porta tutte a «poor».
"""

import math

_LEVELS = ("poor", "fair", "good")
_POOR, _FAIR, _GOOD = range(3)

# Limiti inferiori di SFI delle colonne dopo la prima.
_SFI_STEPS = (90, 120, 150)
# Per banda, in metri: (giorno, notte) in ogni colonna di SFI.
_BASE = {
    "80-40": ((_FAIR, _GOOD), (_FAIR, _GOOD), (_POOR, _GOOD), (_POOR, _GOOD)),
    "30-20": ((_FAIR, _FAIR), (_GOOD, _FAIR), (_GOOD, _GOOD), (_GOOD, _GOOD)),
    "17-15": ((_POOR, _POOR), (_FAIR, _POOR), (_GOOD, _FAIR), (_GOOD, _FAIR)),
    "12-10": ((_POOR, _POOR), (_POOR, _POOR), (_FAIR, _POOR), (_GOOD, _POOR)),
}
_K_ACTIVE = 4
_K_STORM = 5


def band_conditions(sfi: float | None, k: float | None) -> dict[str, dict[str, str]] | None:
    """Livello di ogni gruppo di bande, di giorno e di notte; None se manca un dato."""
    if any(value is None or not math.isfinite(value) or value < 0 for value in (sfi, k)):
        return None
    column = sum(sfi >= step for step in _SFI_STEPS)
    if k >= _K_STORM:
        drop = _GOOD
    else:
        drop = 1 if k >= _K_ACTIVE else 0
    return {
        band: {
            time: _LEVELS[max(level - drop, _POOR)]
            for time, level in zip(("day", "night"), cells[column], strict=True)
        }
        for band, cells in _BASE.items()
    }
