// Testi e numeri mostrati nelle pagine: funzioni pure, senza DOM.

const two = (number) => String(number).padStart(2, "0");

/** Ora locale «HH:MM» di un istante (millisecondi o testo ISO). */
export function localTime(instant) {
  const date = new Date(instant);
  return `${two(date.getHours())}:${two(date.getMinutes())}`;
}

export function utcTime(instant) {
  return new Date(instant).toISOString().slice(11, 16);
}

/** Ora locale «HH:MM:SS». */
export function localClock(instant) {
  return `${localTime(instant)}:${two(new Date(instant).getSeconds())}`;
}

export function utcClock(instant) {
  return new Date(instant).toISOString().slice(11, 19);
}

export function ageText(ms) {
  const minutes = Math.floor(ms / 60_000);
  if (minutes < 1) return "adesso";
  return minutes < 60 ? `${minutes} min fa` : `${Math.floor(minutes / 60)} h fa`;
}

/** Numero scritto con virgola o punto, entro ±limit; null se non valido. */
export function parseCoordinate(text, limit) {
  if (!/^-?\d+(?:[.,]\d*)?$/.test(text)) return null;
  const value = Number(text.replace(",", "."));
  return Math.abs(value) <= limit ? value : null;
}

/** Sposta un orario «HH:MM» di alcuni minuti, girando attorno a mezzanotte. */
export function shiftTime(time, minutes) {
  const [hour, minute] = time.split(":").map(Number);
  const total = (hour * 60 + minute + minutes + 1440) % 1440;
  return `${two(Math.floor(total / 60))}:${two(total % 60)}`;
}

/** Stato di una fonte in parole. */
export function feedStatus({ updated_at, stale, error }) {
  if (!updated_at) return error ? `ERRORE: ${error}` : "IN ATTESA";
  if (stale) return error ? `VECCHIO, ${error}` : "VECCHIO";
  return error ? `ERRORE: ${error}` : "OK";
}

const TRENDS = { rising: "in aumento", falling: "in diminuzione", steady: "stabile" };

/** Descrizione a parole della pressione, per chi non vede la freccia. */
export function pressureLabel({ hpa, trend }) {
  return `Pressione ${Math.round(hpa)} hPa, ${TRENDS[trend]}`;
}

const AIR_LEVELS = {
  good: "buona",
  fair: "discreta",
  moderate: "moderata",
  poor: "scarsa",
  very_poor: "pessima",
  extreme: "estrema",
};

/** Giudizio dell'indice europeo della qualità dell'aria. */
export const airLevelText = (level) => AIR_LEVELS[level];

/** Concentrazione in µg/m³: un decimale basta, i valori alti restano interi. */
export function amountText(value) {
  if (value === null) return "n.d.";
  const digits = value < 10 ? 1 : 0;
  return `${value.toLocaleString("it-IT", { maximumFractionDigits: digits })} µg/m³`;
}

const STORM_TRENDS = {
  closer: "in avvicinamento",
  away: "in allontanamento",
  steady: "stazionario",
};

/** Come si muove il temporale; testo vuoto se non si può dire. */
export const stormTrendText = (trend) => STORM_TRENDS[trend] ?? "";

/** Rischi delle prossime ore; testo vuoto se non c'è nulla da segnalare. */
export function outlookText(outlook, now) {
  const hour = (instant) => new Date(instant).getHours();
  const from = (instant) => (Date.parse(instant) <= now ? "già ora" : `dalle ${hour(instant)}`);
  const { storm_from: storm, gust_from: gust, gust_kmh: kmh, peak_from: peak, peak_kmh: top } =
    outlook ?? {};
  const parts = [];
  if (storm) parts.push(`temporali possibili ${from(storm)}`);
  if (gust && !peak) parts.push(`raffiche a ${kmh} km/h ${from(gust)}`);
  // Insieme ai temporali la riga è piena: resta il massimo, con la sua ora.
  else if (gust && storm) parts.push(`raffiche ${from(gust)}, ${top} km/h alle ${hour(peak)}`);
  else if (gust) parts.push(`raffiche da ${kmh} km/h ${from(gust)}, fino a ${top} alle ${hour(peak)}`);
  const text = parts.join(", ");
  return text && text[0].toUpperCase() + text.slice(1);
}

/** Affidabilità dei terremoti, che arrivano da due fonti: vale la peggiore. */
export function quakeDataStatus({ ingv, usgs }) {
  const received = [ingv, usgs].filter((feed) => feed?.updated_at);
  if (!received.length) return { kind: "missing", updatedAt: null };
  const updatedAt = Math.min(...received.map((feed) => Date.parse(feed.updated_at)));
  if (received.some((feed) => feed.stale)) return { kind: "stale", updatedAt };
  return { kind: received.length < 2 ? "partial" : "ok", updatedAt };
}

/** Ora di un dato, preceduta dal giorno se non è di oggi. */
export function dataTime(instant, now) {
  const date = new Date(instant);
  if (date.toDateString() === new Date(now).toDateString()) return localTime(date);
  return `${date.getDate()}/${date.getMonth() + 1} ${localTime(date)}`;
}

/** Ora da mostrare per una fonte: se è vecchia, quella propria del dato. */
export function feedTime({ updated_at, data_at, stale }, now) {
  if (!updated_at) return "mai";
  return stale ? dataTime(data_at ?? updated_at, now) : localTime(updated_at);
}
