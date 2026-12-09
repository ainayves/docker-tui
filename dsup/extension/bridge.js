// Réseau de l'invité unkernel, porté par le pont natif de dsup (dsup/bridge.py).
//
// Un navigateur n'ouvre pas de socket TCP. unkernel accepte n'importe quel
// objet qui expose connect() et lookup() (son interface NetBackend) : celui-ci
// les transmet au pont Python par la messagerie native de Chrome, qui ouvre les
// vraies connexions sur la machine du développeur. Aucun proxy tiers, aucun
// port ouvert : Chrome lance le pont avec l'onglet et l'arrête avec lui.

export const HOST_NAME = "io.github.ainayves.dsup";

// Délai au-delà duquel le pont est réputé absent : il démarre en quelques
// dizaines de millisecondes, une seconde de plus est déjà un échec.
const HELLO_TIMEOUT_MS = 5000;

// --------------------------------------------------------------- base64

function toBase64(bytes) {
  if (typeof bytes.toBase64 === "function") return bytes.toBase64();
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  }
  return btoa(binary);
}

function fromBase64(text) {
  if (typeof Uint8Array.fromBase64 === "function") return Uint8Array.fromBase64(text);
  const binary = atob(text);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

function netError(message, code) {
  const err = new Error(message);
  if (code) err.code = code;
  return err;
}

// --------------------------------------------------------------- connexion

class BridgeConnection {
  #bridge;
  #id;
  #events;
  #buffered = 0;

  constructor(bridge, id, events) {
    this.#bridge = bridge;
    this.#id = id;
    this.#events = events;
  }

  get buffered() {
    return this.#buffered;
  }

  write(data) {
    if (!data.length) return;
    this.#buffered += data.length;
    // La pile de l'invité peut réutiliser son tampon : la copie en base64
    // est faite tout de suite, avant de rendre la main.
    this.#bridge.post({ t: "data", id: this.#id, d: toBase64(data) });
  }

  end() {
    this.#bridge.post({ t: "end", id: this.#id });
  }

  destroy() {
    this.#bridge.forget(this.#id);
    this.#bridge.post({ t: "close", id: this.#id });
  }

  pause() {
    this.#bridge.post({ t: "pause", id: this.#id });
  }

  resume() {
    this.#bridge.post({ t: "resume", id: this.#id });
  }

  // Messages du pont pour cette connexion.
  receive(message) {
    const ev = this.#events;
    switch (message.t) {
      case "connected":
        ev.onConnect();
        break;
      case "data":
        ev.onData(fromBase64(message.d));
        break;
      case "sent":
        this.#buffered = Math.max(0, this.#buffered - message.n);
        ev.onDrain();
        break;
      case "end":
        ev.onEnd();
        break;
      case "closed":
        this.#bridge.forget(this.#id);
        ev.onClose(message.error ? netError(message.error, message.code) : null);
        break;
    }
  }

  // Le canal natif a disparu : la connexion meurt avec lui.
  abort(reason) {
    this.#events.onClose(netError(reason, "ECONNRESET"));
  }
}

// --------------------------------------------------------------- pont

export class NativeBridge {
  #port;
  #nextId = 1;
  #connections = new Map();
  #lookups = new Map();
  #hello = null;
  #closed = false;
  #onDisconnect;

  // onDisconnect(message) : le pont s'est arrêté (dsup désinstallé, crash).
  constructor({ onDisconnect } = {}) {
    this.#onDisconnect = onDisconnect;
    this.#port = chrome.runtime.connectNative(HOST_NAME);
    this.#port.onMessage.addListener((message) => this.#receive(message));
    this.#port.onDisconnect.addListener(() => this.#lost());
  }

  // Vérifie que le pont répond, et renvoie sa version de dsup.
  hello() {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(
        () => reject(new Error("le pont dsup ne répond pas")),
        HELLO_TIMEOUT_MS,
      );
      this.#hello = (message) => {
        clearTimeout(timer);
        if (message instanceof Error) reject(message);
        else resolve(message.version);
      };
      this.post({ t: "hello" });
    });
  }

  post(message) {
    if (this.#closed) return;
    this.#port.postMessage(message);
  }

  forget(id) {
    this.#connections.delete(id);
  }

  // ---- interface NetBackend d'unkernel

  connect({ host, port }, events) {
    const id = this.#nextId++;
    const connection = new BridgeConnection(this, id, events);
    if (this.#closed) {
      queueMicrotask(() => connection.abort("pont dsup fermé"));
      return connection;
    }
    this.#connections.set(id, connection);
    this.post({ t: "connect", id, host, port });
    return connection;
  }

  lookup(name) {
    return new Promise((resolve, reject) => {
      if (this.#closed) {
        reject(netError("pont dsup fermé", "SERVFAIL"));
        return;
      }
      const id = this.#nextId++;
      this.#lookups.set(id, { resolve, reject });
      this.post({ t: "lookup", id, name });
    });
  }

  close() {
    if (this.#closed) return;
    this.#closed = true;
    this.#port.disconnect();
    this.#failAll("pont dsup fermé");
  }

  // ---- interne

  #receive(message) {
    if (message.t === "hello") {
      this.#hello?.(message);
      this.#hello = null;
      return;
    }
    if (message.t === "lookup") {
      const pending = this.#lookups.get(message.id);
      if (!pending) return;
      this.#lookups.delete(message.id);
      if (message.addrs) pending.resolve(message.addrs);
      // unkernel attend { code: "ENOTFOUND" } pour un nom inexistant ; tout
      // le reste devient SERVFAIL pour l'invité.
      else pending.reject(netError(`résolution impossible : ${message.error}`, message.error));
      return;
    }
    this.#connections.get(message.id)?.receive(message);
  }

  #lost() {
    if (this.#closed) return;
    this.#closed = true;
    const reason =
      chrome.runtime.lastError?.message || "le pont dsup s'est arrêté";
    this.#hello?.(new Error(reason));
    this.#hello = null;
    this.#failAll(reason);
    this.#onDisconnect?.(reason);
  }

  #failAll(reason) {
    for (const connection of this.#connections.values()) connection.abort(reason);
    this.#connections.clear();
    for (const { reject } of this.#lookups.values()) reject(netError(reason, "SERVFAIL"));
    this.#lookups.clear();
  }
}
