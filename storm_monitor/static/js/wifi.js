// Scheda Wi-Fi delle Impostazioni: ricerca delle reti e collegamento.

import { askText } from "./keyboard.js";

const byId = (id) => document.getElementById(id);

/** Testo del pulsante di una rete. */
export function networkLabel({ ssid, signal, security, active }) {
  const protection = { open: "aperta", unsupported: "non supportata" }[security] ?? "protetta";
  return `${ssid} · ${signal}% · ${active ? "connessa" : protection}`;
}

async function post(path, body) {
  try {
    const response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const reply = await response.json().catch(() => ({}));
    if (response.ok) return { reply };
    return { error: typeof reply.detail === "string" ? reply.detail : "Richiesta rifiutata" };
  } catch {
    return { error: "Il monitor non risponde" };
  }
}

export function createWifiPanel({ say }) {
  const list = byId("wifi-list");
  const search = byId("wifi-scan");
  let busy = false;

  function setBusy(value) {
    busy = value;
    search.disabled = value;
    for (const button of list.querySelectorAll("button")) {
      button.disabled = value || button.dataset.security === "unsupported";
    }
  }

  async function scan() {
    say("Ricerca delle reti in corso");
    const { reply, error } = await post("/api/wifi/scan", {});
    if (error) return say(error);
    list.replaceChildren(
      ...reply.networks.map((network) => {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = networkLabel(network);
        button.dataset.security = network.security;
        button.setAttribute("aria-pressed", String(network.active));
        button.addEventListener("click", () => join(network));
        return button;
      }),
    );
    say(reply.networks.length ? "" : "Nessuna rete trovata");
  }

  async function join({ ssid, security }) {
    let password = "";
    if (security !== "open") {
      password = await askText({
        title: "Password",
        layout: "password",
        maxLength: 63,
        confirm: "Collega",
        validate: (text) => (text.length < 8 ? "Almeno 8 caratteri" : null),
      });
      if (password === null) return;
    }
    await run(async () => {
      say(`Collegamento a ${ssid} in corso`);
      const { error } = await post("/api/wifi/connect", { ssid, password });
      if (error) return say(error);
      await scan();
      say(`Collegato a ${ssid}`);
    });
  }

  async function run(task) {
    if (busy) return;
    setBusy(true);
    await task();
    setBusy(false);
  }

  search.addEventListener("click", () => run(scan));
}
