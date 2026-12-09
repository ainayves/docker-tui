// Le bouton de la barre d'outils : hôte, utilisateur, mot de passe, et un
// onglet s'ouvre sur dsup.
//
// Le mot de passe ne passe que par chrome.storage.session : une mémoire
// réservée aux pages de l'extension, jamais écrite sur disque, vidée à la
// fermeture du navigateur. L'onglet l'y lit une fois et l'efface aussitôt.

import { HOST_NAME } from "./bridge.js";

const RECENT_MAX = 5;

const $ = (id) => document.getElementById(id);
const form = $("form");
const host = $("host");
const user = $("user");
const port = $("port");
const password = $("password");
const open = $("open");
const error = $("error");
const bridge = $("bridge");
const recent = $("recent");

function showError(html) {
  error.innerHTML = html;
  error.hidden = !html;
}

// Le pont est-il installé ? Sans lui, l'onglet n'aurait aucun réseau : mieux
// vaut le dire ici que laisser démarrer un Linux qui ne joindra rien.
async function checkBridge() {
  try {
    const answer = await chrome.runtime.sendNativeMessage(HOST_NAME, { t: "hello" });
    bridge.textContent = `pont ${answer.version}`;
    bridge.className = "bridge ok";
    open.disabled = false;
  } catch {
    bridge.textContent = "pont absent";
    bridge.className = "bridge ko";
    open.disabled = true;
    showError(
      "Le pont réseau de dsup n'est pas installé sur cette machine.\n" +
        "Dans un terminal : <code>dsup --install-web</code>, puis rouvrez ce bouton.",
    );
  }
}

function target(entry) {
  const base = `${entry.user}@${entry.host}`;
  return entry.port ? `${base}:${entry.port}` : base;
}

async function loadRecent() {
  const { recent: entries = [] } = await chrome.storage.local.get("recent");
  if (entries.length) {
    // Le dernier serveur ouvert préremplit le formulaire : le cas courant
    // est de revenir au même, et il ne reste que le mot de passe à taper.
    const [last] = entries;
    host.value = last.host;
    user.value = last.user;
    port.value = last.port || "";
    password.focus();
  }
  recent.replaceChildren(
    ...entries.map((entry) => {
      const item = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = target(entry);
      button.addEventListener("click", () => {
        host.value = entry.host;
        user.value = entry.user;
        port.value = entry.port || "";
        password.value = "";
        password.focus();
      });
      item.append(button);
      return item;
    }),
  );
  recent.hidden = entries.length < 2;
}

async function remember(entry) {
  const { recent: entries = [] } = await chrome.storage.local.get("recent");
  const others = entries.filter((e) => target(e) !== target(entry));
  // Jamais le mot de passe : seulement de quoi retrouver le serveur.
  const kept = [{ host: entry.host, user: entry.user, port: entry.port }, ...others];
  await chrome.storage.local.set({ recent: kept.slice(0, RECENT_MAX) });
}

function parse() {
  const entry = {
    host: host.value.trim(),
    user: user.value.trim(),
    port: port.value.trim(),
  };
  if (!entry.host || /[\s/@]/.test(entry.host)) return [null, "Hôte invalide."];
  if (!entry.user || /[\s/@:]/.test(entry.user)) return [null, "Utilisateur invalide."];
  if (entry.port && !(Number(entry.port) >= 1 && Number(entry.port) <= 65535)) {
    return [null, "Port invalide."];
  }
  return [entry, ""];
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const [entry, problem] = parse();
  if (!entry) {
    showError(problem);
    return;
  }
  open.disabled = true;
  const token = crypto.randomUUID();
  await chrome.storage.session.set({
    [`launch:${token}`]: { ...entry, password: password.value },
  });
  await remember(entry);
  await chrome.tabs.create({ url: chrome.runtime.getURL(`term.html#${token}`) });
  window.close();
});

loadRecent();
checkBridge();
