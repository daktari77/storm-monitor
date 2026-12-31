// Conversioni del locator Maidenhead; stesse regole di storm_monitor/geo.py.

const LOCATOR = /^[A-R]{2}[0-9]{2}(?:[A-X]{2})?$/;

const letterIndex = (letter) => letter.charCodeAt(0) - 65;
const letterAt = (index) => String.fromCharCode(65 + index);

/** Centro del quadrato di 4 o 6 caratteri; null se il locator non è valido. */
export function locatorToLatLon(locator) {
  const code = locator.toUpperCase();
  if (!LOCATOR.test(code)) return null;
  let lon = -180 + letterIndex(code[0]) * 20 + Number(code[2]) * 2;
  let lat = -90 + letterIndex(code[1]) * 10 + Number(code[3]);
  if (code.length === 4) return { lat: lat + 0.5, lon: lon + 1 };
  lon += (letterIndex(code[4]) * 5 + 2.5) / 60;
  lat += (letterIndex(code[5]) * 2.5 + 1.25) / 60;
  return { lat, lon };
}

/** Locator a 6 caratteri del punto dato. */
export function latLonToLocator(lat, lon) {
  const lonUnits = (((lon + 180) % 360) + 360) % 360;
  const latUnits = Math.min(Math.max(lat + 90, 0), 180 - 1e-9);
  const lonInSquare = lonUnits % 2;
  const latInSquare = latUnits % 1;
  return (
    letterAt(Math.floor(lonUnits / 20)) +
    letterAt(Math.floor(latUnits / 10)) +
    Math.floor((lonUnits % 20) / 2) +
    Math.floor(latUnits % 10) +
    letterAt(Math.min(Math.floor(lonInSquare * 12), 23)).toLowerCase() +
    letterAt(Math.min(Math.floor(latInSquare * 24), 23)).toLowerCase()
  );
}
