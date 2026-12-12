// Molette et trackpad, pour dsup.
//
// Quand un programme suit la souris, xterm.js lui transmet la molette à sa
// façon, mal adaptée au trackpad :
// - seulement la verticale (deltaY) : un glisser latéral à deux doigts, ou
//   la molette tenue avec Shift, n'arrive jamais au programme ;
// - au plus un événement par mouvement reçu du navigateur, quelle qu'en soit
//   l'ampleur : un lancer rapide avance aussi peu qu'un glisser lent ;
// - les petits mouvements atténués (×0,3).
// Ce module traduit lui-même la molette en événements souris SGR et les
// écrit sur le pty de dsup, comme le reste du clavier et de la souris : un
// événement par pas de dsup parcouru sous le doigt, dans les deux sens, de
// sorte que le texte suit le doigt.
//
// sideSteps, upDownSteps et sgrWheel sont purs : tests/test_web.py les fait
// tourner sous node.

// Pas de dsup pour un événement molette (WHEEL_COLUMNS et WHEEL_ROWS dans
// dsup/widgets/log_view.py) : un événement tous les COLUMNS_PER_EVENT
// cellules de glisser latéral, tous les ROWS_PER_EVENT lignes de vertical.
export const COLUMNS_PER_EVENT = 4;
export const ROWS_PER_EVENT = 3;

// Garde-fou d'un lancer très rapide : au-delà, dsup a de toute façon atteint
// le bord.
const MAX_EVENTS = 32;

// deltaMode : 0 pixels (trackpad), 1 lignes (molette crantée), 2 pages.
function pixels(delta, deltaMode, cell, cells) {
  return delta * (deltaMode === 1 ? cell : deltaMode === 2 ? cell * cells : 1);
}

// Pas entiers parcourus, et reste en pixels pour le mouvement suivant.
function count(distance, step, rest) {
  // Changement de sens : le reste de l'autre sens retarderait la réponse.
  if (rest !== 0 && Math.sign(rest) !== Math.sign(distance)) rest = 0;
  const total = rest + distance;
  const steps = Math.trunc(total / step);
  const bounded = Math.max(-MAX_EVENTS, Math.min(MAX_EVENTS, steps));
  return { steps: bounded, rest: bounded === steps ? total - steps * step : 0 };
}

/**
 * Part horizontale d'un WheelEvent, en événements molette pour dsup.
 *
 * @param {{deltaX: number, deltaY: number, deltaMode: number, shiftKey: boolean}} event
 * @param {number} cellWidth  largeur d'une cellule, en pixels CSS
 * @param {number} columns    largeur du terminal, en cellules
 * @param {number} rest       pixels restés en reste au précédent appel
 * @returns {{steps: number, rest: number} | null}
 *   null si le geste est vertical (voir upDownSteps) ; sinon le nombre
 *   d'événements, positif vers la droite, et le nouveau reste.
 */
export function sideSteps(event, cellWidth, columns, rest) {
  let dx = event.deltaX;
  let dy = event.deltaY;
  // Shift + molette verticale : de côté, comme dans la plupart des logiciels.
  // (Avec une souris, macOS fait déjà l'échange et l'événement arrive en deltaX.)
  if (event.shiftKey && dx === 0) {
    [dx, dy] = [dy, 0];
  }
  if (Math.abs(dx) <= Math.abs(dy)) return null;
  return count(pixels(dx, event.deltaMode, cellWidth, columns), COLUMNS_PER_EVENT * cellWidth, rest);
}

/**
 * Part verticale d'un WheelEvent (celui que sideSteps a laissé), en
 * événements molette pour dsup : positif vers le bas.
 *
 * @param {{deltaY: number, deltaMode: number}} event
 * @param {number} cellHeight  hauteur d'une cellule, en pixels CSS
 * @param {number} rows        hauteur du terminal, en cellules
 * @param {number} rest        pixels restés en reste au précédent appel
 * @returns {{steps: number, rest: number}}
 */
export function upDownSteps(event, cellHeight, rows, rest) {
  return count(pixels(event.deltaY, event.deltaMode, cellHeight, rows), ROWS_PER_EVENT * cellHeight, rest);
}

/**
 * Événements molette au format souris SGR, celui que Textual active (1006) :
 * boutons 64/65 en haut/bas, 66/67 à gauche/droite ; colonne et ligne de la
 * cellule sous le pointeur, comptées à partir de 1, pour que l'événement
 * aille au panneau survolé.
 *
 * @param {"x" | "y"} axis
 * @param {number} steps  positif vers la droite (x) ou le bas (y)
 */
export function sgrWheel(axis, steps, col, row) {
  const button = (axis === "x" ? 66 : 64) + (steps > 0 ? 1 : 0);
  return `\x1b[<${button};${col};${row}M`.repeat(Math.abs(steps));
}

/**
 * Branche la molette sur un terminal xterm.js.
 *
 * Seulement quand le programme suit la souris, comme dsup ; le reste du
 * temps (l'invite du shell, avec son historique), xterm.js garde la main.
 *
 * @param {import("./vendor/xterm/xterm.mjs").Terminal} term
 * @param {() => ({write: (data: string) => void} | null)} program
 *   le pty du programme au premier plan, ou null s'il n'y en a pas
 */
export function installWheel(term, program) {
  const rest = { x: 0, y: 0 };
  term.attachCustomWheelEventHandler((event) => {
    const pty = program();
    if (!pty || term.modes.mouseTrackingMode === "none") return true;
    const screen = term.element?.querySelector(".xterm-screen");
    if (!screen) return true;
    const box = screen.getBoundingClientRect();
    const cellWidth = box.width / term.cols;
    const cellHeight = box.height / term.rows;
    // Sans cela, Chrome sur Mac prend le glisser latéral pour « page
    // précédente ».
    event.preventDefault();
    let axis = "x";
    let moved = sideSteps(event, cellWidth, term.cols, rest.x);
    if (moved === null) {
      axis = "y";
      moved = upDownSteps(event, cellHeight, term.rows, rest.y);
    }
    // Le reste de l'autre axe ne vaut plus : le geste a changé de direction.
    rest.x = axis === "x" ? moved.rest : 0;
    rest.y = axis === "y" ? moved.rest : 0;
    if (moved.steps !== 0) {
      const col = Math.floor((event.clientX - box.left) / cellWidth) + 1;
      const row = Math.floor((event.clientY - box.top) / cellHeight) + 1;
      pty.write(
        sgrWheel(
          axis,
          moved.steps,
          Math.min(term.cols, Math.max(1, col)),
          Math.min(term.rows, Math.max(1, row)),
        ),
      );
    }
    return false; // xterm.js n'envoie rien de son côté
  });
}
