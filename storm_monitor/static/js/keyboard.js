// Tastiera a schermo: il monitor non ne ha una propria.

const LAYOUTS = {
  locator: ["1234567890", "QWERTYUIOP", "ASDFGHJKL", "ZXCVBNM"],
  callsign: ["1234567890", "QWERTYUIOP", "ASDFGHJKL", "ZXCVBNM/"],
  number: ["789", "456", "123", "-0,"],
};

// Password Wi-Fi: tutti i caratteri ASCII stampabili, su tre pagine.
const SHIFT = { key: "shift", label: "⇧", page: "upper" };
const SYMBOLS = { key: "symbols", label: "#+=", page: "symbols" };
const PASSWORD = {
  lower: ["1234567890", "qwertyuiop", "asdfghjkl", [..."zxcvbnm", SHIFT, SYMBOLS]],
  upper: [
    "1234567890",
    "QWERTYUIOP",
    "ASDFGHJKL",
    [..."ZXCVBNM", { ...SHIFT, page: "lower" }, SYMBOLS],
  ],
  symbols: [
    "!\"#$%&'()*",
    "+,-./:;<=>",
    "?@[\\]^_`{",
    ["|", "}", "~", { label: "Spazio", text: " " }, { label: "ABC", page: "lower" }],
  ],
};

const byId = (id) => document.getElementById(id);

/**
 * Chiede un testo. `validate` restituisce un messaggio di errore oppure null.
 * La promessa vale il testo confermato, o null se si annulla.
 */
export function askText({ title, layout, maxLength, confirm, validate }) {
  const dialog = byId("keyboard");
  const output = byId("keyboard-value");
  const error = byId("keyboard-error");
  let text = "";
  const show = (value) => {
    text = value.slice(0, maxLength);
    output.textContent = text;
    output.scrollLeft = output.scrollWidth;
    error.textContent = "";
  };

  const keys = byId("keyboard-keys");
  const draw = (rows) =>
    keys.replaceChildren(
      ...rows.map((row) => {
        const line = document.createElement("div");
        for (const key of row) {
          const { label, text: typed = label, page } =
            typeof key === "string" ? { label: key } : key;
          const button = document.createElement("button");
          button.type = "button";
          button.textContent = label;
          if (label === "Spazio") button.className = "space";
          button.addEventListener(
            "click",
            page ? () => draw(PASSWORD[page]) : () => show(text + typed),
          );
          line.append(button);
        }
        return line;
      }),
    );

  byId("keyboard-title").textContent = title;
  byId("keyboard-confirm").textContent = confirm;
  keys.classList.toggle("wide", layout === "number");
  draw(layout === "password" ? PASSWORD.lower : LAYOUTS[layout]);
  show("");

  return new Promise((resolve) => {
    let result = null;
    byId("keyboard-delete").onclick = () => show(text.slice(0, -1));
    byId("keyboard-cancel").onclick = () => dialog.close();
    byId("keyboard-confirm").onclick = () => {
      const problem = validate(text);
      if (problem) {
        error.textContent = problem;
        return;
      }
      result = text;
      dialog.close();
    };
    dialog.onclose = () => resolve(result);
    // Non modale: la fascia di un allarme ridotto deve restare visibile e usabile.
    dialog.show();
  });
}

/** Chiude la tastiera, se aperta, come con «Annulla». */
export function closeKeyboard() {
  byId("keyboard").close();
}
