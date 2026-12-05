/* Update a list in place from new HTML, touching only what changed.
 *
 * The chat is rebuilt from HTML on every change (a message, a progress
 * step). Writing that HTML with innerHTML threw away every bubble and made
 * the browser load and lay out every picture again: sending six photos made
 * the whole chat flicker dozens of times. Here the new HTML is parsed aside
 * and the page's nodes are brought in line with it: unchanged bubbles stay
 * (their pictures too), a changed one has only its changed attributes and
 * text updated, and only new ones are inserted.
 */

/** The key of a top-level row: its message id, or its "preparing" id. */
function keyOf(node) {
  if (node.nodeType !== Node.ELEMENT_NODE) return null;
  return node.dataset.msgId ? `m:${node.dataset.msgId}`
    : node.dataset.preparing ? `p:${node.dataset.preparing}` : null;
}

function syncAttributes(from, to) {
  for (const { name } of [...from.attributes]) {
    if (!to.hasAttribute(name)) from.removeAttribute(name);
  }
  for (const { name, value } of [...to.attributes]) {
    if (from.getAttribute(name) !== value) from.setAttribute(name, value);
  }
}

/** Make ``from`` look like ``to``; returns the node now in the page. */
function morphNode(from, to) {
  if (from.nodeType !== to.nodeType || from.nodeName !== to.nodeName) {
    from.replaceWith(to);
    return to;
  }
  if (from.nodeType === Node.TEXT_NODE || from.nodeType === Node.COMMENT_NODE) {
    if (from.nodeValue !== to.nodeValue) from.nodeValue = to.nodeValue;
    return from;
  }
  if (from.isEqualNode(to)) return from;
  syncAttributes(from, to);
  morphChildren(from, [...to.childNodes]);
  return from;
}

/** The children of ``parent`` become ``wanted`` (nodes not yet in the page). */
function morphChildren(parent, wanted) {
  const keyed = new Map();
  for (const child of parent.childNodes) {
    const key = keyOf(child);
    if (key) keyed.set(key, child);
  }
  let cursor = parent.firstChild;
  for (const next of wanted) {
    const key = keyOf(next);
    let current = key ? keyed.get(key) : cursor && !keyOf(cursor) ? cursor : null;
    if (current) {
      keyed.delete(key);
      if (current !== cursor) parent.insertBefore(current, cursor);
      current = morphNode(current, next);
      cursor = current.nextSibling;
    } else {
      parent.insertBefore(next, cursor);
    }
  }
  while (cursor) {
    const gone = cursor;
    cursor = cursor.nextSibling;
    gone.remove();
  }
}

/** Bring ``el``'s children in line with ``html``. Returns the elements that
 *  were inserted new (they need their event handlers). */
export function morphHtml(el, html) {
  const fresh = document.createElement("template");
  fresh.innerHTML = html;
  const wanted = [...fresh.content.childNodes].filter(
    (n) => n.nodeType !== Node.TEXT_NODE || n.nodeValue.trim(),
  );
  const before = new Set(el.querySelectorAll("*"));
  morphChildren(el, wanted);
  return [...el.querySelectorAll("*")].filter((n) => !before.has(n));
}
