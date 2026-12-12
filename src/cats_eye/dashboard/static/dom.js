// The small DOM helpers every page script shares. Elements get their text as text, never as HTML.

// A new element, with its class and its text (set as text, never read as HTML).
export function make(tag, className = "", text = null) {
  const made = document.createElement(tag);
  if (className) made.className = className;
  if (text !== null) made.textContent = text;
  return made;
}

// Draws `value` with `drawer` unless it is what was drawn last under `name` in `drawn` (an object
// the caller keeps). A drawer that gives false drew nothing: it is tried again next time.
export function part(drawn, name, value, drawer) {
  const text = JSON.stringify(value);
  if (drawn[name] === text) return;
  if (drawer(value) !== false) drawn[name] = text;
}
