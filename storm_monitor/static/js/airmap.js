// Livello della qualità dell'aria: sta al posto della pioggia, mai insieme.

import { localTime } from "./format.js";

const OPACITY = 0.75;

const byId = (id) => document.getElementById(id);

export function createAirMap(map) {
  const pane = map.createPane("air");
  // La stessa altezza del radar: sopra terra e confini, sotto cerchi e fulmini.
  pane.style.zIndex = 205;
  pane.style.pointerEvents = "none";

  let on = false;
  let data = null;
  let layer = null;
  let drawn = "";

  function drawScale() {
    byId("air-scale").replaceChildren(
      ...data.scale.map(([limit, color]) => {
        const step = document.createElement("span");
        step.textContent = limit;
        step.style.borderColor = color;
        return step;
      }),
    );
  }

  function render() {
    byId("layer-air").setAttribute("aria-pressed", String(on));
    byId("radar-box").hidden = on;
    byId("air-map-box").hidden = !on;
    byId("air-map-time").textContent = data ? localTime(data.time) : "";
    byId("air-map-name").textContent = data ? "Qualità dell'aria, stima" : "ARIA: DATI ASSENTI";
    byId("air-key").hidden = !data;

    const url = on && data ? data.url : "";
    byId("page-map").classList.toggle("air-on", url !== "");
    if (url === drawn) return;
    drawn = url;
    layer?.remove();
    layer = null;
    if (!url) return;
    drawScale();
    const [south, west, north, east] = data.bounds;
    layer = L.imageOverlay(url, [[south, west], [north, east]], { pane: "air", opacity: OPACITY });
    layer.addTo(map);
  }

  return {
    isOn: () => on,
    setOn(value) {
      on = value;
      render();
    },
    update(value) {
      data = value ?? null;
      render();
    },
  };
}
