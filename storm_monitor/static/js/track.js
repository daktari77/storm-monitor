// Traccia a terra di un satellite: punti {time, lat, lon} in ordine, `time` in millisecondi.

/** Longitudine di `lon` più vicina a `from`: può uscire da ±180. */
const unwrap = (from, lon) => lon + 360 * Math.round((from - lon) / 360);
const wrap = (lon) => (lon > 180 ? lon - 360 : lon < -180 ? lon + 360 : lon);

/** Posizione interpolata [lat, lon]; null fuori dalla traccia. */
export function trackPosition(track, now) {
  const next = track.findIndex(({ time }) => time >= now);
  if (next < 0) return null;
  const b = track[next];
  if (b.time === now) return [b.lat, b.lon];
  if (next === 0) return null;
  const a = track[next - 1];
  const part = (now - a.time) / (b.time - a.time);
  return [a.lat + part * (b.lat - a.lat), wrap(a.lon + part * (unwrap(a.lon, b.lon) - a.lon))];
}

/** Tratti [lat, lon][] fra due istanti, spezzati sul bordo della mappa all'antimeridiano. */
export function trackSegments(track, from, to) {
  if (!track.length) return [];
  const start = Math.max(from, track[0].time);
  const end = Math.min(to, track.at(-1).time);
  if (start >= end) return [];
  const points = [
    trackPosition(track, start),
    ...track.filter(({ time }) => time > start && time < end).map(({ lat, lon }) => [lat, lon]),
    trackPosition(track, end),
  ];
  const segments = [[points[0]]];
  points.slice(1).forEach(([lat, lon], i) => {
    const [lastLat, lastLon] = points[i];
    const straight = unwrap(lastLon, lon);
    if (straight !== lon) {
      const edge = straight > lon ? 180 : -180;
      const part = straight === lastLon ? 0 : (edge - lastLon) / (straight - lastLon);
      const crossing = lastLat + part * (lat - lastLat);
      segments.at(-1).push([crossing, edge]);
      segments.push([[crossing, -edge]]);
    }
    segments.at(-1).push([lat, lon]);
  });
  return segments;
}
