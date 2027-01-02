// Prossime 24 ore: una fascia bassa che si apre a richiesta e lascia libera la stazione.

import { compassPoint } from "./alarm.js";
import { localTime } from "./format.js";

export const WINDY_KMH = 50;
const MISSING = "–";

const byId = (id) => document.getElementById(id);
const whole = (value) => (value === null ? MISSING : String(Math.round(value)).replace(/^-0$/, "0"));

/** Millimetri di pioggia: un decimale solo sotto 10, dove conta. */
export function rainText(mm) {
  if (mm === null) return MISSING;
  const digits = mm < 9.95 ? 1 : 0;
  return mm === 0 ? "0" : mm.toLocaleString("it-IT", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

/** Una colonna per ora; `tomorrow` segna la prima ora del giorno dopo. */
export function forecastColumns(hours) {
  return hours.map((hour, index) => {
    const start = new Date(hour.start);
    const before = index && new Date(hours[index - 1].start);
    return {
      hour: String(start.getHours()),
      storm: hour.storm,
      temperature: whole(hour.temperature_c),
      rain: rainText(hour.rain_mm),
      wet: hour.rain_mm > 0,
      gust: whole(hour.gust_kmh),
      windy: hour.gust_kmh >= WINDY_KMH,
      tomorrow: Boolean(before) && before.getDate() !== start.getDate(),
    };
  });
}

/** Condizioni dell'ora in corso. */
export function currentText({ temperature_c, wind_kmh, wind_deg, gust_kmh }) {
  const from = wind_kmh >= 1 && wind_deg !== null ? ` da ${compassPoint(wind_deg).short}` : "";
  return [
    `Ora ${whole(temperature_c)} °C`,
    `vento ${whole(wind_kmh)}${from}`,
    `raffiche ${whole(gust_kmh)} km/h`,
  ].join(", ");
}

/** Testo al posto della tabella: un dato vecchio non si mostra come previsione. */
export function missingText(feed) {
  const last = feed?.updated_at ? `, ultimi dati delle ${localTime(feed.updated_at)}` : "";
  return `Previsione non disponibile${last}`;
}

export function createForecast() {
  const box = byId("forecast");
  const opener = byId("lightning");
  let state = null;

  function cell(text, className = "") {
    const element = document.createElement("span");
    element.textContent = text;
    element.className = className;
    return element;
  }

  function column(data) {
    const element = document.createElement("div");
    element.classList.toggle("tomorrow", data.tomorrow);
    element.append(
      cell(data.hour, data.storm ? "hour storm" : "hour"),
      cell(data.temperature),
      cell(data.rain, data.wet ? "wet" : "dry"),
      cell(data.gust, data.windy ? "windy" : ""),
    );
    if (data.storm) element.firstChild.setAttribute("aria-label", `${data.hour}, temporale possibile`);
    return element;
  }

  function render() {
    if (box.hidden) return;
    const hours = state?.forecast ?? [];
    byId("forecast-table").hidden = !hours.length;
    byId("forecast-now").textContent = hours.length
      ? currentText(hours[0])
      : missingText(state?.feeds.weather);
    byId("forecast-tomorrow").hidden = true;
    if (!hours.length) return;
    const columns = forecastColumns(hours);
    byId("forecast-hours").replaceChildren(...columns.map(column));
    // La scritta «domani» sta sopra la mezzanotte; le condizioni di adesso dall'altro lato.
    const midnight = columns.findIndex(({ tomorrow }) => tomorrow);
    const label = byId("forecast-tomorrow");
    label.hidden = midnight < 0;
    box.classList.toggle("early", midnight >= 0 && midnight < columns.length / 2);
    label.style.setProperty("--column", midnight);
  }

  function open(wanted) {
    box.hidden = !wanted || opener.disabled;
    opener.setAttribute("aria-expanded", String(!box.hidden));
    render();
  }

  opener.addEventListener("click", () => open(box.hidden));
  document.addEventListener("click", ({ target }) => {
    if (!target.closest("#forecast, #lightning")) open(false);
  });

  return {
    /** Con un allarme in corso la fascia non si apre e quella aperta si chiude. */
    update(next, alarmActive) {
      state = next;
      opener.disabled = alarmActive;
      if (alarmActive) open(false);
      render();
    },
    close: () => open(false),
  };
}
