// Posizione del Sole e confine fra giorno e notte: funzioni pure, angoli in gradi.

const RAD = Math.PI / 180;
const J2000 = Date.UTC(2000, 0, 1, 12);
// All'equinozio il confine coincide con due meridiani e la sua latitudine non è
// definita: una declinazione minima lo rende quasi verticale senza dividere per zero.
const MIN_DECLINATION = 1e-4;

const wrap = (degrees) => ((((degrees + 180) % 360) + 360) % 360) - 180;

/** Punto con il Sole allo zenit, [lat, lon]; formula dell'Astronomical Almanac, entro 0,02°. */
export function subsolarPoint(date) {
  const days = (date.getTime() - J2000) / 86_400_000;
  const anomaly = (357.528 + 0.9856003 * days) * RAD;
  const longitude =
    (280.46 + 0.9856474 * days + 1.915 * Math.sin(anomaly) + 0.02 * Math.sin(2 * anomaly)) * RAD;
  const tilt = (23.439 - 0.0000004 * days) * RAD;
  const declination = Math.asin(Math.sin(tilt) * Math.sin(longitude)) / RAD;
  const ascension = Math.atan2(Math.cos(tilt) * Math.sin(longitude), Math.cos(longitude)) / RAD;
  const sidereal = 280.46062 + 360.98564737 * days;
  return [declination, wrap(ascension - sidereal)];
}

/** Altezza geometrica del Sole sull'orizzonte. */
export function sunAltitude(lat, lon, date) {
  const [declination, sunLon] = subsolarPoint(date);
  const sine =
    Math.sin(lat * RAD) * Math.sin(declination * RAD) +
    Math.cos(lat * RAD) * Math.cos(declination * RAD) * Math.cos((lon - sunLon) * RAD);
  return Math.asin(Math.min(1, Math.max(-1, sine))) / RAD;
}

const usableDeclination = (declination) =>
  Math.abs(declination) < MIN_DECLINATION ? MIN_DECLINATION : declination;

/** Punti [lat, lon] col Sole all'orizzonte, uno per grado di longitudine da -180 a 180. */
export function terminator(date, sun = subsolarPoint(date)) {
  const slope = Math.tan(usableDeclination(sun[0]) * RAD);
  return Array.from({ length: 361 }, (_, i) => {
    const lon = i - 180;
    return [Math.atan(-Math.cos((lon - sun[1]) * RAD) / slope) / RAD, lon];
  });
}

/** Poligono [lat, lon][] della parte in ombra, chiuso sul polo dov'è notte. */
export function nightOutline(date, sun = subsolarPoint(date)) {
  const pole = usableDeclination(sun[0]) > 0 ? -90 : 90;
  return [...terminator(date, sun), [pole, 180], [pole, -180]];
}
