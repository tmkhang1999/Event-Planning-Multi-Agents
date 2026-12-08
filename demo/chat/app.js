/*
 * PlanZ chat options test page.
 *
 * Mock and live go through the same fetch-shaped call, so what is tested here is the
 * code the real server will meet. Nothing is stored: every setting lives in the form
 * fields and is gone on reload.
 */
(function () {
  'use strict';

  var REQUEST_TIMEOUT_MS = 120000; // a model answer can be slow; past this the user gets a visible timeout instead of an endless spinner
  var DIGIT_GUARD_MS = 400;        // a digit pressed just as options appear was meant for something else
  var STEP_PAUSE_MS = 700;         // scripted examples pause so each step can be seen
  var MAX_NESTING = 40;            // the HTML allowlist stops here instead of recursing through hostile nesting
  var FONT_URL = 'https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@400;500;600;700&display=swap';
  var SVG_NS = 'http://www.w3.org/2000/svg';
  var KNOWN_TYPES = ['person', 'task', 'expense', 'category', 'milestone', 'reading', 'role'];

  // ---- page strings (the answers themselves come from the server in the user's language)

  var STR = {
    en: {
      skip: 'Skip to the message box',
      tag: 'Chat options test',
      langLabel: 'Page language',
      settings: 'Settings',
      closeSettings: 'Close settings',
      assistant: 'AI Assistant',
      statusMock: 'Mock data in this browser',
      statusLive: 'Live API: {base}',
      newChat: 'New conversation',
      threadLabel: 'Conversation',
      composerLabel: 'Message about tasks, people, budget or expenses',
      placeholder: 'Ask about this event',
      placeholderOptions: 'Or type your answer',
      send: 'Send',
      examples: 'Examples',
      keysHint: 'Enter sends, Shift+Enter adds a line',
      greetingMock: 'Hi! I am the PlanZ assistant. Mock mode is on, so I answer from a made-up event: {event}.',
      greetingLive: 'Hi! I am the PlanZ assistant. Mock mode is off: your messages go to {url}.',
      tryExample: 'Try a scripted example',
      thinking: 'The assistant is thinking',
      other: 'Other...',
      optionsLabel: 'Options',
      optionsHint: 'Press {range} to pick, or type your own answer.',
      picked: '(picked)',
      type_person: 'Person',
      type_task: 'Task',
      type_expense: 'Expense',
      type_category: 'Category',
      type_milestone: 'Milestone',
      type_reading: 'Reading',
      type_role: 'Role',
      raw: 'raw',
      rawRequest: 'Request',
      rawResponse: 'Response',
      rawNoResponse: '(no response)',
      rawEmptyBody: '(empty body)',
      sendAgain: 'Send this request again',
      sentAgain: 'sent again',
      emptyAnswer: '(the answer was empty)',
      optionsIgnored: 'The options in this answer were ignored: {reason}',
      conflict: 'That choice is no longer open: it expired or was already used.',
      askAgain: 'Ask again',
      noDetail: '(the server sent no detail)',
      retry: 'Try again',
      openSettings: 'Open settings',
      retryAfterSeconds: 'Retry after {seconds} s',
      retryAfterRaw: 'Retry-After: {value}',
      err401: '401 - Missing or wrong key or token',
      err403: '403 - Not allowed for this project',
      err422: '422 - The server rejected the request',
      err429: '429 - Too many requests',
      err500: '500 - Server error',
      err503: '503 - The model is not available',
      err504: '504 - The model took too long',
      errOther: 'Unexpected answer from the server (HTTP {status})',
      errBadBody: 'HTTP 200, but the body is not the JSON this page expects',
      errNetwork: 'Could not reach the server',
      errPage: 'The answer arrived, but this page failed to draw it',
      errTimeout: 'No answer after {seconds} seconds',
      hint401: 'Check the auth header and the key or token in Settings.',
      hint403: 'Check project_id and user_id in Settings, or use a key that may read this project.',
      hint422: 'Open "raw" to compare the request with what the server expects.',
      hint429: 'Wait, then try again.',
      hint500: 'Look at the server log; the browser is not told why.',
      hintModel: 'This is usually temporary. Try again in a moment.',
      hintNetwork: 'Check the base URL, that the server is running, and that it allows this page as an origin (CORS). The browser does not say which of these failed.',
      notSent: 'Not sent',
      problemUserId: 'user_id must be a whole number. Fix it in Settings.',
      problemProjectId: 'project_id is empty. Fill it in under Settings.',
      problemBase: 'The API base URL is not a valid http or https address. Fix it in Settings.',
      problemMock: 'mock.js did not load, so Mock mode cannot answer. Check that the file sits next to index.html.',
      settingsNote: 'Nothing on this page is saved. Reloading resets every field.',
      mockLabel: 'Mock backend',
      mockHelp: 'On: answers come from mock.js inside this browser, no server needed. Off: requests go to the API below.',
      baseLabel: 'API base URL',
      baseHelp: 'The page posts to this address plus /chat. Not used while Mock is on.',
      authTypeLabel: 'Auth header',
      authLabel: 'Key or token',
      authHelp: 'Kept in memory only: never written to localStorage, cookies or the URL. Reloading the page clears it. It is masked in the raw view.',
      show: 'Show',
      hide: 'Hide',
      userIdError: 'user_id must be a whole number.',
      convNone: 'none yet: null is sent on the first turn'
    },
    vi: {
      skip: 'Chuy\u1ec3n t\u1edbi \u00f4 nh\u1eadp tin nh\u1eafn',
      tag: 'Th\u1eed t\u00ednh n\u0103ng l\u1ef1a ch\u1ecdn',
      langLabel: 'Ng\u00f4n ng\u1eef c\u1ee7a trang',
      settings: 'C\u00e0i \u0111\u1eb7t',
      closeSettings: '\u0110\u00f3ng c\u00e0i \u0111\u1eb7t',
      assistant: 'Tr\u1ee3 l\u00fd AI',
      statusMock: 'D\u1eef li\u1ec7u gi\u1ea3 l\u1eadp trong tr\u00ecnh duy\u1ec7t',
      statusLive: 'API th\u1eadt: {base}',
      newChat: 'Cu\u1ed9c tr\u00f2 chuy\u1ec7n m\u1edbi',
      threadLabel: 'Cu\u1ed9c tr\u00f2 chuy\u1ec7n',
      composerLabel: 'Tin nh\u1eafn v\u1ec1 c\u00f4ng vi\u1ec7c, nh\u00e2n s\u1ef1, ng\u00e2n s\u00e1ch ho\u1eb7c chi ph\u00ed',
      placeholder: 'H\u1ecfi v\u1ec1 s\u1ef1 ki\u1ec7n n\u00e0y',
      placeholderOptions: 'Ho\u1eb7c nh\u1eadp c\u00e2u tr\u1ea3 l\u1eddi',
      send: 'G\u1eedi',
      examples: 'V\u00ed d\u1ee5',
      keysHint: 'Enter \u0111\u1ec3 g\u1eedi, Shift+Enter \u0111\u1ec3 xu\u1ed1ng d\u00f2ng',
      greetingMock: 'Xin ch\u00e0o! T\u00f4i l\u00e0 tr\u1ee3 l\u00fd PlanZ. Ch\u1ebf \u0111\u1ed9 gi\u1ea3 l\u1eadp \u0111ang b\u1eadt, n\u00ean t\u00f4i tr\u1ea3 l\u1eddi t\u1eeb m\u1ed9t s\u1ef1 ki\u1ec7n kh\u00f4ng c\u00f3 th\u1eadt: {event}.',
      greetingLive: 'Xin ch\u00e0o! T\u00f4i l\u00e0 tr\u1ee3 l\u00fd PlanZ. Ch\u1ebf \u0111\u1ed9 gi\u1ea3 l\u1eadp \u0111ang t\u1eaft: tin nh\u1eafn c\u1ee7a b\u1ea1n \u0111\u01b0\u1ee3c g\u1eedi t\u1edbi {url}.',
      tryExample: 'Th\u1eed m\u1ed9t v\u00ed d\u1ee5 c\u00f3 s\u1eb5n',
      thinking: 'Tr\u1ee3 l\u00fd \u0111ang suy ngh\u0129',
      other: 'Kh\u00e1c...',
      optionsLabel: 'C\u00e1c l\u1ef1a ch\u1ecdn',
      optionsHint: 'Nh\u1ea5n {range} \u0111\u1ec3 ch\u1ecdn, ho\u1eb7c nh\u1eadp c\u00e2u tr\u1ea3 l\u1eddi c\u1ee7a b\u1ea1n.',
      picked: '(\u0111\u00e3 ch\u1ecdn)',
      type_person: 'Ng\u01b0\u1eddi',
      type_task: 'C\u00f4ng vi\u1ec7c',
      type_expense: 'Chi ph\u00ed',
      type_category: 'H\u1ea1ng m\u1ee5c',
      type_milestone: 'C\u1ed9t m\u1ed1c',
      type_reading: 'C\u00e1ch hi\u1ec3u',
      type_role: 'Vai tr\u00f2',
      raw: 'raw',
      rawRequest: 'Y\u00eau c\u1ea7u',
      rawResponse: 'Ph\u1ea3n h\u1ed3i',
      rawNoResponse: '(kh\u00f4ng c\u00f3 ph\u1ea3n h\u1ed3i)',
      rawEmptyBody: '(n\u1ed9i dung tr\u1ed1ng)',
      sendAgain: 'G\u1eedi l\u1ea1i y\u00eau c\u1ea7u n\u00e0y',
      sentAgain: 'g\u1eedi l\u1ea1i',
      emptyAnswer: '(c\u00e2u tr\u1ea3 l\u1eddi tr\u1ed1ng)',
      optionsIgnored: 'C\u00e1c l\u1ef1a ch\u1ecdn trong c\u00e2u tr\u1ea3 l\u1eddi n\u00e0y \u0111\u00e3 b\u1ecb b\u1ecf qua: {reason}',
      conflict: 'L\u1ef1a ch\u1ecdn n\u00e0y kh\u00f4ng c\u00f2n hi\u1ec7u l\u1ef1c: \u0111\u00e3 h\u1ebft h\u1ea1n ho\u1eb7c \u0111\u00e3 \u0111\u01b0\u1ee3c d\u00f9ng.',
      askAgain: 'H\u1ecfi l\u1ea1i',
      noDetail: '(m\u00e1y ch\u1ee7 kh\u00f4ng g\u1eedi chi ti\u1ebft)',
      retry: 'Th\u1eed l\u1ea1i',
      openSettings: 'M\u1edf c\u00e0i \u0111\u1eb7t',
      retryAfterSeconds: 'Th\u1eed l\u1ea1i sau {seconds} gi\u00e2y',
      retryAfterRaw: 'Retry-After: {value}',
      err401: '401 - Thi\u1ebfu ho\u1eb7c sai kh\u00f3a, token',
      err403: '403 - Kh\u00f4ng c\u00f3 quy\u1ec1n v\u1edbi d\u1ef1 \u00e1n n\u00e0y',
      err422: '422 - M\u00e1y ch\u1ee7 t\u1eeb ch\u1ed1i y\u00eau c\u1ea7u',
      err429: '429 - Qu\u00e1 nhi\u1ec1u y\u00eau c\u1ea7u',
      err500: '500 - L\u1ed7i m\u00e1y ch\u1ee7',
      err503: '503 - M\u00f4 h\u00ecnh hi\u1ec7n kh\u00f4ng s\u1eb5n s\u00e0ng',
      err504: '504 - M\u00f4 h\u00ecnh ph\u1ea3n h\u1ed3i qu\u00e1 l\u00e2u',
      errOther: 'Ph\u1ea3n h\u1ed3i kh\u00f4ng mong \u0111\u1ee3i t\u1eeb m\u00e1y ch\u1ee7 (HTTP {status})',
      errBadBody: 'HTTP 200, nh\u01b0ng n\u1ed9i dung kh\u00f4ng ph\u1ea3i JSON m\u00e0 trang n\u00e0y c\u1ea7n',
      errNetwork: 'Kh\u00f4ng k\u1ebft n\u1ed1i \u0111\u01b0\u1ee3c t\u1edbi m\u00e1y ch\u1ee7',
      errPage: 'C\u00e2u tr\u1ea3 l\u1eddi \u0111\u00e3 v\u1ec1, nh\u01b0ng trang n\u00e0y kh\u00f4ng hi\u1ec3n th\u1ecb \u0111\u01b0\u1ee3c',
      errTimeout: 'Kh\u00f4ng c\u00f3 ph\u1ea3n h\u1ed3i sau {seconds} gi\u00e2y',
      hint401: 'Ki\u1ec3m tra lo\u1ea1i header v\u00e0 kh\u00f3a ho\u1eb7c token trong C\u00e0i \u0111\u1eb7t.',
      hint403: 'Ki\u1ec3m tra project_id v\u00e0 user_id trong C\u00e0i \u0111\u1eb7t, ho\u1eb7c d\u00f9ng kh\u00f3a c\u00f3 quy\u1ec1n \u0111\u1ecdc d\u1ef1 \u00e1n n\u00e0y.',
      hint422: 'M\u1edf "raw" \u0111\u1ec3 so s\u00e1nh y\u00eau c\u1ea7u v\u1edbi nh\u1eefng g\u00ec m\u00e1y ch\u1ee7 c\u1ea7n.',
      hint429: 'Ch\u1edd m\u1ed9t l\u00fac r\u1ed3i th\u1eed l\u1ea1i.',
      hint500: 'Xem log c\u1ee7a m\u00e1y ch\u1ee7; tr\u00ecnh duy\u1ec7t kh\u00f4ng \u0111\u01b0\u1ee3c cho bi\u1ebft l\u00fd do.',
      hintModel: 'Th\u01b0\u1eddng ch\u1ec9 l\u00e0 t\u1ea1m th\u1eddi. H\u00e3y th\u1eed l\u1ea1i sau gi\u00e2y l\u00e1t.',
      hintNetwork: 'Ki\u1ec3m tra URL g\u1ed1c, m\u00e1y ch\u1ee7 c\u00f3 \u0111ang ch\u1ea1y kh\u00f4ng, v\u00e0 m\u00e1y ch\u1ee7 c\u00f3 cho ph\u00e9p trang n\u00e0y g\u1ecdi t\u1edbi kh\u00f4ng (CORS). Tr\u00ecnh duy\u1ec7t kh\u00f4ng cho bi\u1ebft l\u1ed7i n\u1eb1m \u1edf \u0111\u00e2u.',
      notSent: 'Ch\u01b0a g\u1eedi',
      problemUserId: 'user_id ph\u1ea3i l\u00e0 s\u1ed1 nguy\u00ean. H\u00e3y s\u1eeda trong C\u00e0i \u0111\u1eb7t.',
      problemProjectId: 'project_id \u0111ang tr\u1ed1ng. H\u00e3y \u0111i\u1ec1n trong C\u00e0i \u0111\u1eb7t.',
      problemBase: 'URL g\u1ed1c c\u1ee7a API kh\u00f4ng ph\u1ea3i \u0111\u1ecba ch\u1ec9 http ho\u1eb7c https h\u1ee3p l\u1ec7. H\u00e3y s\u1eeda trong C\u00e0i \u0111\u1eb7t.',
      problemMock: 'mock.js ch\u01b0a \u0111\u01b0\u1ee3c t\u1ea3i n\u00ean ch\u1ebf \u0111\u1ed9 gi\u1ea3 l\u1eadp kh\u00f4ng tr\u1ea3 l\u1eddi \u0111\u01b0\u1ee3c. Ki\u1ec3m tra xem t\u1ec7p c\u00f3 n\u1eb1m c\u1ea1nh index.html kh\u00f4ng.',
      settingsNote: 'Trang n\u00e0y kh\u00f4ng l\u01b0u g\u00ec c\u1ea3. T\u1ea3i l\u1ea1i trang s\u1ebd \u0111\u1eb7t l\u1ea1i m\u1ecdi tr\u01b0\u1eddng.',
      mockLabel: 'M\u00e1y ch\u1ee7 gi\u1ea3 l\u1eadp',
      mockHelp: 'B\u1eadt: c\u00e2u tr\u1ea3 l\u1eddi \u0111\u1ebfn t\u1eeb mock.js ngay trong tr\u00ecnh duy\u1ec7t, kh\u00f4ng c\u1ea7n m\u00e1y ch\u1ee7. T\u1eaft: y\u00eau c\u1ea7u \u0111\u01b0\u1ee3c g\u1eedi t\u1edbi API b\u00ean d\u01b0\u1edbi.',
      baseLabel: 'URL g\u1ed1c c\u1ee7a API',
      baseHelp: 'Trang g\u1eedi y\u00eau c\u1ea7u t\u1edbi \u0111\u1ecba ch\u1ec9 n\u00e0y c\u1ed9ng v\u1edbi /chat. Kh\u00f4ng d\u00f9ng khi \u0111ang b\u1eadt gi\u1ea3 l\u1eadp.',
      authTypeLabel: 'Header x\u00e1c th\u1ef1c',
      authLabel: 'Kh\u00f3a ho\u1eb7c token',
      authHelp: 'Ch\u1ec9 gi\u1eef trong b\u1ed9 nh\u1edb: kh\u00f4ng ghi v\u00e0o localStorage, cookie hay URL. T\u1ea3i l\u1ea1i trang l\u00e0 m\u1ea5t. Gi\u00e1 tr\u1ecb \u0111\u01b0\u1ee3c che trong ph\u1ea7n raw.',
      show: 'Hi\u1ec7n',
      hide: '\u1ea8n',
      userIdError: 'user_id ph\u1ea3i l\u00e0 s\u1ed1 nguy\u00ean.',
      convNone: 'ch\u01b0a c\u00f3: l\u01b0\u1ee3t \u0111\u1ea7u ti\u00ean g\u1eedi null'
    }
  };

  // 24x24 stroke icons, drawn for this page.
  var ICONS = {
    send: ['M22 2 11 13', 'M22 2 15 22l-4-9-9-4z'],
    bot: ['M5 9h14a2 2 0 0 1 2 2v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-6a2 2 0 0 1 2-2z', 'M12 9V5', 'M12 5a1 1 0 1 0 0-2 1 1 0 0 0 0 2z', 'M9 13v2', 'M15 13v2'],
    sliders: ['M4 6h10', 'M18 6h2', 'M16 4v4', 'M4 12h4', 'M12 12h8', 'M10 10v4', 'M4 18h12', 'M18 16v4'],
    plus: ['M12 5v14', 'M5 12h14'],
    close: ['M6 6l12 12', 'M18 6 6 18'],
    check: ['M5 12l5 5L20 7'],
    pencil: ['M4 20h4L19 9l-4-4L4 16z'],
    alert: ['M12 3 2 20h20z', 'M12 10v4', 'M12 17v.01'],
    clock: ['M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20z', 'M12 7v5l3 2'],
    person: ['M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2', 'M12 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8z'],
    task: ['M9 11l3 3 8-8', 'M20 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11'],
    expense: ['M3 7h18v10H3z', 'M12 14a2 2 0 1 0 0-4 2 2 0 0 0 0 4z', 'M6.5 10v.01', 'M17.5 14v.01'],
    category: ['M3 6a2 2 0 0 1 2-2h4l2 3h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z'],
    milestone: ['M5 22V3', 'M5 4h13l-3 4 3 4H5'],
    reading: ['M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20z', 'M9.1 9a3 3 0 0 1 5.8 1c0 2-2.9 2.6-2.9 4', 'M12 17.5v.01'],
    role: ['M4 5h16a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z', 'M9 12a2 2 0 1 0 0-4 2 2 0 0 0 0 4z', 'M6 16c.5-1.4 1.6-2 3-2s2.5.6 3 2', 'M15 10h3', 'M15 14h3'],
    tag: ['M3 12V4h8l10 10-8 8z', 'M7.5 8v.01']
  };

  var state = {
    lang: 'en',
    mock: true,
    conversationId: null,
    busy: false,
    script: false,        // a scripted example is running: manual sends wait
    generation: 0,        // bumped by "New conversation" so late answers are dropped
    controller: null,
    openGroup: null,      // the one set of options a pick may still answer
    groups: {},           // options.id -> group, so a replayed choice finds the buttons it came from
    lastClosed: null,
    lastQuestion: '',     // the typed question that led to the current options, for "Ask again"
    optionsShownAt: 0
  };

  var uid = 0;
  var els = {};

  // ---- small helpers

  function t(key, args) {
    var text = (STR[state.lang] || STR.en)[key];
    if (text == null) text = STR.en[key];
    if (text == null) return key;
    return text.replace(/\{(\w+)\}/g, function (whole, name) {
      return args && args[name] != null ? String(args[name]) : whole;
    });
  }

  function argsOf(node) {
    var raw = node.getAttribute('data-i18n-args');
    if (!raw) return null;
    try { return JSON.parse(raw); } catch (err) { return null; }
  }

  // Text set through bind() follows the language switch, also in turns already on screen.
  function bind(node, key, args) {
    node.setAttribute('data-i18n', key);
    if (args) node.setAttribute('data-i18n-args', JSON.stringify(args));
    else node.removeAttribute('data-i18n-args');
    node.textContent = t(key, args);
    return node;
  }

  function bindAttr(node, attr, key) {
    node.setAttribute('data-i18n-attr', attr + ':' + key);
    node.setAttribute(attr, t(key, argsOf(node)));
    return node;
  }

  function applyI18n() {
    Array.prototype.forEach.call(document.querySelectorAll('[data-i18n]'), function (node) {
      node.textContent = t(node.getAttribute('data-i18n'), argsOf(node));
    });
    Array.prototype.forEach.call(document.querySelectorAll('[data-i18n-attr]'), function (node) {
      node.getAttribute('data-i18n-attr').split(',').forEach(function (pair) {
        var parts = pair.split(':');
        node.setAttribute(parts[0], t(parts[1], argsOf(node)));
      });
    });
  }

  function h(tag, attrs, kids) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (name) {
      var value = attrs[name];
      if (value == null || value === false) return;
      if (name === 'class') node.className = value;
      else if (name === 'text') node.textContent = value;
      else node.setAttribute(name, value === true ? '' : value);
    });
    (kids || []).forEach(function (kid) { if (kid) node.appendChild(kid); });
    return node;
  }

  function icon(name) {
    var svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('class', 'icon');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    (ICONS[name] || ICONS.tag).forEach(function (d) {
      var path = document.createElementNS(SVG_NS, 'path');
      path.setAttribute('d', d);
      svg.appendChild(path);
    });
    return svg;
  }

  function wait(ms) { return new Promise(function (resolve) { setTimeout(resolve, ms); }); }

  function finePointer() { return !window.matchMedia || window.matchMedia('(pointer: fine)').matches; }

  function scrollEnd() { els.thread.scrollTop = els.thread.scrollHeight; }

  // An answer taller than the thread (six options) is shown from its top: the end would hide the question.
  function reveal(row) {
    if (!row) return;
    var box = els.thread.getBoundingClientRect();
    var rect = row.getBoundingClientRect();
    if (rect.height > box.height) els.thread.scrollTop += rect.top - box.top;
    else scrollEnd();
  }

  // ---- HTML allowlist (second line of defence; the server cleans its answers first)

  var ALLOWED = {
    P: 1, BR: 1, B: 1, STRONG: 1, I: 1, EM: 1, UL: 1, OL: 1, LI: 1, A: 1, SPAN: 1, CODE: 1, H3: 1, H4: 1, H5: 1,
    TABLE: 1, THEAD: 1, TBODY: 1, TFOOT: 1, TR: 1, TH: 1, TD: 1, CAPTION: 1
  };
  // Removed together with what is inside them. Any other unknown tag is unwrapped: its text stays.
  var DROPPED = {
    SCRIPT: 1, STYLE: 1, IFRAME: 1, FRAME: 1, FRAMESET: 1, OBJECT: 1, EMBED: 1, APPLET: 1, TEMPLATE: 1, NOSCRIPT: 1,
    SVG: 1, MATH: 1, TITLE: 1, HEAD: 1, LINK: 1, META: 1, BASE: 1, TEXTAREA: 1, SELECT: 1, AUDIO: 1, VIDEO: 1, CANVAS: 1
  };

  function safeHref(raw) {
    if (!raw) return null;
    var url;
    try { url = new URL(String(raw).trim()); } catch (err) { return null; } // relative links mean nothing on this page
    return /^(https?|mailto|tel):$/.test(url.protocol) ? url.href : null;
  }

  // Nodes are rebuilt with createElement, never moved over: no attribute survives unless set below.
  function copyAllowed(from, to, depth) {
    if (depth > MAX_NESTING) return;
    for (var node = from.firstChild; node; node = node.nextSibling) {
      if (node.nodeType === 3) { to.appendChild(document.createTextNode(node.nodeValue)); continue; }
      if (node.nodeType !== 1) continue;
      var name = node.nodeName.toUpperCase();
      if (DROPPED[name]) continue;
      if (!ALLOWED[name]) { copyAllowed(node, to, depth + 1); continue; }
      var clean = document.createElement(name.toLowerCase());
      if (name === 'A') {
        var href = safeHref(node.getAttribute('href'));
        if (href) {
          clean.setAttribute('href', href);
          clean.setAttribute('target', '_blank');
          clean.setAttribute('rel', 'noopener noreferrer');
        }
      }
      if (name === 'TD' || name === 'TH') {
        ['colspan', 'rowspan'].forEach(function (attr) {
          var span = parseInt(node.getAttribute(attr), 10);
          if (span > 1 && span <= 50) clean.setAttribute(attr, String(span));
        });
      }
      copyAllowed(node, clean, depth + 1);
      to.appendChild(clean);
    }
  }

  function sanitizeHtml(html) {
    var out = document.createDocumentFragment();
    // DOMParser builds an inert document: no script runs and no image loads while it is read.
    var doc = new DOMParser().parseFromString(String(html == null ? '' : html), 'text/html');
    copyAllowed(doc.body, out, 0);
    return out;
  }

  // ---- settings

  function readSettings() {
    return {
      base: els.base.value.trim(),
      authType: els.authType.value,
      authValue: els.auth.value.trim(),
      projectId: els.project.value.trim(),
      userId: els.user.value.trim(),
      workspace: els.workspace.value.trim()
    };
  }

  function userIdValid() { return /^\d+$/.test(els.user.value.trim()); }

  function showUserIdState() {
    var ok = userIdValid();
    els.user.setAttribute('aria-invalid', ok ? 'false' : 'true');
    els.userError.hidden = ok;
  }

  function settingsProblem(cfg) {
    if (!userIdValid()) return 'problemUserId';
    if (cfg.projectId === '') return 'problemProjectId';
    if (state.mock) return window.PlanzMock ? null : 'problemMock';
    try {
      if (!/^https?:$/.test(new URL(cfg.base).protocol)) return 'problemBase';
    } catch (err) { return 'problemBase'; }
    return null;
  }

  function chatUrl(cfg) {
    // The mock ignores the host; a fixed one keeps the raw view honest about where the request went.
    return (state.mock ? 'mock://planz' : cfg.base.replace(/\/+$/, '')) + '/chat';
  }

  function buildBody(cfg, message, choice) {
    var body = {
      conversation_id: state.conversationId,
      project_id: cfg.projectId,
      user_id: Number(cfg.userId),
      workspace_link: cfg.workspace || null,
      message: message,
      accept_options: true // this client draws the buttons, so the server keeps lists out of "message"
    };
    if (choice) body.choice = { id: choice.id, key: choice.key };
    return body;
  }

  function authHeaders(cfg) {
    var headers = { 'Content-Type': 'application/json' };
    if (!cfg.authValue) return headers;
    if (cfg.authType === 'bearer') headers.Authorization = 'Bearer ' + cfg.authValue.replace(/^bearer\s+/i, '');
    else headers['X-API-Key'] = cfg.authValue;
    return headers;
  }

  // The raw view and the turn history only ever see this masked copy.
  function maskedHeaders(headers) {
    var out = {};
    Object.keys(headers).forEach(function (name) {
      var value = headers[name];
      if (/^(authorization|x-api-key)$/i.test(name)) {
        var prefix = /^Bearer /.test(value) ? 'Bearer ' : '';
        out[name] = prefix + '******** (' + (value.length - prefix.length) + ' characters, hidden)';
      } else {
        out[name] = value;
      }
    });
    return out;
  }

  // ---- transport

  async function callChat(cfg, body, controller) {
    var url = chatUrl(cfg);
    var headers = authHeaders(cfg);
    var result = {
      request: { method: 'POST', url: url, headers: maskedHeaders(headers), body: body },
      status: 0, headers: {}, data: null, text: '', error: null, reason: ''
    };
    var timedOut = false;
    var timer = setTimeout(function () { timedOut = true; controller.abort(); }, REQUEST_TIMEOUT_MS);
    var doFetch = state.mock ? window.PlanzMock.fetch : function (u, init) { return window.fetch(u, init); };
    try {
      var response = await doFetch(url, {
        method: 'POST',
        headers: headers,
        body: JSON.stringify(body),
        signal: controller.signal,
        credentials: 'omit',
        cache: 'no-store'
      });
      result.status = response.status;
      ['Retry-After', 'Content-Type'].forEach(function (name) {
        var value = response.headers.get(name);
        if (value != null) result.headers[name] = value;
      });
      result.text = await response.text();
      try { result.data = JSON.parse(result.text); } catch (err) { result.data = null; }
    } catch (err) {
      result.error = timedOut ? 'timeout' : (err && err.name === 'AbortError' ? 'aborted' : 'network');
      result.reason = err && err.message ? err.message : String(err);
    } finally {
      clearTimeout(timer);
    }
    return result;
  }

  // The contract says {"detail": "..."}; FastAPI validation sends a list, and app.py's own
  // handlers send {"error", "message"}. All three are shown rather than "unknown error".
  function detailText(res) {
    var data = res.data;
    if (data && typeof data === 'object') {
      if (typeof data.detail === 'string') return data.detail;
      if (Array.isArray(data.detail)) {
        return data.detail.map(function (entry) {
          if (entry && typeof entry === 'object' && entry.msg) {
            return (Array.isArray(entry.loc) ? entry.loc.join('.') + ': ' : '') + entry.msg;
          }
          return typeof entry === 'string' ? entry : JSON.stringify(entry);
        }).join('\n');
      }
      if (data.detail != null) return JSON.stringify(data.detail);
      if (typeof data.message === 'string') return (typeof data.error === 'string' ? data.error + ': ' : '') + data.message;
      if (typeof data.error === 'string') return data.error;
    }
    // Not JSON (a proxy error page, say): show its text, not its markup.
    var text = res.text || '';
    if (/^\s*</.test(text)) text = new DOMParser().parseFromString(text, 'text/html').body.textContent || '';
    return text.replace(/\s+/g, ' ').trim().slice(0, 400);
  }

  // ---- thread

  function addRow(kind, child) {
    var empty = document.getElementById('empty');
    if (empty) empty.remove();
    var row = h('div', { class: 'msg msg--' + kind }, [child]);
    els.thread.appendChild(row);
    scrollEnd();
    return row;
  }

  function addUser(text, replayed) {
    var bubble = h('div', { class: 'bubble', text: text });
    if (replayed) bubble.appendChild(bind(h('span', { class: 'bubble__badge' }), 'sentAgain'));
    return addRow('user', bubble);
  }

  function addThinking() {
    var bubble = h('div', { class: 'bubble bubble--thinking' }, [
      bind(h('span', { class: 'sr-only' }), 'thinking'),
      h('span', { class: 'dots', 'aria-hidden': 'true' }, [h('i'), h('i'), h('i')])
    ]);
    return addRow('bot', h('div', { class: 'turn' }, [bubble]));
  }

  function setBusy(on) {
    state.busy = on;
    els.send.disabled = on;
    els.thread.setAttribute('aria-busy', on ? 'true' : 'false');
    refreshChips();
  }

  function refreshChips() {
    Array.prototype.forEach.call(document.querySelectorAll('.chip'), function (chip) {
      chip.disabled = state.busy || state.script;
    });
  }

  function updatePlaceholder() {
    // Only a required question changes the prompt; under a suggestion the next message is usually a new question.
    var key = state.openGroup && state.openGroup.mode === 'required' ? 'placeholderOptions' : 'placeholder';
    els.input.setAttribute('data-i18n-attr', 'placeholder:' + key);
    els.input.setAttribute('placeholder', t(key));
  }

  function updateConversationLabel() {
    if (state.conversationId) {
      els.conv.removeAttribute('data-i18n');
      els.conv.textContent = state.conversationId;
    } else {
      bind(els.conv, 'convNone');
    }
  }

  function focusComposer() { els.input.focus(); }

  // ---- options

  // Rejects shapes the page cannot draw and says why, instead of silently showing nothing.
  function readOptions(raw) {
    if (raw == null) return { options: null, warning: '' };
    if (typeof raw !== 'object' || !Array.isArray(raw.items)) return { options: null, warning: 'options.items is not a list' };
    if (typeof raw.id !== 'string' || raw.id === '') return { options: null, warning: 'options.id is missing' };
    var items = raw.items.filter(function (item) {
      return item && item.key != null && item.label != null && String(item.label) !== '';
    }).map(function (item) {
      return {
        key: String(item.key),
        label: String(item.label),
        detail: item.detail == null ? '' : String(item.detail),
        type: item.type == null ? '' : String(item.type)
      };
    });
    if (!items.length) return { options: null, warning: 'options.items has no item with a key and a label' };
    return { warning: '', options: {
      id: raw.id,
      mode: raw.mode === 'required' ? 'required' : 'suggested',
      question: typeof raw.question === 'string' ? raw.question : '',
      items: items,
      allowText: raw.allow_text !== false
    } };
  }

  function typeTag(type) {
    if (!type) return null;
    var known = KNOWN_TYPES.indexOf(type) !== -1;
    var label = h('span');
    if (known) bind(label, 'type_' + type);
    else label.textContent = type; // a type this page does not know yet is shown as sent
    return h('span', { class: 'tag' + (known ? ' tag--' + type : '') }, [icon(known ? type : 'tag'), label]);
  }

  function markPicked(button, index, on) {
    button.classList.toggle('is-picked', on);
    var num = button.querySelector('.option__num');
    num.textContent = '';
    if (on) num.appendChild(icon('check'));
    else num.textContent = String(index + 1);
    var note = button.querySelector('.option__picked');
    if (on && !note) button.querySelector('.option__body').appendChild(bind(h('span', { class: 'sr-only option__picked' }), 'picked'));
    if (!on && note) note.remove();
  }

  function buildOptions(options) {
    var group = {
      id: options.id, mode: options.mode, items: options.items, buttons: [], other: null,
      open: true, origin: state.lastQuestion, el: null
    };
    var root = h('div', { class: 'options options--' + options.mode, role: 'group' });

    if (options.mode === 'suggested' && options.question) {
      var leadId = 'lead-' + (++uid);
      root.appendChild(h('p', { class: 'options__lead', id: leadId, text: options.question }));
      root.setAttribute('aria-labelledby', leadId);
    } else if (options.question) {
      // required: "message" already asked the question, so it is only the group's spoken name
      root.setAttribute('aria-label', options.question);
    } else {
      bindAttr(root, 'aria-label', 'optionsLabel');
    }

    var list = h('div', { class: 'options__list' });
    options.items.forEach(function (item, index) {
      var button = h('button', { type: 'button', class: 'option' }, [
        // The number is also what the user may type; only 1-9 double as key shortcuts.
        h('span', { class: 'option__num', 'aria-hidden': 'true', text: String(index + 1) }),
        h('span', { class: 'option__body' }, [
          h('span', { class: 'option__label', text: item.label }),
          item.detail ? h('span', { class: 'option__detail', text: item.detail }) : null
        ]),
        typeTag(item.type)
      ]);
      if (index < 9) button.setAttribute('aria-keyshortcuts', String(index + 1));
      button.addEventListener('click', function () { pick(group, item); });
      group.buttons.push(button);
      list.appendChild(button);
    });

    if (options.mode === 'required' && options.allowText) {
      group.other = h('button', { type: 'button', class: 'option option--other' }, [
        h('span', { class: 'option__num', 'aria-hidden': 'true' }, [icon('pencil')]),
        bind(h('span'), 'other')
      ]);
      group.other.addEventListener('click', focusComposer);
      list.appendChild(group.other);
    }
    root.appendChild(list);

    if (options.mode === 'required') {
      var count = Math.min(options.items.length, 9);
      root.appendChild(bind(h('p', { class: 'options__hint' }), 'optionsHint', { range: count > 1 ? '1-' + count : '1' }));
    }

    root.addEventListener('keydown', function (event) { groupKeys(event, group); });
    group.el = root;
    state.groups[group.id] = group;
    return group;
  }

  // Arrow keys walk the buttons (Tab works too, they are plain buttons); Escape goes to the composer.
  function groupKeys(event, group) {
    if (event.key === 'Escape') { event.preventDefault(); focusComposer(); return; }
    var stops = group.buttons.concat(group.other ? [group.other] : []).filter(function (b) { return !b.disabled; });
    var at = stops.indexOf(document.activeElement);
    if (at === -1 || !stops.length) return;
    var to = -1;
    if (event.key === 'ArrowDown' || event.key === 'ArrowRight') to = (at + 1) % stops.length;
    else if (event.key === 'ArrowUp' || event.key === 'ArrowLeft') to = (at - 1 + stops.length) % stops.length;
    else if (event.key === 'Home') to = 0;
    else if (event.key === 'End') to = stops.length - 1;
    if (to === -1) return;
    event.preventDefault();
    stops[to].focus();
  }

  function closeGroup(group, pickedKey) {
    group.open = false;
    if (state.openGroup === group) state.openGroup = null;
    state.lastClosed = group;
    group.el.classList.add('is-closed');
    group.buttons.forEach(function (button, index) {
      button.disabled = true;
      markPicked(button, index, pickedKey != null && group.items[index].key === pickedKey);
    });
    if (group.other) group.other.disabled = true;
    updatePlaceholder();
  }

  function reopenGroup(group) {
    group.open = true;
    state.openGroup = group;
    state.optionsShownAt = Date.now();
    group.el.classList.remove('is-closed');
    group.buttons.forEach(function (button, index) {
      button.disabled = false;
      markPicked(button, index, false);
    });
    if (group.other) group.other.disabled = false;
    updatePlaceholder();
  }

  function sameText(a, b) {
    function norm(value) { return String(value).normalize('NFC').toLowerCase().replace(/\s+/g, ' ').trim(); }
    return norm(a) === norm(b);
  }

  // Only to tick the button: the server decides for itself whether typed text is a pick.
  function typedKey(group, text) {
    var byKey = group.items.filter(function (item) { return sameText(item.key, text); });
    if (byKey.length === 1) return byKey[0].key;
    var byLabel = group.items.filter(function (item) { return sameText(item.label, text); });
    return byLabel.length === 1 ? byLabel[0].key : null;
  }

  function pick(group, item, opts) {
    if (!item) return Promise.resolve(false);
    return send(item.label, { id: group.id, key: item.key }, { group: group, fromScript: opts && opts.fromScript });
  }

  // ---- rendering answers, notices and errors

  function buildTools(res) {
    var id = 'raw-' + (++uid);
    var toggle = bind(h('button', { type: 'button', class: 'link-btn', 'aria-expanded': 'false', 'aria-controls': id }), 'raw');
    var panel = h('div', { class: 'raw raw--split', id: id, hidden: true });
    toggle.addEventListener('click', function () {
      var opening = panel.hidden;
      if (opening && !panel.firstChild) fillRaw(panel, res); // built on first open: long threads stay light
      panel.hidden = !opening;
      toggle.setAttribute('aria-expanded', opening ? 'true' : 'false');
      var turn = panel.parentNode;
      if (turn && turn.classList) turn.classList.toggle('turn--wide', opening || !!turn.querySelector('.options'));
      if (opening && panel.scrollIntoView) panel.scrollIntoView({ block: 'nearest' });
    });
    var frag = document.createDocumentFragment();
    frag.appendChild(h('div', { class: 'turn__tools' }, [toggle]));
    frag.appendChild(panel);
    return frag;
  }

  function fillRaw(panel, res) {
    var req = res.request;
    var requestText = req.method + ' ' + req.url + '\n' +
      Object.keys(req.headers).map(function (name) { return name + ': ' + req.headers[name]; }).join('\n') +
      '\n\n' + JSON.stringify(req.body, null, 2);
    var responseText;
    if (res.error && res.error !== 'page') {
      responseText = t('rawNoResponse') + '\n' + res.error + ': ' + res.reason;
    } else {
      responseText = 'HTTP ' + res.status + '\n' +
        Object.keys(res.headers).map(function (name) { return name + ': ' + res.headers[name]; }).join('\n') +
        '\n\n' + (res.data !== null ? JSON.stringify(res.data, null, 2) : (res.text || t('rawEmptyBody')));
    }
    function column(titleKey, text) {
      return h('div', { class: 'raw__col' }, [bind(h('p', { class: 'raw__title' }), titleKey), h('pre', { tabindex: '0', text: text })]);
    }
    panel.appendChild(column('rawRequest', requestText));
    panel.appendChild(column('rawResponse', responseText));
    var again = bind(h('button', { type: 'button', class: 'btn btn--plain btn--small' }), 'sendAgain');
    // The same body, old conversation_id and choice included: this is how a used choice is sent twice.
    again.addEventListener('click', function () { send(req.body.message, req.body.choice || null, { replay: true, body: req.body }); });
    panel.appendChild(h('div', { class: 'raw__col' }, [again]));
  }

  function renderAnswer(res) {
    var data = res.data;
    var read = readOptions(data.options);
    var bubble = h('div', { class: 'bubble rich' });
    bubble.appendChild(sanitizeHtml(data.message));
    if (bubble.textContent.trim() === '') {
      bubble.textContent = '';
      // Never leave buttons without a question above them.
      if (read.options && read.options.question) bubble.appendChild(h('p', { text: read.options.question }));
      else bubble.appendChild(bind(h('p', { class: 'muted' }), 'emptyAnswer'));
    }
    Array.prototype.forEach.call(bubble.querySelectorAll('table'), function (table) {
      var wrap = h('div', { class: 'table-wrap' }); // wide tables scroll inside the bubble, not the page
      table.parentNode.insertBefore(wrap, table);
      wrap.appendChild(table);
    });

    var turn = h('div', { class: 'turn' }, [bubble]);
    var group = null;
    if (read.options) {
      group = buildOptions(read.options);
      turn.classList.add('turn--wide');
      turn.appendChild(group.el);
    }
    if (read.warning) {
      turn.appendChild(h('div', { class: 'notice' }, [icon('alert'), bind(h('span', { class: 'notice__text' }), 'optionsIgnored', { reason: read.warning })]));
    }
    turn.appendChild(buildTools(res));
    addRow('bot', turn);
    return group;
  }

  // 409: the choice is gone. Small notice, and one click puts the original question back in the box.
  function renderConflict(res, group) {
    var again = bind(h('button', { type: 'button', class: 'btn btn--plain btn--small' }), 'askAgain');
    again.addEventListener('click', function () {
      if (group && group.origin && els.input.value === '') { els.input.value = group.origin; autoGrow(); }
      focusComposer();
    });
    var notice = h('div', { class: 'notice' }, [icon('clock'), bind(h('span', { class: 'notice__text' }), 'conflict'), again]);
    var turn = h('div', { class: 'turn turn--wide' }, [notice]);
    turn.appendChild(buildTools(res));
    addRow('bot', turn);
  }

  function describeError(res) {
    if (res.error === 'timeout') return { title: 'errTimeout', args: { seconds: Math.round(REQUEST_TIMEOUT_MS / 1000) }, hint: 'hintModel' };
    if (res.error === 'page') return { title: 'errPage' };
    if (res.error) return { title: 'errNetwork', hint: 'hintNetwork', settings: true };
    var known = { 401: 'hint401', 403: 'hint403', 422: 'hint422', 429: 'hint429', 500: 'hint500', 503: 'hintModel', 504: 'hintModel' };
    if (res.status === 200) return { title: 'errBadBody', hint: 'hint422' };
    if (known[res.status]) return { title: 'err' + res.status, hint: known[res.status], settings: res.status === 401 || res.status === 403 };
    return { title: 'errOther', args: { status: res.status } };
  }

  function renderError(res, retryWith) {
    var info = describeError(res);
    var detail = res.error ? res.reason : detailText(res);
    var bubble = h('div', { class: 'bubble bubble--error' });
    bubble.appendChild(h('p', { class: 'error__title' }, [icon('alert'), bind(h('span'), info.title, info.args)]));

    // The server's own words, as sent: this is what a developer searches the log for.
    var detailNode = h('p', { class: 'error__detail' });
    if (detail) detailNode.textContent = detail; else bind(detailNode, 'noDetail');
    bubble.appendChild(detailNode);

    var retryAfter = res.headers['Retry-After'];
    if (retryAfter) {
      var line = /^\d+$/.test(retryAfter.trim())
        ? bind(h('span'), 'retryAfterSeconds', { seconds: retryAfter.trim() })
        : bind(h('span'), 'retryAfterRaw', { value: retryAfter });
      bubble.appendChild(h('p', { class: 'error__line' }, [icon('clock'), line]));
    }
    if (info.hint) bubble.appendChild(bind(h('p'), info.hint));

    var actions = h('div', { class: 'error__actions' });
    var retry = bind(h('button', { type: 'button', class: 'btn btn--plain btn--small' }), 'retry');
    retry.addEventListener('click', function () {
      // The body is rebuilt, so a setting fixed since the failure is picked up.
      retry.disabled = true; // one retry per error bubble; a fresh failure brings its own button
      send(retryWith.message, retryWith.choice, { silent: true, group: retryWith.group }).then(function (result) {
        if (result === null) retry.disabled = false; // nothing was sent (busy, or a setting is wrong)
      });
    });
    actions.appendChild(retry);
    if (info.settings) {
      var open = bind(h('button', { type: 'button', class: 'btn btn--plain btn--small' }), 'openSettings');
      open.addEventListener('click', function () { setSettings(true, true); });
      actions.appendChild(open);
    }
    bubble.appendChild(actions);

    var turn = h('div', { class: 'turn turn--wide' }, [bubble]);
    turn.appendChild(buildTools(res));
    addRow('bot', turn);
  }

  // A request that could not even be built (bad setting): said in the thread, where the user is looking.
  function renderNotSent(problemKey) {
    var bubble = h('div', { class: 'bubble bubble--error' }, [
      h('p', { class: 'error__title' }, [icon('alert'), bind(h('span'), 'notSent')]),
      bind(h('p'), problemKey)
    ]);
    var open = bind(h('button', { type: 'button', class: 'btn btn--plain btn--small' }), 'openSettings');
    open.addEventListener('click', function () { setSettings(true, true); });
    bubble.appendChild(h('div', { class: 'error__actions' }, [open]));
    addRow('bot', h('div', { class: 'turn turn--wide' }, [bubble]));
  }

  // ---- one turn

  // Resolves true for an answer, false for an error, null when nothing was sent.
  async function send(message, choice, opts) {
    opts = opts || {};
    if (state.busy || (state.script && !opts.fromScript)) return null;

    var cfg = readSettings();
    var problem = settingsProblem(cfg);
    showUserIdState();
    if (problem) { renderNotSent(problem); return null; }

    var generation = state.generation;
    var target = opts.group || (choice && state.groups[choice.id]) || null; // the options this choice belongs to
    var prev = state.openGroup;
    var typed = !choice && prev ? typedKey(prev, message) : null;
    if (prev) closeGroup(prev, choice ? (target === prev ? choice.key : null) : typed);
    // A typed number or label is an answer, not a new question: keep the question for "Ask again".
    if (!choice && typed == null) state.lastQuestion = message;

    if (!opts.silent) addUser(message, opts.replay);
    setBusy(true);
    var thinking = addThinking();
    var controller = new AbortController();
    state.controller = controller;
    var res = await callChat(cfg, opts.body || buildBody(cfg, message, choice), controller);
    if (generation !== state.generation) return false; // a new conversation started: this answer belongs to the old one

    thinking.remove();
    state.controller = null;
    setBusy(false);

    var answered = res.status === 200 && !!res.data && typeof res.data.message === 'string';
    var group = null;
    var refocus = null;
    if (answered) {
      if (typeof res.data.conversation_id === 'string' && res.data.conversation_id) state.conversationId = res.data.conversation_id;
      try {
        group = renderAnswer(res);
      } catch (err) {
        // A bug in this page must not look like silence: say it, and keep the raw view for the report.
        res.error = 'page';
        res.reason = err && err.message ? err.message : String(err);
        renderError(res, { message: message, choice: choice, group: target });
      }
      if (group) { state.openGroup = group; state.optionsShownAt = Date.now(); }
      // The server says which option it answered: more reliable than this page's own guess for typed text.
      var applied = res.data.picked;
      if (prev && applied && applied.id === prev.id && typeof applied.key === 'string') closeGroup(prev, applied.key);
    } else if (res.status === 409) {
      if (prev && target === prev) closeGroup(prev, null); // refused: nothing was picked on this attempt
      else if (prev) reopenGroup(prev);                     // a stale choice was refused; the open options were not touched
      renderConflict(res, target || prev);
    } else {
      // Nothing was answered, so the open options are still the user's to use.
      if (prev) reopenGroup(prev);
      if (prev && choice && target === prev) {
        // The keyboard goes back to the option that failed, so Enter or the same digit tries it again.
        refocus = prev.buttons[prev.items.map(function (item) { return item.key; }).indexOf(choice.key)] || null;
      }
      renderError(res, { message: message, choice: choice, group: target });
    }

    updateConversationLabel();
    updatePlaceholder();
    reveal(els.thread.lastElementChild);
    settleFocus(group, refocus);
    return answered;
  }

  function settleFocus(group, refocus) {
    var active = document.activeElement;
    var lost = !active || active === document.body || active.disabled; // a clicked option was disabled under the focus
    if (group && group.mode === 'required' && els.input.value === '' &&
        (lost || active === els.input || els.thread.contains(active))) {
      // The chat cannot go on without a pick, so the keyboard lands on the first one. A draft in the box wins.
      group.buttons[0].focus({ preventScroll: true });
      return;
    }
    if (lost && refocus) { refocus.focus({ preventScroll: true }); return; }
    if (lost && finePointer()) els.input.focus({ preventScroll: true }); // on touch this would pop the keyboard
  }

  // Digits pick only when they cannot be text: nothing editable has focus and the box holds no draft.
  function onDocumentKey(event) {
    var group = state.openGroup;
    if (!group || state.busy || state.script) return;
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || event.isComposing || event.repeat) return;
    if (!/^[1-9]$/.test(event.key)) return;
    var target = event.target;
    if (target && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.nodeName))) return;
    if (els.settings.contains(target) || els.input.value !== '') return;
    if (Date.now() - state.optionsShownAt < DIGIT_GUARD_MS) return;
    var item = group.items[Number(event.key) - 1];
    if (!item) return;
    event.preventDefault();
    pick(group, item);
  }

  // ---- composer

  function autoGrow() {
    els.input.style.height = 'auto';
    els.input.style.height = Math.min(els.input.scrollHeight, 160) + 'px';
  }

  function submitComposer() {
    var text = els.input.value.trim();
    if (text === '' || state.busy || state.script) return; // the draft stays in the box
    els.input.value = '';
    autoGrow();
    send(text, null).then(function (result) {
      // Nothing was sent (a setting is wrong): give the text back instead of losing it.
      if (result === null && els.input.value === '') { els.input.value = text; autoGrow(); }
    });
  }

  // ---- empty state and scripted examples

  function buildExamples() {
    var wrap = h('div', { class: 'examples' }, [bind(h('p', { class: 'examples__title' }), 'tryExample')]);
    window.PlanzMock.examples.forEach(function (set) {
      var name = set.group[state.lang] || set.group.en;
      var row = h('div', { class: 'examples__row', role: 'group', 'aria-label': name });
      set.items.forEach(function (example) {
        var chip = h('button', { type: 'button', class: 'chip', text: example.title[state.lang] || example.title.en });
        chip.disabled = state.busy || state.script;
        chip.addEventListener('click', function () { runExample(example); });
        row.appendChild(chip);
      });
      wrap.appendChild(h('div', { class: 'examples__group' }, [h('p', { class: 'examples__name', text: name }), row]));
    });
    return wrap;
  }

  function renderEmpty() {
    var old = document.getElementById('empty');
    if (old) old.remove();
    var cfg = readSettings();
    var greeting = h('div', { class: 'bubble bubble--greeting' });
    if (state.mock && window.PlanzMock) bind(greeting, 'greetingMock', { event: window.PlanzMock.event[state.lang] || window.PlanzMock.event.en });
    else bind(greeting, 'greetingLive', { url: chatUrl(cfg) });
    var box = h('div', { class: 'empty', id: 'empty' }, [h('div', { class: 'msg msg--bot' }, [h('div', { class: 'turn' }, [greeting])])]);
    if (state.mock && window.PlanzMock) box.appendChild(buildExamples());
    els.thread.appendChild(box);
  }

  function setDrawer(open) {
    els.drawer.textContent = '';
    if (open && window.PlanzMock) els.drawer.appendChild(buildExamples());
    els.drawer.hidden = !open;
    els.examplesToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
  }

  async function runExample(example) {
    if (state.busy || state.script) return;
    setDrawer(false);
    var steps = example.steps[state.lang] || example.steps.en;
    var generation = state.generation;
    state.script = true;
    refreshChips();
    try {
      for (var i = 0; i < steps.length; i++) {
        if (i > 0) await wait(STEP_PAUSE_MS);
        if (generation !== state.generation) return;
        var step = steps[i];
        var result = null;
        if (step.say != null) {
          result = await send(step.say, null, { fromScript: true });
        } else if (step.pick && state.openGroup) {
          result = await pick(state.openGroup, state.openGroup.items[step.pick - 1], { fromScript: true });
        } else if (step.repick && state.lastClosed) {
          result = await pick(state.lastClosed, state.lastClosed.items[step.repick - 1], { fromScript: true });
        }
        if (result !== true) return; // the next step would act on an answer that did not come
      }
    } finally {
      if (generation === state.generation) { state.script = false; refreshChips(); }
    }
  }

  // ---- page chrome

  function newConversation() {
    state.generation++;
    if (state.controller) { state.controller.abort(); state.controller = null; }
    state.conversationId = null;
    state.openGroup = null;
    state.groups = {};
    state.lastClosed = null;
    state.lastQuestion = '';
    state.script = false;
    setBusy(false);
    els.thread.textContent = '';
    renderEmpty();
    updateConversationLabel();
    updatePlaceholder();
  }

  function updateMode() {
    if (state.mock) bind(els.modeLabel, 'statusMock');
    else bind(els.modeLabel, 'statusLive', { base: els.base.value.trim() || '?' });
    els.modeDot.classList.toggle('dot--live', !state.mock);
    els.examplesToggle.hidden = !state.mock;
    if (!state.mock) setDrawer(false);
  }

  function setSettings(open, moveFocus) {
    els.settings.hidden = !open;
    els.layout.classList.toggle('is-settings-open', open);
    els.settingsToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (!moveFocus) return;
    if (open) els.settingsTitle.focus();
    else els.settingsToggle.focus();
  }

  function setLang(lang) {
    state.lang = STR[lang] ? lang : 'en';
    document.documentElement.lang = state.lang;
    Array.prototype.forEach.call(document.querySelectorAll('.lang__btn'), function (button) {
      button.setAttribute('aria-pressed', button.getAttribute('data-lang') === state.lang ? 'true' : 'false');
    });
    applyI18n();
    // Example titles and the greeting carry language-specific data, so they are rebuilt.
    if (document.getElementById('empty')) renderEmpty();
    if (!els.drawer.hidden) setDrawer(true);
  }

  function loadFont() {
    // Offline the request is skipped; the CSS font stack already names the fallbacks.
    if (navigator.onLine === false) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = FONT_URL;
    document.head.appendChild(link);
  }

  function start() {
    ['layout', 'thread', 'composer', 'send', 'settings'].forEach(function (id) { els[id] = document.getElementById(id); });
    els.input = document.getElementById('composer-input');
    els.drawer = document.getElementById('examples-drawer');
    els.examplesToggle = document.getElementById('examples-toggle');
    els.settingsToggle = document.getElementById('settings-toggle');
    els.settingsTitle = document.getElementById('settings-title');
    els.modeLabel = document.getElementById('mode-label');
    els.modeDot = document.getElementById('mode-dot');
    els.mock = document.getElementById('set-mock');
    els.base = document.getElementById('set-base');
    // Served by the local chat server (tests/realistic/chat_server.py), the API is on this same origin.
    if (/^https?:$/.test(window.location.protocol)) els.base.value = window.location.origin;
    els.authType = document.getElementById('set-auth-type');
    els.auth = document.getElementById('set-auth');
    els.authShow = document.getElementById('set-auth-show');
    els.project = document.getElementById('set-project');
    els.user = document.getElementById('set-user');
    els.userError = document.getElementById('set-user-error');
    els.workspace = document.getElementById('set-workspace');
    els.conv = document.getElementById('conv-id');

    Array.prototype.forEach.call(document.querySelectorAll('[data-icon]'), function (slot) {
      slot.appendChild(icon(slot.getAttribute('data-icon')));
    });

    els.composer.addEventListener('submit', function (event) { event.preventDefault(); submitComposer(); });
    els.input.addEventListener('input', autoGrow);
    els.input.addEventListener('keydown', function (event) {
      // isComposing / 229: this Enter confirms an IME word (Vietnamese Telex, Japanese, ...), it does not send
      if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      submitComposer();
    });
    document.addEventListener('keydown', onDocumentKey);

    document.getElementById('new-chat').addEventListener('click', function () { newConversation(); if (finePointer()) focusComposer(); });
    document.getElementById('new-chat-2').addEventListener('click', newConversation);
    els.examplesToggle.addEventListener('click', function () { setDrawer(els.drawer.hidden); });

    els.settingsToggle.addEventListener('click', function () { setSettings(els.settings.hidden, true); });
    document.getElementById('settings-close').addEventListener('click', function () { setSettings(false, true); });
    els.settings.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') { event.preventDefault(); setSettings(false, true); }
    });

    els.mock.addEventListener('change', function () {
      state.mock = els.mock.checked;
      updateMode();
      newConversation(); // ids from one backend mean nothing to the other
    });
    els.base.addEventListener('input', function () {
      updateMode();
      if (document.getElementById('empty')) renderEmpty();
    });
    els.user.addEventListener('input', showUserIdState);
    els.authShow.addEventListener('click', function () {
      var reveal = els.auth.type === 'password';
      els.auth.type = reveal ? 'text' : 'password';
      els.authShow.setAttribute('aria-pressed', reveal ? 'true' : 'false');
      bind(els.authShow, reveal ? 'hide' : 'show');
    });

    Array.prototype.forEach.call(document.querySelectorAll('.lang__btn'), function (button) {
      button.addEventListener('click', function () { setLang(button.getAttribute('data-lang')); });
    });

    state.mock = els.mock.checked;
    setLang(/^vi\b/i.test(navigator.language || '') ? 'vi' : 'en');
    updateMode();
    renderEmpty();
    updateConversationLabel();
    autoGrow();
    loadFont();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
