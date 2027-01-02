// Allerta meteo della Protezione Civile: riquadro nella barra e dettaglio al tocco.

const LEVELS = { none: "nessuna", yellow: "gialla", orange: "arancione", red: "rossa" };
const RISKS = ["storms", "hydraulic", "hydrogeological"];

const byId = (id) => document.getElementById(id);

export const levelText = (level) => LEVELS[level] ?? "n.d.";

/** «2027-01-02T15:54», ora italiana, diventa «02/01 alle 15:54». */
export function issuedText(issued) {
  const [, month, day, time] = issued.match(/^\d+-(\d+)-(\d+)T(\d+:\d+)/);
  return `${day}/${month} alle ${time}`;
}

export function createWarning() {
  function open(shown) {
    byId("warning-box").hidden = !shown;
    byId("warning").setAttribute("aria-expanded", String(shown));
  }

  byId("warning").addEventListener("click", () => open(byId("warning-box").hidden));

  return {
    close: () => open(false),
    /** `covered`: i fulmini vicini occupano tutta la fascia. */
    update(alert, covered) {
      const visible = Boolean(alert) && alert.level !== "none" && !covered;
      byId("warning").hidden = !visible;
      if (!visible) {
        open(false);
        return;
      }
      const known = alert.level !== null;
      byId("warning").dataset.level = byId("warning-box").dataset.level = alert.level ?? "";
      byId("warning-level").textContent = known ? levelText(alert.level).toUpperCase() : "n.d.";
      byId("warning-title").textContent = known
        ? `Allerta ${levelText(alert.level)}`
        : "Allerta: dati non disponibili";
      byId("warning-zone").hidden = byId("warning-table").hidden = !known;
      byId("warning-zone").textContent = known ? alert.zone : "";
      for (const day of ["today", "tomorrow"]) {
        for (const risk of RISKS) {
          const level = alert[day]?.[risk];
          const cell = byId(`warning-${day}-${risk}`);
          cell.textContent = levelText(level);
          cell.classList.toggle("active", Boolean(level) && level !== "none");
        }
      }
      byId("warning-note").textContent = known
        ? `Protezione Civile, bollettino del ${issuedText(alert.issued)}`
        : "Non significa che non ci siano allerte.";
    },
  };
}
