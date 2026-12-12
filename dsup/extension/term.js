// L'onglet dsup : Linux dans la page (unkernel), dsup dedans, ssh vers le
// serveur choisi.
//
//   1. le pont natif répond-il ? (sinon : dsup --install-web)
//   2. démarrage d'Alpine, sur l'image fournie par dsup --install-web
//   3. première fois seulement : apk add python3, textual, docker-py, ssh
//   4. copie de *ce* dsup dans l'invité : la version de la machine hôte
//   5. python3 -m dsup user@hôte, sur un pty relié à xterm.js
//
// Le mot de passe ne touche jamais le disque de l'invité : ssh le demande à
// SSH_ASKPASS, qui est ici une commande hôte d'unkernel (une fonction de cette
// page), et la réponse part directement sur la sortie de ssh.

import { NetStack, checkSupport, createKernel } from "./vendor/unkernel/web.mjs";
import { Terminal } from "./vendor/xterm/xterm.mjs";
import { FitAddon } from "./vendor/xterm/addon-fit.mjs";
import { WebglAddon } from "./vendor/xterm/addon-webgl.mjs";
import { NativeBridge } from "./bridge.js";
import { installWheel } from "./wheel.js";

// Paquets Alpine de l'invité : tout ce dont dsup a besoin, précompilé pour
// aarch64. Rien ne passe par pip, donc rien ne se compile dans l'émulateur.
const GUEST_PACKAGES = [
  "python3",
  "openssh-client-default",
  "py3-docker-py",
  "py3-paramiko",
  "py3-textual",
];

// L'image Alpine d'unkernel n'active que le dépôt `main` ; textual, docker-py
// et paramiko sont dans `community`. Son adresse est déduite de celle de
// `main` (même miroir, même version), à défaut du miroir officiel.
const INSTALL_SCRIPT = `set -e
r=/etc/apk/repositories
if ! grep -qs '/community/*$' "$r"; then
  c=$(sed -n 's|/main/*$|/community|p' "$r" | head -n 1)
  [ -n "$c" ] || c="https://dl-cdn.alpinelinux.org/alpine/v$(cut -d. -f1,2 /etc/alpine-release)/community"
  echo "$c" >> "$r"
fi
exec apk add --no-cache --no-progress "$@"`;

const ASKPASS = "dsup-askpass";

const $ = (id) => document.getElementById(id);

// --------------------------------------------------------------- terminal

const dark = matchMedia("(prefers-color-scheme: dark)").matches;
const term = new Terminal({
  fontFamily: 'ui-monospace, "SF Mono", Menlo, "DejaVu Sans Mono", monospace',
  fontSize: 13,
  scrollback: 2000,
  // Les symboles de largeur ambiguë (●, ◌, ✖) restent dans leur cellule au
  // lieu de décaler la fin de ligne. Rendu WebGL seulement.
  rescaleOverlappingGlyphs: true,
  // dsup ne peint aucun fond et hérite du thème du terminal : ici, celui du
  // système, clair ou sombre.
  theme: dark
    ? { background: "#1b1e23", foreground: "#e6e8eb", cursor: "#e6e8eb" }
    : { background: "#ffffff", foreground: "#1d2127", cursor: "#1d2127",
        selectionBackground: "#c9d7f0" },
});
const fit = new FitAddon();
term.loadAddon(fit);
term.open($("screen"));
try {
  const webgl = new WebglAddon();
  // Contexte perdu (GPU réinitialisé, onglet en arrière-plan trop longtemps) :
  // xterm repasse de lui-même au rendu DOM.
  webgl.onContextLoss(() => webgl.dispose());
  term.loadAddon(webgl);
} catch (err) {
  console.warn("WebGL indisponible : rendu DOM", err);
}
fit.fit();
new ResizeObserver(() => fit.fit()).observe($("screen"));

// Le programme qui reçoit le clavier : l'installation, puis dsup.
let current = null;
let onIdleKey = null;
term.onData((data) => {
  if (current) current.write(data);
  else onIdleKey?.(data);
});
term.onResize(({ cols, rows }) => current?.resize(cols, rows));

// Molette et trackpad : wheel.js les envoie lui-même à dsup, dans les deux
// sens et au rythme du doigt (xterm.js ne transmet que la verticale, au plus
// un événement par mouvement).
installWheel(term, () => current);

function say(text) {
  term.write(`\x1b[2m${text.replaceAll("\n", "\r\n")}\x1b[0m\r\n`);
}

function status(text, { error = false } = {}) {
  $("status").textContent = text;
  $("status").classList.toggle("ko", error);
}

function fail(text) {
  current = null;
  term.write(`\r\n\x1b[31m${text.replaceAll("\n", "\r\n")}\x1b[0m\r\n`);
  status("arrêté", { error: true });
}

// Relie un pty au terminal ; renvoie sa fin (`{ type, code }`).
function attach(pty) {
  current = pty;
  pty.resize(term.cols, term.rows);
  pty.output
    .pipeTo(new WritableStream({ write: (chunk) => new Promise((ok) => term.write(chunk, ok)) }))
    .catch(() => {});
  return pty.ended.finally(() => {
    if (current === pty) current = null;
  });
}

function waitForEnter() {
  return new Promise((resolve) => {
    onIdleKey = (data) => {
      if (data === "\r") {
        onIdleKey = null;
        resolve();
      }
    };
  });
}

// --------------------------------------------------------------- dialogue

// Une question de ssh, posée dans la page : mot de passe, phrase de passe, ou
// confirmation de la clé d'un hôte inconnu. Renvoie null si l'on annule.
function ask(prompt, { secret = false, confirm = false } = {}) {
  const dialog = $("ask");
  const input = $("ask-input");
  $("ask-text").textContent = prompt.trim();
  input.hidden = confirm;
  input.type = secret ? "password" : "text";
  input.value = "";
  $("ask-ok").textContent = confirm ? "Oui, continuer" : "Valider";
  $("ask-cancel").textContent = confirm ? "Non" : "Annuler";
  dialog.showModal();
  (confirm ? $("ask-ok") : input).focus();
  return new Promise((resolve) => {
    dialog.addEventListener(
      "close",
      () => {
        const ok = dialog.returnValue === "ok";
        term.focus();
        if (confirm) resolve(ok ? "yes" : "no");
        else resolve(ok ? input.value : null);
      },
      { once: true },
    );
  });
}

// SSH_ASKPASS : ssh exécute ce programme, qui est cette fonction. Le mot de
// passe saisi dans le bouton sert une fois ; s'il est refusé, ssh redemande
// et la question s'affiche dans la page.
function askpass(launch) {
  let password = launch.password || "";
  return async ({ args }) => {
    const prompt = args.join(" ");
    if (/\(yes\/no/i.test(prompt)) {
      return `${await ask(prompt, { confirm: true })}\n`;
    }
    if (/password|passphrase|mot de passe/i.test(prompt) && password) {
      const answer = password;
      password = "";
      return `${answer}\n`;
    }
    const secret = /password|passphrase|mot de passe|pin|otp|code/i.test(prompt);
    const answer = await ask(prompt, { secret });
    return answer === null ? 1 : `${answer}\n`;
  };
}

// --------------------------------------------------------------- lancement

// La passerelle de l'invité, que unkernel relie au 127.0.0.1 de la machine
// (hostLoopback) : « localhost » dans l'invité serait l'invité lui-même.
const HOST_LOOPBACK = "10.0.2.2";
const LOCAL_NAMES = new Set(["localhost", "127.0.0.1", "::1", "[::1]"]);

function targetOf(launch) {
  // Un serveur SSH local (VM Vagrant, colima, conteneur sur 127.0.0.1:2222)
  // se joint par la passerelle.
  const host = LOCAL_NAMES.has(launch.host.toLowerCase()) ? HOST_LOOPBACK : launch.host;
  const base = `${launch.user}@${host}`;
  return launch.port ? `${base}:${launch.port}` : base;
}

function labelOf(launch) {
  const base = `${launch.user}@${launch.host}`;
  return launch.port ? `${base}:${launch.port}` : base;
}

// Paramètres du bouton, lus une fois puis effacés de la mémoire de session.
// L'adresse garde l'hôte et l'utilisateur, jamais le mot de passe : recharger
// l'onglet relance dsup, et ssh redemandera le mot de passe dans la page.
async function readLaunch() {
  const hash = location.hash.slice(1);
  const params = new URLSearchParams(hash);
  if (params.has("h")) {
    return { host: params.get("h"), user: params.get("u") || "root", port: params.get("p") || "" };
  }
  if (!hash) return null;
  const key = `launch:${hash}`;
  const stored = await chrome.storage.session.get(key);
  await chrome.storage.session.remove(key);
  const launch = stored[key];
  if (!launch) return null;
  const kept = new URLSearchParams({ h: launch.host, u: launch.user });
  if (launch.port) kept.set("p", launch.port);
  history.replaceState(null, "", `#${kept}`);
  return launch;
}

// Image Alpine en mémoire (4 Mo) : unkernel la lit par plages, ce qu'une URL
// chrome-extension:// ne garantit pas. Un disque mémoire en lecture seule est
// la forme la plus simple de BlockDevice.
async function loadDistro() {
  const response = await fetch("vendor/alpine.erofs");
  if (!response.ok) throw new Error("image Alpine absente : relancez dsup --install-web");
  const bytes = new Uint8Array(await response.arrayBuffer());
  return {
    size: bytes.length,
    readOnly: true,
    read(offset, views) {
      for (const view of views) {
        view.set(bytes.subarray(offset, offset + view.length));
        offset += view.length;
      }
    },
    write() {
      throw new Error("image Alpine en lecture seule");
    },
  };
}

async function loadConfig() {
  const response = await fetch("config.json");
  return response.ok ? response.json() : {};
}

// Le disque de données (IndexedDB) garde les paquets installés, les clés
// d'hôtes connues et ~/.dsup d'une session à l'autre. Un seul onglet peut le
// tenir : les suivants démarrent sur une copie en mémoire.
function withDataDisk(run) {
  if (!navigator.locks) return run("snapshot");
  return navigator.locks.request("dsup-data-disk", { ifAvailable: true }, (lock) =>
    run(lock ? "persistent" : "snapshot"),
  );
}

async function provision(vm) {
  const check = await vm.exec("apk", ["info", "-e", ...GUEST_PACKAGES], { user: "root" });
  const installed = check.stdout.split("\n").filter(Boolean);
  if (check.exitCode !== 0 || installed.length < GUEST_PACKAGES.length) {
    status("installation des paquets…");
    say(
      "Première ouverture : installation de Python, Textual, docker-py et OpenSSH\n" +
        "dans le Linux de cet onglet. Une seule fois : ils sont gardés ensuite.\n",
    );
    const pty = await vm.spawn("sh", ["-c", INSTALL_SCRIPT, "dsup-install", ...GUEST_PACKAGES], {
      user: "root",
      cols: term.cols,
      rows: term.rows,
    });
    const end = await attach(pty);
    if (end.type !== "exit" || end.code !== 0) {
      throw new Error("installation des paquets Alpine impossible (réseau ? voir ci-dessus)");
    }
    await vm.exec("sync", [], { user: "root" });
    await vm.sync();
    term.write("\r\n");
  }

  // Le code de dsup vient de la machine hôte, à chaque ouverture : l'onglet
  // exécute exactement la version installée, même non publiée.
  status("copie de dsup…");
  const response = await fetch("guest/dsup.tar.gz");
  if (!response.ok) throw new Error("archive de dsup absente : relancez dsup --install-web");
  const payload = new Uint8Array(await response.arrayBuffer());
  const copy = await vm.exec(
    "sh",
    [
      "-c",
      "rm -rf /opt/dsup && mkdir -p /opt/dsup && tar -xzf - -C /opt/dsup " +
        "&& python3 -m compileall -q /opt/dsup >/dev/null",
    ],
    { user: "root", input: payload },
  );
  if (copy.exitCode !== 0) throw new Error(`copie de dsup impossible : ${copy.stderr.trim()}`);
}

async function runDsup(vm, target, label) {
  for (;;) {
    status(label);
    term.reset();
    const pty = await vm.spawn("python3", ["-m", "dsup", target], {
      cols: term.cols,
      rows: term.rows,
      env: {
        PYTHONPATH: "/opt/dsup",
        SSH_ASKPASS: `/run/kw/bin/${ASKPASS}`,
        SSH_ASKPASS_REQUIRE: "force",
        DISPLAY: ":0",
        COLORTERM: "truecolor",
        LANG: "C.UTF-8",
      },
    });
    term.focus();
    const end = await attach(pty);
    const how = end.type === "exit" ? `code ${end.code}` : end.type;
    say(`\ndsup s'est arrêté (${how}). Entrée : relancer · fermez l'onglet pour quitter.`);
    status("arrêté");
    await waitForEnter();
  }
}

async function main() {
  const launch = await readLaunch();
  if (!launch) {
    fail("Ouvrez dsup depuis son bouton, dans la barre d'outils de Chrome.");
    return;
  }
  const target = targetOf(launch);
  const label = labelOf(launch);
  document.title = `dsup · ${label}`;
  $("title").textContent = `dsup · ${label}`;

  const support = await checkSupport();
  if (!support.ok) {
    fail(
      "Ce navigateur ne peut pas faire tourner unkernel :\n" +
        support.problems.map((p) => `  · ${p}`).join("\n") +
        "\nChrome 137 ou plus récent est nécessaire.",
    );
    return;
  }

  status("connexion au pont…");
  const bridge = new NativeBridge({
    onDisconnect: (reason) => fail(`Le pont réseau s'est arrêté : ${reason}`),
  });
  let bridgeVersion;
  try {
    bridgeVersion = await bridge.hello();
  } catch (err) {
    fail(
      `Pont réseau injoignable (${err.message}).\n` +
        "Dans un terminal : dsup --install-web, puis rechargez cet onglet.",
    );
    return;
  }
  const config = await loadConfig();
  if (config.dsup_version && config.dsup_version !== bridgeVersion) {
    say(
      `dsup ${bridgeVersion} est installé, mais l'extension vient de dsup ${config.dsup_version} :\n` +
        "relancez dsup --install-web, puis rechargez l'extension dans chrome://extensions.\n",
    );
  }

  await withDataDisk(async (mode) => {
    if (mode === "snapshot") {
      say("Un autre onglet dsup est ouvert : celui-ci travaille sur une copie en mémoire.\n");
    }
    status("démarrage de Linux…");
    const distro = await loadDistro();
    const vm = await createKernel({
      distro,
      disks: [{ kind: "data", template: "bundled", name: "dsup", mode }],
      net: new NetStack({ backend: bridge, hostLoopback: true }),
      commands: { [ASKPASS]: askpass(launch) },
      onProgress: ({ stage }) => status(`démarrage de Linux (${stage})…`),
      log: (message) => console.debug("[unkernel]", message),
    });
    // La console du noyau ne sert qu'au diagnostic : outils de développement.
    const decoder = new TextDecoder();
    vm.onOutput((bytes) => console.debug(decoder.decode(bytes, { stream: true })));
    window.addEventListener("pagehide", () => vm.stop());

    await provision(vm);
    await runDsup(vm, target, label);
  });
}

main().catch((err) => {
  console.error(err);
  fail(err?.message || String(err));
});
