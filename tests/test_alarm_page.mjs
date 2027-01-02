import assert from "node:assert/strict";
import { test } from "node:test";

import {
  alarmDetail,
  alarmWarnings,
  attentionAdvice,
  compassPoint,
  distanceText,
  lightningStatus,
  nextAlarm,
  notificationStatus,
} from "../storm_monitor/static/js/alarm.js";

const MISSING = "DATI FULMINI NON DISPONIBILI";
const lightning = (changes = {}) => ({
  display: "clear",
  level: 0,
  source_ok: true,
  observing_left_s: 0,
  last_distance_km: null,
  last_bearing_deg: null,
  last_age_s: null,
  id: null,
  silenced: false,
  drill: false,
  drill_alarm: null,
  strikes: [],
  sound: { error: null, problem: null },
  notifications: { configured: true, sending: false, last_error: null, last_sent_at: null },
  ...changes,
});
const strike = { last_distance_km: 12.4, last_bearing_deg: 315, last_age_s: 100 };
const real = lightning({ display: "alarm", level: 2, id: "a", ...strike });
const drill = lightning({ drill: true, drill_alarm: { id: "p", silenced: false, ...strike } });

test("i fulmini non risultano mai tranquilli senza dati", () => {
  assert.equal(lightningStatus(lightning({ display: "unavailable" }), "ok"), MISSING);
  assert.equal(lightningStatus(lightning(), "lost"), MISSING);
  assert.equal(lightningStatus(lightning({ display: "sconosciuto" }), "ok"), MISSING);
  assert.equal(lightningStatus(lightning({ source_ok: false }), "ok"), MISSING);
  assert.equal(lightningStatus(undefined, "ok"), MISSING);
  assert.equal(lightningStatus(null, "ok"), MISSING);
});

test("testo di ogni stato nella barra in alto", () => {
  assert.equal(lightningStatus(lightning(), "ok"), "Sereno");
  const observing = (left) =>
    lightningStatus(lightning({ display: "observing", observing_left_s: left }), "ok");
  assert.equal(observing(1800), "OSSERVAZIONE IN CORSO, 30 min");
  assert.equal(observing(61), "OSSERVAZIONE IN CORSO, 2 min");
  assert.equal(observing(1), "OSSERVAZIONE IN CORSO, 1 min");
  const attention = lightning({ display: "attention", level: 1, ...strike });
  assert.equal(lightningStatus(attention, "ok"), "Attenzione: 12 km NO, 1 min fa");
  assert.equal(lightningStatus(attention, "ok", 60_000), "Attenzione: 12 km NO, 2 min fa");
  assert.equal(lightningStatus(real, "ok"), "ALLARME: 12 km NO, 1 min fa");
  const restored = lightning({ display: "attention", level: 1 });
  assert.equal(lightningStatus(restored, "ok"), "Attenzione: fulmini vicini");
});

test("«Sereno» dice fino a quando arrivano i dati", () => {
  const until = new Date(2026, 6, 1, 11, 50).toISOString();
  assert.equal(lightningStatus(lightning({ data_until: until }), "ok"), "Sereno, dati delle 11:50");
});

test("consiglio e tendenza durante l'attenzione", () => {
  assert.equal(attentionAdvice(null), "Stacca ora le antenne, se è ancora lontano");
  assert.equal(
    attentionAdvice("closer"),
    "In avvicinamento: stacca ora le antenne, se è ancora lontano",
  );
});

test("dettagli dell'allarme", () => {
  const shown = { ...strike, count: 14, trend: "closer" };
  assert.equal(alarmDetail(shown, 0), "1 min fa, 14 fulmini in 30 min, in avvicinamento");
  assert.equal(alarmDetail(shown, 0, true), "1 min fa");
  assert.equal(alarmDetail({ ...strike, count: 1, trend: null }, 0), "1 min fa");
  assert.equal(alarmDetail({ ...strike, drill: true }, 0), "1 min fa");
  assert.equal(alarmDetail({ last_distance_km: null }, 0), "Distanza non nota");
});

test("distanza e direzione", () => {
  assert.equal(distanceText(12.4), "12 km");
  assert.equal(distanceText(12.5), "13 km");
  assert.equal(distanceText(0.99), "meno di 1 km");
  assert.equal(distanceText(1), "1 km");
  assert.deepEqual([0, 22.4, 22.5, 180, 315, 337.5, 359.9].map((d) => compassPoint(d).short), [
    "N", "N", "NE", "S", "NO", "N", "N",
  ]);
  assert.equal(compassPoint(270).long, "OVEST");
});

test("il banner sparisce solo se il server dice che l'allarme non c'è più", () => {
  const shown = nextAlarm(null, real);
  assert.equal(shown.id, "a");
  assert.equal(shown.drill, false);
  assert.equal(nextAlarm(shown, undefined), shown);
  assert.equal(nextAlarm(shown, {}), shown);
  assert.equal(nextAlarm(shown, lightning({ display: "attention", level: 1 })), null);
  assert.equal(nextAlarm(shown, lightning()), null);
});

test("la prova è riconoscibile e un allarme vero ha la precedenza", () => {
  assert.equal(nextAlarm(null, drill).drill, true);
  assert.equal(nextAlarm(null, drill).id, "p");
  assert.equal(nextAlarm(null, { ...drill, ...real, drill: true }).drill, false);
});

test("gli avvisi nel banner si sommano", () => {
  assert.deepEqual(alarmWarnings(real, "ok"), []);
  const down = { ...real, source_ok: false, sound: { error: "x", problem: "unavailable" } };
  assert.deepEqual(alarmWarnings(down, "ok"), [MISSING, "AUDIO NON DISPONIBILE"]);
  assert.deepEqual(alarmWarnings(real, "lost"), ["CONNESSIONE PERSA", MISSING]);
  const phone = { ...real.notifications, last_error: "errore di rete" };
  const failed = alarmWarnings({ ...real, notifications: phone }, "ok", true);
  assert.deepEqual(failed, ["Telefono non avvisato: errore di rete"]);
  assert.deepEqual(alarmWarnings({ ...real, notifications: phone }, "ok", false), []);
});

test("esito delle notifiche", () => {
  const status = (changes) => notificationStatus({ ...real.notifications, ...changes });
  assert.equal(status({ configured: false, last_error: "x" }), "NON CONFIGURATE");
  assert.equal(status({}), "Nessun messaggio inviato");
  assert.equal(status({ sending: true }), "Invio in corso");
  const retrying = status({ sending: true, last_error: "errore di rete" });
  assert.equal(retrying, "Nuovo tentativo in corso: errore di rete");
  assert.equal(status({ last_error: "errore di rete" }), "NON INVIATO: errore di rete");
  assert.match(status({ last_sent_at: "2026-12-29T10:00:00Z" }), /^Inviato alle \d\d:\d\d$/);
});

test("un allarme muto dice perché, anche nella fascia ridotta", () => {
  const muted = { ...real, sound: { error: null, problem: "off" } };
  assert.deepEqual(alarmWarnings(muted, "ok"), ["SUONO DISATTIVATO"]);
  // Silenziato con l'audio guasto: il server non segnala un problema del suono.
  const silenced = { ...real, silenced: true, sound: { error: "x", problem: null } };
  assert.deepEqual(alarmWarnings(silenced, "ok"), []);
  // Nella fascia lo spazio è poco e la barra sotto dice già che i dati mancano.
  const strip = alarmWarnings(muted, "lost", false, true);
  assert.deepEqual(strip, ["CONNESSIONE PERSA", "SUONO DISATTIVATO"]);
  const down = alarmWarnings({ ...muted, source_ok: false }, "ok", false, true);
  assert.deepEqual(down, [MISSING, "SUONO DISATTIVATO"]);
});

test("il «Silenzia» non riuscito è il primo avviso, breve nella fascia ridotta", () => {
  const down = { ...real, sound: { error: "x", problem: "unavailable" } };
  const failure = "Comando non riuscito: il server non risponde";
  assert.deepEqual(alarmWarnings(down, "lost", false, true, failure), [
    "Suono non fermato",
    "CONNESSIONE PERSA",
    "AUDIO NON DISPONIBILE",
  ]);
  assert.equal(alarmWarnings(real, "ok", false, false, failure)[0], `Suono non fermato. ${failure}`);
});
