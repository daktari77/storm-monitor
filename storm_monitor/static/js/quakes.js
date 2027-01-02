// Terremoti: avviso per quelli forti e vicini, ed elenco a lato della mappa.

import { compassPoint } from "./alarm.js";
import { ageText } from "./format.js";

const byId = (id) => document.getElementById(id);
const number = (value) => value.toLocaleString("it-IT", { maximumFractionDigits: 1 });

/** Distanza e direzione dal QTH; testo vuoto senza posizione. */
export function quakeWhere({ distance_km: km, bearing_deg: bearing }) {
  if (typeof km !== "number") return "";
  return `${km < 1 ? "meno di 1" : Math.round(km)} km ${compassPoint(bearing).short}`;
}

/** Cosa contiene l'elenco, perché un filtro non sembri assenza di terremoti. */
export function filterText({ quake_min: min, quake_km: km }) {
  return `24 ore, da M ${number(min)}${km ? `, entro ${km} km` : ""}`;
}

/** Avviso in alto: dice subito che non è un preavviso. */
export function noticeText(quake, now) {
  const where = quakeWhere(quake);
  return `già avvenuto, ${ageText(now - Date.parse(quake.time))}${where && `, a ${where}`}`;
}

export function createQuakeNotice() {
  const closed = new Set();
  let shown = null;
  byId("quake-notice-close").addEventListener("click", () => {
    if (shown) closed.add(shown.id);
    byId("quake-notice").hidden = true;
  });
  return {
    /** Vero se l'avviso è sullo schermo: quello dei passaggi gli cede il posto. */
    render(quake, now, alarmActive) {
      shown = quake && !alarmActive && !closed.has(quake.id) ? quake : null;
      byId("quake-notice").hidden = !shown;
      if (!shown) return false;
      byId("quake-notice-name").textContent = `Terremoto M ${number(shown.magnitude)}`;
      byId("quake-notice-text").textContent = noticeText(shown, now);
      return true;
    },
  };
}

/** Elenco apribile dalla legenda; `onChoose` riceve il terremoto toccato. */
export function createQuakeList(onChoose) {
  const box = byId("quake-list");
  const opener = byId("quake-open");
  let view = null;

  function row(quake, now) {
    const button = document.createElement("button");
    button.type = "button";
    const age = ageText(now - Date.parse(quake.time));
    const first = document.createElement("strong");
    first.textContent = [`M ${number(quake.magnitude)}`, quakeWhere(quake)].filter(Boolean).join(", ");
    const second = document.createElement("span");
    second.textContent = `${age}, ${quake.place}`;
    button.append(first, second);
    button.addEventListener("click", () => {
      open(false);
      onChoose(quake);
    });
    return button;
  }

  function render() {
    if (box.hidden || !view) return;
    const { quakes, settings, missing, now } = view;
    byId("quake-filter").textContent = filterText(settings);
    const empty = byId("quake-empty");
    empty.hidden = quakes.length > 0;
    empty.textContent = missing ? "Dati dei terremoti non disponibili" : "Nessun terremoto";
    byId("quake-rows").replaceChildren(...quakes.map((quake) => row(quake, now)));
  }

  function open(wanted) {
    box.hidden = !wanted;
    opener.setAttribute("aria-expanded", String(wanted));
    render();
  }

  opener.addEventListener("click", () => open(box.hidden));
  document.addEventListener("click", ({ target }) => {
    if (!target.closest("#quake-list, #quake-open")) open(false);
  });

  return {
    /** Si ridisegna solo se serve: rifare le righe sotto il dito perderebbe il tocco. */
    update(next) {
      const key = JSON.stringify([next.quakes, next.settings, next.missing, Math.floor(next.now / 60_000)]);
      if (key === view?.key) return;
      view = { ...next, key };
      render();
    },
    close: () => open(false),
  };
}
