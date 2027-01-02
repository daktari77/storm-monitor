// Allarme fulmini: testo della barra in alto, bordo di attenzione e banner.

import { ageText, localTime, stormTrendText } from "./format.js";

const MISSING = "DATI FULMINI NON DISPONIBILI";
const ALARM = 2;
const SOUND_PROBLEMS = { off: "SUONO DISATTIVATO", unavailable: "AUDIO NON DISPONIBILE" };
// Un tocco già in corso quando il banner compare non deve premere i suoi pulsanti.
const TAP_GUARD_MS = 700;
const COMPASS = [
  ["N", "NORD"],
  ["NE", "NORD-EST"],
  ["E", "EST"],
  ["SE", "SUD-EST"],
  ["S", "SUD"],
  ["SO", "SUD-OVEST"],
  ["O", "OVEST"],
  ["NO", "NORD-OVEST"],
];

const byId = (id) => document.getElementById(id);

// --- Testi ---

export function compassPoint(degrees) {
  const [short, long] = COMPASS[Math.floor((degrees + 22.5) / 45) % 8];
  return { short, long };
}

export function distanceText(km) {
  return km < 1 ? "meno di 1 km" : `${Math.round(km)} km`;
}

/** Distanza, direzione ed età dell'ultimo fulmine; null dopo un riavvio, se non si sa. */
function lastStrikeText(last, elapsedMs) {
  if (typeof last.last_distance_km !== "number") return null;
  const direction = compassPoint(last.last_bearing_deg).short;
  const age = ageText(last.last_age_s * 1000 + elapsedMs);
  return `${distanceText(last.last_distance_km)} ${direction}, ${age}`;
}

/** Testo sullo stato dei fulmini: ciò che non si conosce vale «non disponibili». */
export function lightningStatus(lightning, connection, elapsedMs = 0) {
  if (connection !== "ok") return MISSING;
  const near = () => lastStrikeText(lightning, elapsedMs) ?? "fulmini vicini";
  switch (lightning?.display) {
    case "clear":
      if (!lightning.source_ok) return MISSING;
      return lightning.data_until ? `Sereno, dati delle ${localTime(lightning.data_until)}` : "Sereno";
    case "observing":
      return `OSSERVAZIONE IN CORSO, ${Math.ceil(lightning.observing_left_s / 60)} min`;
    case "attention":
      return `Attenzione: ${near()}`;
    case "alarm":
      return `ALLARME: ${near()}`;
    default:
      return MISSING;
  }
}

/** Cosa fare durante l'attenzione, con la tendenza quando si conosce. */
export function attentionAdvice(trend) {
  const advice = "tacca ora le antenne, se è ancora lontano";
  const moving = stormTrendText(trend);
  return moving ? `${moving[0].toUpperCase()}${moving.slice(1)}: s${advice}` : `S${advice}`;
}

/** Età dell'ultimo fulmine, quanti ne sono caduti e come si muove il temporale. */
export function alarmDetail(shown, elapsedMs, reduced = false) {
  const known = typeof shown.last_distance_km === "number";
  const age = known ? ageText(shown.last_age_s * 1000 + elapsedMs) : "Distanza non nota";
  if (reduced || shown.drill) return age;
  const count = shown.count > 1 && `${shown.count} fulmini in 30 min`;
  return [age, count, stormTrendText(shown.trend)].filter(Boolean).join(", ");
}

/**
 * Avvisi da mostrare insieme all'allarme, dal più importante. Nella fascia ridotta
 * lo spazio è poco: senza collegamento la barra in alto dice già che i dati mancano, e
 * del «Silenzia» non riuscito (`silenceError`) non si riporta il motivo.
 */
export function alarmWarnings(
  lightning,
  connection,
  notificationsOn = false,
  reduced = false,
  silenceError = null,
) {
  const lost = connection !== "ok";
  const { sound, notifications } = lightning;
  return [
    silenceError && (reduced ? "Suono non fermato" : `Suono non fermato. ${silenceError}`),
    lost && "CONNESSIONE PERSA",
    (lost ? !reduced : !lightning.source_ok) && MISSING,
    SOUND_PROBLEMS[sound.problem],
    notificationsOn &&
      notifications.last_error &&
      `Telefono non avvisato: ${notifications.last_error}`,
  ].filter(Boolean);
}

/** Esito dell'ultimo messaggio al telefono. */
export function notificationStatus({ configured, sending, last_error, last_sent_at }) {
  if (!configured) return "NON CONFIGURATE";
  if (sending) return last_error ? `Nuovo tentativo in corso: ${last_error}` : "Invio in corso";
  if (last_error) return `NON INVIATO: ${last_error}`;
  return last_sent_at ? `Inviato alle ${localTime(last_sent_at)}` : "Nessun messaggio inviato";
}

/**
 * Allarme o prova da mostrare dopo un messaggio, null se non ce ne sono.
 * Un messaggio che non riporta il livello non fa sparire quello già visibile.
 */
export function nextAlarm(shown, lightning) {
  if (typeof lightning?.level !== "number") return shown;
  if (lightning.level === ALARM) return { ...lightning, drill: false };
  if (lightning.drill && lightning.drill_alarm) return { ...lightning.drill_alarm, drill: true };
  return null;
}

// --- Comandi ---

/** Invia un comando al server; rende il testo dell'errore, null se è riuscito. */
export async function postCommand(path, body = {}) {
  try {
    const response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(10_000),
    });
    if (response.ok) return null;
    const { detail } = await response.json();
    return typeof detail === "string" ? detail : "Comando non riuscito";
  } catch {
    return "Comando non riuscito: il server non risponde";
  }
}

// --- Banner ---

export function createAlarmView() {
  const banner = byId("alarm");
  let state = null;
  let receivedAt = 0;
  let shown = null;
  let shownAt = 0;
  let reduced = false;
  let silenceError = null;

  function update(next, now) {
    const alarm = nextAlarm(shown, next.lightning);
    // Un allarme diverso dal precedente si apre sempre a tutto schermo.
    if (alarm && alarm.id !== shown?.id) {
      reduced = false;
      shownAt = now;
      silenceError = null;
    }
    shown = alarm;
    state = next;
    receivedAt = now;
  }

  function renderBanner(connection, elapsedMs) {
    banner.hidden = !shown;
    document.body.classList.toggle("alarm-reduced", Boolean(shown) && reduced);
    if (!shown) return;
    banner.classList.toggle("reduced", reduced);
    banner.classList.toggle("drill", shown.drill);
    byId("alarm-title").textContent = shown.drill ? "PROVA" : "ALLARME FULMINI";

    const known = typeof shown.last_distance_km === "number";
    const point = known && compassPoint(shown.last_bearing_deg);
    byId("alarm-distance").textContent = known ? distanceText(shown.last_distance_km) : "VICINO";
    byId("alarm-distance").classList.toggle("long", !known || shown.last_distance_km < 1);
    byId("alarm-direction").textContent = known ? (reduced ? point.short : point.long) : "";
    byId("alarm-age").textContent = alarmDetail(shown, elapsedMs, reduced);

    const { lightning, settings } = state;
    const warnings = alarmWarnings(
      lightning,
      connection,
      settings.notifications,
      reduced,
      silenceError,
    );
    byId("alarm-warnings").textContent = warnings.join(" · ");

    // Dalla LAN l'allarme si vede ma non si silenzia.
    byId("alarm-silence").hidden = !state.editable;
    byId("alarm-silence").disabled = shown.silenced;
    byId("alarm-silence").textContent = shown.silenced ? "Silenziato" : "Silenzia";
    byId("alarm-resize").textContent = reduced ? "Ingrandisci" : "Riduci";
  }

  /** Aggiorna testi ed età; va chiamata a ogni messaggio e ogni secondo. */
  function render(connection, now) {
    const lightning = state?.lightning;
    const elapsedMs = now - receivedAt;
    const display = connection === "ok" ? lightning?.display : "unavailable";
    byId("lightning-text").textContent = lightningStatus(lightning, connection, elapsedMs);
    byId("lightning-advice").textContent = attentionAdvice(lightning?.trend);
    byId("lightning").dataset.display = display ?? "unavailable";
    // Il bordo resta anche senza collegamento: l'ultimo stato noto era un'allerta.
    const attention = lightning?.display === "attention";
    document.body.classList.toggle("attention", attention);
    byId("notice-lightning").hidden = !(attention && !lightning.source_ok && connection === "ok");
    renderBanner(connection, elapsedMs);
  }

  const onTap = (id, action) =>
    byId(id).addEventListener("click", () => {
      if (performance.now() - shownAt >= TAP_GUARD_MS) action();
    });

  onTap("alarm-silence", async () => {
    const { id } = shown;
    const error = await postCommand("/api/alarm/silence", { id });
    if (shown?.id === id) silenceError = error;
  });
  onTap("alarm-resize", () => {
    reduced = !reduced;
    // Il pulsante cambia posto: un secondo tocco rapido non deve premerne un altro.
    shownAt = performance.now();
    banner.dispatchEvent(new Event("resized"));
  });

  return {
    update,
    render,
    /** Vero se c'è un allarme o una prova sullo schermo. */
    get active() {
      return shown !== null;
    },
    onResize: (listener) => banner.addEventListener("resized", listener),
  };
}
