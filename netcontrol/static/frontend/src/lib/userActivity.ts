/**
 * When the user last touched the page.
 *
 * Every API request reports it (api/client.ts), and the server moves the
 * session's last activity to that time, not to the time of the request. A
 * page that refreshes itself with nobody at it then idles out like a page
 * that sends nothing.
 */

const INPUT_EVENTS = ['pointerdown', 'pointermove', 'keydown', 'wheel', 'touchstart'] as const;

// Opening the page is the user's first act.
let lastInputAt = Date.now();

export function noteUserInput(): void {
  lastInputAt = Date.now();
}

/** Whole seconds since the user last touched the page. */
export function secondsSinceUserInput(): number {
  return Math.max(0, Math.floor((Date.now() - lastInputAt) / 1000));
}

/** Record the user's input on `target`; returns the function that stops it. */
export function watchUserInput(target: EventTarget = window): () => void {
  const options = { capture: true, passive: true };
  for (const name of INPUT_EVENTS) target.addEventListener(name, noteUserInput, options);
  return () => {
    for (const name of INPUT_EVENTS) target.removeEventListener(name, noteUserInput, options);
  };
}
