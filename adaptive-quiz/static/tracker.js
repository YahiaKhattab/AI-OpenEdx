/*
 * Open edX behavior tracker — patched.
 *
 * Changes vs. previous version:
 *   1. Username is now resolved with a priority chain that includes the
 *      Open edX REST endpoint /api/user/v1/me (authoritative — works on
 *      legacy LMS pages, MFE pages, and even right after registration).
 *   2. edx-user-info cookie is parsed correctly (the previous regex
 *      missed it because the cookie value is URL-encoded JSON).
 *   3. Button selector broadened to cover <select>, <summary>, label.btn,
 *      and any element opted-in via data-track="click".
 *   4. Cross-origin / MFE friendly: API calls are made against the LMS
 *      origin (stripping the "apps." subdomain when present).
 *   5. postMessage listener — XBlock iframes can forward a tracking event
 *      by posting { __edxTracker: true, button: "...", action: "clicked" }.
 *   6. Session promotion: anonymous → real user keeps the same session_id.
 *   7. IP-safe cookie domain: when the LMS is hosted on a bare IP, the
 *      session cookie is set without a domain= attribute so the browser
 *      actually keeps it.
 *
 * Session rules:
 *   - new tab          → new session (sessionStorage is per-tab)
 *   - different real user → new session
 *   - anonymous → real → SAME session, user gets promoted
 *   - 30 min idle      → new session
 */
(function () {
  if (window.__edxTrackerLoaded) return;
  window.__edxTrackerLoaded = true;

  // ---- config ---------------------------------------------------------
  var BACKEND_URL = (function () {
    try {
      var s = document.currentScript && document.currentScript.src;
      if (s) return new URL(s).origin + '/api/analytics/events';
    } catch (e) {}
    return 'http://localhost:8100/api/analytics/events';
  })();
  var FLUSH_INTERVAL_MS    = 5000;
  var HOVER_MIN_DWELL_MS   = 500;
  var IDLE_TIMEOUT_MS      = 30 * 60 * 1000;
  var SESSION_KEY          = 'edx_tracker_session_v2';
  var BUFFER_SIZE_LIMIT    = 50;
  var API_REFRESH_MS       = 30000;

  var BUTTON_SELECTOR =
    'button, a, [role="button"], [role="menuitem"], [role="tab"], [role="link"], ' +
    'input[type="submit"], input[type="button"], input[type="reset"], ' +
    'select, summary, label.btn, [data-track="click"]';

  // ---- helpers --------------------------------------------------------
  function lmsOrigin() {
    var host = location.hostname;
    if (host.indexOf('apps.') === 0) host = host.substring(5);
    var port = location.port ? (':' + location.port) : '';
    return location.protocol + '//' + host + (port && host === location.hostname ? port : '');
  }

  function parseEdxUserInfo() {
    try {
      var m = (document.cookie || '').match(/edx-user-info=([^;]+)/);
      if (!m) return null;
      var raw = decodeURIComponent(m[1])
        .replace(/\\054/g, ',').replace(/^"|"$/g, '').replace(/\\"/g, '"');
      var obj = JSON.parse(raw);
      return (obj && obj.username && obj.username !== 'null') ? obj.username : null;
    } catch (e) { return null; }
  }

  function readUsernameFromForm() {
    var selectors = [
      'input[name="username"]',
      'input[id="username"]',
      'input[id="field-username"]',
      'input[id="register-username"]',
      'input[id="registration-username"]',
      'input[id="reg-username"]',
      'input[autocomplete="username"]',
      'input[autocomplete="new-username"]',
      'input[name="username_or_email"]',
      'input[placeholder*="sername" i]'
    ];
    for (var i = 0; i < selectors.length; i++) {
      try {
        var el = document.querySelector(selectors[i]);
        if (el && el.value) {
          var v = el.value.trim();
          if (v && v !== 'null') return v;
        }
      } catch (e) {}
    }
    return null;
  }

  // ---- async user fetch -----------------------------------------------
  var cachedApiUser = null;
  var lastApiFetch  = 0;
  var apiInFlight   = false;

  function fetchApiUser() {
    var now = Date.now();
    if (apiInFlight || (now - lastApiFetch) < API_REFRESH_MS) return;
    apiInFlight = true;
    lastApiFetch = now;
    try {
      fetch(lmsOrigin() + '/api/user/v1/me', { credentials: 'include' })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) {
          if (data && data.username && data.username !== 'anonymous') {
            var changed = cachedApiUser !== data.username;
            cachedApiUser = data.username;
            if (changed) retagBufferedEvents(data.username);
          }
        })
        .catch(function () {})
        .finally(function () { apiInFlight = false; });
    } catch (e) { apiInFlight = false; }
  }

  function readUsername() {
    if (window.OPENEDX_USERNAME && window.OPENEDX_USERNAME !== 'anonymous')
      return window.OPENEDX_USERNAME;
    try {
      if (window.parent && window.parent !== window &&
          window.parent.OPENEDX_USERNAME &&
          window.parent.OPENEDX_USERNAME !== 'anonymous')
        return window.parent.OPENEDX_USERNAME;
    } catch (e) {}
    var cookieUser = parseEdxUserInfo();
    if (cookieUser) return cookieUser;
    if (cachedApiUser) return cachedApiUser;
    var formUser = readUsernameFromForm();
    if (formUser) return formUser;
    fetchApiUser();
    return 'anonymous';
  }

  // ---- session helpers ------------------------------------------------
  function newId() {
    return (window.crypto && crypto.randomUUID)
      ? crypto.randomUUID()
      : 'sess-' + Date.now() + '-' + Math.random().toString(36).slice(2);
  }

  function isIpHost() {
    return /^\d{1,3}(\.\d{1,3}){3}$/.test(location.hostname);
  }

  function parentDomain() {
    if (isIpHost()) return null;
    var parts = location.hostname.split('.');
    if (parts.length <= 2) return location.hostname;
    return '.' + parts.slice(-3).join('.');
  }

  function readSessionCookie() {
    try {
      var m = (document.cookie || '').match(new RegExp(SESSION_KEY + '=([^;]+)'));
      return m ? JSON.parse(decodeURIComponent(m[1])) : null;
    } catch (e) { return null; }
  }
  function writeSessionCookie(data) {
    var domain = parentDomain();
    var domainAttr = domain ? ('; domain=' + domain) : '';
    document.cookie = SESSION_KEY + '=' + encodeURIComponent(JSON.stringify(data)) +
      '; path=/' + domainAttr + '; SameSite=Lax';
  }

  function getActiveSession(currentUser) {
    var now = Date.now();
    var data = readSessionCookie();
    var withinIdle = data && (now - (data.last || 0)) <= IDLE_TIMEOUT_MS;

    // Anonymous → real user: keep same session_id.
    if (data && withinIdle && data.user === 'anonymous' && currentUser !== 'anonymous') {
      data.user = currentUser;
      data.last = now;
      writeSessionCookie(data);
      retagBufferedEvents(currentUser);
      return data;
    }

    var sameUser = data && data.user === currentUser;
    if (data && sameUser && withinIdle) {
      data.last = now;
      writeSessionCookie(data);
      return data;
    }
    var fresh = { id: newId(), user: currentUser, last: now };
    writeSessionCookie(fresh);
    return fresh;
  }

  // ---- label extraction -----------------------------------------------
  function clean(s) { return String(s || '').replace(/\s+/g, ' ').trim().slice(0, 100); }

  function visibleText(el) {
    var parts = [], children = el.childNodes;
    for (var i = 0; i < children.length; i++) {
      var node = children[i];
      if (node.nodeType === 3) parts.push(node.textContent);
      else if (node.nodeType === 1) {
        if (node.matches && node.matches('svg, i, .icon, .sr-only, .visually-hidden, [aria-hidden="true"]')) continue;
        parts.push(node.innerText || node.textContent || '');
      }
    }
    return clean(parts.join(' '));
  }

  function buttonLabelFor(el) {
    if (!el) return '(unlabeled)';
    if (el.dataset && el.dataset.trackLabel) return clean(el.dataset.trackLabel);
    if (el.dataset && el.dataset.action) return 'action:' + el.dataset.action;
    var aria = el.getAttribute('aria-label');
    if (aria) return clean(aria);
    if (el.value && (el.tagName === 'INPUT' || el.tagName === 'BUTTON')) {
      var v = clean(el.value); if (v) return v;
    }
    if (el.id && !/^(react-|mui-|css-|chakra-|radix-|headlessui-|undefined)/.test(el.id)) return '#' + el.id;
    var text = visibleText(el);
    if (text) return text;
    var cls = (el.className && typeof el.className === 'string')
      ? el.className.split(/\s+/).filter(Boolean)[0] : '';
    return cls ? el.tagName.toLowerCase() + '.' + cls : '(unlabeled)';
  }

  // ---- buffer + record ------------------------------------------------
  var buffer = [];

  function retagBufferedEvents(realUser) {
    for (var i = 0; i < buffer.length; i++) {
      if (buffer[i].username === 'anonymous') buffer[i].username = realUser;
    }
  }

  function record(buttonLabel, action) {
    if (!buttonLabel) buttonLabel = '(unlabeled)';
    var user = readUsername();
    var sess = getActiveSession(user);
    buffer.push({
      username:   user,
      session_id: sess.id,
      timestamp:  new Date().toISOString(),
      button:     buttonLabel,
      action:     action
    });
    if (buffer.length >= BUFFER_SIZE_LIMIT) flush();
  }

  // ---- click capture --------------------------------------------------
  var hoverTarget  = null;
  var hoverStart   = 0;
  var hoverClicked = false;

  document.addEventListener('click', function (e) {
    var btn = e.target.closest && e.target.closest(BUTTON_SELECTOR);
    if (!btn) return;
    record(buttonLabelFor(btn), 'clicked');
    if (btn === hoverTarget) hoverClicked = true;
  }, true);

  document.addEventListener('mouseover', function (e) {
    var btn = e.target.closest && e.target.closest(BUTTON_SELECTOR);
    if (!btn) return;
    if (e.relatedTarget && btn.contains(e.relatedTarget)) return;
    hoverTarget  = btn;
    hoverStart   = Date.now();
    hoverClicked = false;
  }, true);

  document.addEventListener('mouseout', function (e) {
    var btn = e.target.closest && e.target.closest(BUTTON_SELECTOR);
    if (!btn || btn !== hoverTarget) return;
    if (e.relatedTarget && btn.contains(e.relatedTarget)) return;
    var dwell = Date.now() - hoverStart;
    if (dwell >= HOVER_MIN_DWELL_MS && !hoverClicked) {
      record(buttonLabelFor(btn), 'hovered');
    }
    hoverTarget = null;
    hoverStart = 0;
    hoverClicked = false;
  }, true);

  // ---- accept forwarded XBlock-iframe events --------------------------
  window.addEventListener('message', function (ev) {
    var d = ev && ev.data;
    if (!d || d.__edxTracker !== true) return;
    var action = d.action === 'hovered' ? 'hovered' : 'clicked';
    record(clean(d.button) || '(unlabeled)', action);
  });

  // ---- flush ----------------------------------------------------------
  function flush() {
    if (buffer.length === 0) return;
    var payload = JSON.stringify({ events: buffer.splice(0) });
    if (navigator.sendBeacon) {
      navigator.sendBeacon(BACKEND_URL, new Blob([payload], { type: 'application/json' }));
    } else {
      fetch(BACKEND_URL, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: payload, keepalive: true
      }).catch(function () {});
    }
  }

  fetchApiUser();
  setInterval(function () { flush(); fetchApiUser(); }, FLUSH_INTERVAL_MS);
  window.addEventListener('beforeunload', flush);
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) flush();
    else fetchApiUser();
  });
})();