/* Small helpers shared by the explorer, dashboards and data pages. Data apps
 * use the separate, documented client in /sdk.js. */
(function () {
  'use strict';

  // el('a', { href: '/x', onclick: fn }, 'text', child): attributes that are null,
  // undefined or false are left out, true becomes an empty attribute, and
  // children may be nested arrays.
  function el(tag, attrs = {}, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? '' : v);
    }
    n.append(...kids.flat().filter(k => k !== null && k !== undefined && k !== false));
    return n;
  }

  // fetch that returns the JSON body, or throws an Error with the server's message.
  async function request(path, options = {}) {
    const res = await fetch(path, { credentials: 'same-origin', ...options });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body.error || res.statusText);
    return body;
  }

  window.ui = {
    $: id => document.getElementById(id),
    el,
    request,
    get: path => request(path),
    post: (path, body) => request(path, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  };
})();
