/*
 * In-browser mock of POST /chat (contract v1, with accept_options).
 *
 * It answers with the same request and response shapes as the real server, through a
 * fetch-shaped function, so app.js runs one code path for mock and live.
 * The event, the people and the numbers are invented. Nothing leaves the browser.
 *
 * Known gaps on purpose: no auth check (only the /401 and /403 prompts fail), and the
 * language of an answer is guessed from a few Vietnamese words in the message.
 */
(function (global) {
  'use strict';

  var MIN_DELAY_MS = 450;
  var MAX_DELAY_MS = 900;

  // conversation_id -> { lang, open }. "open" is the one set of options a pick may answer.
  var conversations = {};
  var nextTrace = 101;

  var PEOPLE = {
    maiTran: 'Tr\u1ea7n Th\u1ecb Mai',
    maiNguyen: 'Nguy\u1ec5n Ng\u1ecdc Mai',
    maiLe: 'L\u00ea Ho\u00e0ng Mai',
    minh: 'Ph\u1ea1m Qu\u1ed1c Minh',
    huong: '\u0110\u1ed7 Thanh H\u01b0\u01a1ng',
    ducAnh: 'V\u00f5 \u0110\u1ee9c Anh',
    lan: 'B\u00f9i Th\u1ecb Lan'
  };

  var EVENT = {
    en: 'Year-end gala "Lantern Night", 20 Dec 2026, 180 guests',
    vi: 'Ti\u1ec7c cu\u1ed1i n\u0103m "\u0110\u00eam Hoa \u0110\u0103ng", 20/12/2026, 180 kh\u00e1ch'
  };

  function L(lang, en, vi) { return lang === 'vi' ? vi : en; }

  // Grouping is done by hand: Intl output differs between browsers and locales.
  function money(amount, lang) {
    var digits = String(Math.round(amount));
    var sep = lang === 'vi' ? '.' : ',';
    var out = '';
    for (var i = 0; i < digits.length; i++) {
      if (i > 0 && (digits.length - i) % 3 === 0) out += sep;
      out += digits.charAt(i);
    }
    return out + ' VND';
  }

  function p(text) { return '<p>' + text + '</p>'; }
  function ul(items) { return '<ul><li>' + items.join('</li><li>') + '</li></ul>'; }

  // ---- scripted answers. Each returns { message, options? }; an item's "next" is what a pick answers.

  function personTasks(lang, who) {
    if (who === 'maiTran') {
      return { message:
        p(L(lang, '<b>' + PEOPLE.maiTran + '</b> (logistics lead) has 14 tasks: 9 done, 3 in progress, 2 not started. Still open:',
                  '<b>' + PEOPLE.maiTran + '</b> (tr\u01b0\u1edfng nh\u00f3m h\u1eadu c\u1ea7n) c\u00f3 14 vi\u1ec7c: 9 \u0111\u00e3 xong, 3 \u0111ang l\u00e0m, 2 ch\u01b0a b\u1eaft \u0111\u1ea7u. C\u00f2n dang d\u1edf:')) +
        ul([
          L(lang, 'Confirm shuttle buses for guests - due 12 Dec, in progress', 'Ch\u1ed1t xe \u0111\u01b0a \u0111\u00f3n kh\u00e1ch - h\u1ea1n 12/12, \u0111ang l\u00e0m'),
          L(lang, 'Book parking attendants - due 16 Dec, in progress', 'Thu\u00ea nh\u00e2n vi\u00ean gi\u1eef xe - h\u1ea1n 16/12, \u0111ang l\u00e0m'),
          L(lang, 'Print table name cards - due 15 Dec, not started', 'In th\u1ebb t\u00ean b\u00e0n - h\u1ea1n 15/12, ch\u01b0a b\u1eaft \u0111\u1ea7u')
        ]) };
    }
    if (who === 'maiNguyen') {
      return { message:
        p(L(lang, '<b>' + PEOPLE.maiNguyen + '</b> (sponsor relations) has 6 tasks: 4 done and 2 in progress:',
                  '<b>' + PEOPLE.maiNguyen + '</b> (quan h\u1ec7 nh\u00e0 t\u00e0i tr\u1ee3) c\u00f3 6 vi\u1ec7c: 4 \u0111\u00e3 xong v\u00e0 2 \u0111ang l\u00e0m:')) +
        ul([
          L(lang, 'Send the sponsor logo sheet to the printer - due 10 Dec', 'G\u1eedi b\u1ea3ng logo nh\u00e0 t\u00e0i tr\u1ee3 cho nh\u00e0 in - h\u1ea1n 10/12'),
          L(lang, 'Confirm sponsor seating - due 14 Dec', 'Ch\u1ed1t ch\u1ed7 ng\u1ed3i c\u1ee7a nh\u00e0 t\u00e0i tr\u1ee3 - h\u1ea1n 14/12')
        ]) };
    }
    return { message:
      p(L(lang, '<b>' + PEOPLE.maiLe + '</b> (registration desk) has 2 tasks, both not started:',
                '<b>' + PEOPLE.maiLe + '</b> (b\u00e0n \u0111\u0103ng k\u00fd) c\u00f3 2 vi\u1ec7c, \u0111\u1ec1u ch\u01b0a b\u1eaft \u0111\u1ea7u:')) +
      ul([
        L(lang, 'Prepare the guest check-in list - due 18 Dec', 'Chu\u1ea9n b\u1ecb danh s\u00e1ch \u0111\u00f3n kh\u00e1ch - h\u1ea1n 18/12'),
        L(lang, 'Set up the registration desk - due 20 Dec', 'D\u1ef1ng b\u00e0n \u0111\u0103ng k\u00fd - h\u1ea1n 20/12')
      ]) };
  }

  function askMai(lang) {
    return {
      message: p(L(lang, 'Three people on this event are named Mai. Which one do you mean?',
                         'S\u1ef1 ki\u1ec7n n\u00e0y c\u00f3 ba ng\u01b0\u1eddi t\u00ean Mai. B\u1ea1n mu\u1ed1n h\u1ecfi ng\u01b0\u1eddi n\u00e0o?')),
      options: {
        mode: 'required',
        question: L(lang, 'Which Mai do you mean?', 'B\u1ea1n mu\u1ed1n h\u1ecfi Mai n\u00e0o?'),
        items: [
          { label: PEOPLE.maiTran, type: 'person',
            detail: L(lang, 'Logistics lead, 14 tasks', 'Tr\u01b0\u1edfng nh\u00f3m h\u1eadu c\u1ea7n, 14 vi\u1ec7c'),
            next: function (l) { return personTasks(l, 'maiTran'); } },
          { label: PEOPLE.maiNguyen, type: 'person',
            detail: L(lang, 'Sponsor relations, 6 tasks', 'Quan h\u1ec7 nh\u00e0 t\u00e0i tr\u1ee3, 6 vi\u1ec7c'),
            next: function (l) { return personTasks(l, 'maiNguyen'); } },
          { label: PEOPLE.maiLe, type: 'person',
            detail: L(lang, 'Registration desk, 2 tasks', 'B\u00e0n \u0111\u0103ng k\u00fd, 2 vi\u1ec7c'),
            next: function (l) { return personTasks(l, 'maiLe'); } }
        ]
      }
    };
  }

  function askSound(lang) {
    var name = L(lang, 'Sound system', 'H\u1ec7 th\u1ed1ng \u00e2m thanh');
    return {
      message: p(L(lang, 'I found a task and an expense that are both called "' + name + '". Which one do you mean?',
                         'C\u00f3 m\u1ed9t c\u00f4ng vi\u1ec7c v\u00e0 m\u1ed9t kho\u1ea3n chi c\u00f9ng t\u00ean "' + name + '". B\u1ea1n mu\u1ed1n h\u1ecfi m\u1ee5c n\u00e0o?')),
      options: {
        mode: 'required',
        question: L(lang, 'Which "' + name + '" do you mean?', 'B\u1ea1n mu\u1ed1n h\u1ecfi "' + name + '" n\u00e0o?'),
        items: [
          { label: name, type: 'task',
            detail: L(lang, 'Due 12 Dec, assigned to ' + PEOPLE.minh, 'H\u1ea1n 12/12, giao cho ' + PEOPLE.minh),
            next: function (l) {
              return { message: p(L(l,
                'The task <b>Sound system</b> is in progress. ' + PEOPLE.minh + ' owns it and it is due on 12 Dec. The supplier visits the venue on 9 Dec to check the power supply.',
                'C\u00f4ng vi\u1ec7c <b>H\u1ec7 th\u1ed1ng \u00e2m thanh</b> \u0111ang \u0111\u01b0\u1ee3c th\u1ef1c hi\u1ec7n. ' + PEOPLE.minh + ' ph\u1ee5 tr\u00e1ch, h\u1ea1n 12/12. Nh\u00e0 cung c\u1ea5p s\u1ebd kh\u1ea3o s\u00e1t ngu\u1ed3n \u0111i\u1ec7n t\u1ea1i \u0111\u1ecba \u0111i\u1ec3m ng\u00e0y 9/12.')) };
            } },
          { label: name, type: 'expense',
            detail: L(lang, money(18500000, lang) + ', 50% paid', money(18500000, lang) + ', \u0111\u00e3 tr\u1ea3 50%'),
            next: function (l) {
              return { message:
                p(L(l, 'The expense <b>Sound system</b> is in the category AV and stage:',
                       'Kho\u1ea3n chi <b>H\u1ec7 th\u1ed1ng \u00e2m thanh</b> thu\u1ed9c h\u1ea1ng m\u1ee5c \u00c2m thanh v\u00e0 s\u00e2n kh\u1ea5u:')) +
                '<table><tbody>' +
                '<tr><th>' + L(l, 'Amount', 'S\u1ed1 ti\u1ec1n') + '</th><td>' + money(18500000, l) + '</td></tr>' +
                '<tr><th>' + L(l, 'Paid', '\u0110\u00e3 tr\u1ea3') + '</th><td>' + money(9250000, l) + '</td></tr>' +
                '<tr><th>' + L(l, 'Remaining', 'C\u00f2n l\u1ea1i') + '</th><td>' + money(9250000, l) + '</td></tr>' +
                '</tbody></table>' };
            } }
        ]
      }
    };
  }

  function askFireworks(lang) {
    return {
      message: p(L(lang, 'I could not find anything called "fireworks" in this event.',
                         'T\u00f4i kh\u00f4ng t\u00ecm th\u1ea5y m\u1ee5c n\u00e0o t\u00ean "ph\u00e1o hoa" trong s\u1ef1 ki\u1ec7n n\u00e0y.')),
      options: {
        mode: 'suggested',
        question: L(lang, 'Did you mean one of these?', 'C\u00f3 ph\u1ea3i b\u1ea1n mu\u1ed1n h\u1ecfi m\u1ed9t trong c\u00e1c m\u1ee5c n\u00e0y?'),
        items: [
          { label: L(lang, 'Lantern release', 'Th\u1ea3 \u0111\u00e8n hoa \u0111\u0103ng'), type: 'milestone',
            detail: L(lang, '20 Dec, 21:00', '20/12, 21:00'),
            next: function (l) {
              return { message: p(L(l,
                'The milestone <b>Lantern release</b> is set for 20 Dec at 21:00, right after the closing speech. Two tasks lead up to it and both are done.',
                'C\u1ed9t m\u1ed1c <b>Th\u1ea3 \u0111\u00e8n hoa \u0111\u0103ng</b> di\u1ec5n ra l\u00fac 21:00 ng\u00e0y 20/12, ngay sau b\u00e0i ph\u00e1t bi\u1ec3u b\u1ebf m\u1ea1c. C\u00f3 hai c\u00f4ng vi\u1ec7c chu\u1ea9n b\u1ecb v\u00e0 c\u1ea3 hai \u0111\u00e3 xong.')) };
            } },
          { label: L(lang, 'Stage lighting', '\u00c1nh s\u00e1ng s\u00e2n kh\u1ea5u'), type: 'task',
            detail: L(lang, 'Due 15 Dec, in progress', 'H\u1ea1n 15/12, \u0111ang l\u00e0m'),
            next: function (l) {
              return { message: p(L(l,
                'The task <b>Stage lighting</b> is in progress and due on 15 Dec. ' + PEOPLE.huong + ' owns it.',
                'C\u00f4ng vi\u1ec7c <b>\u00c1nh s\u00e1ng s\u00e2n kh\u1ea5u</b> \u0111ang \u0111\u01b0\u1ee3c th\u1ef1c hi\u1ec7n, h\u1ea1n 15/12. ' + PEOPLE.huong + ' ph\u1ee5 tr\u00e1ch.')) };
            } },
          { label: L(lang, 'Lighting rental', 'Thu\u00ea thi\u1ebft b\u1ecb \u00e1nh s\u00e1ng'), type: 'expense',
            detail: L(lang, money(9200000, lang) + ', unpaid', money(9200000, lang) + ', ch\u01b0a tr\u1ea3'),
            next: function (l) {
              return { message: p(L(l,
                'The expense <b>Lighting rental</b> is ' + money(9200000, l) + ' and has not been paid yet. Payment is due on 17 Dec.',
                'Kho\u1ea3n chi <b>Thu\u00ea thi\u1ebft b\u1ecb \u00e1nh s\u00e1ng</b> l\u00e0 ' + money(9200000, l) + ' v\u00e0 ch\u01b0a \u0111\u01b0\u1ee3c thanh to\u00e1n. H\u1ea1n thanh to\u00e1n l\u00e0 17/12.')) };
            } }
        ]
      }
    };
  }

  function budget(lang) {
    var rows = [
      [L(lang, 'Venue', '\u0110\u1ecba \u0111i\u1ec3m'), 120000000, 96000000],
      [L(lang, 'Catering', 'Ti\u1ec7c v\u00e0 \u0111\u1ed3 u\u1ed1ng'), 162000000, 81000000],
      [L(lang, 'AV and stage', '\u00c2m thanh v\u00e0 s\u00e2n kh\u1ea5u'), 45000000, 27700000],
      [L(lang, 'Decoration', 'Trang tr\u00ed'), 38000000, 12500000]
    ];
    var html = '<h4>' + L(lang, 'Budget by category', 'Ng\u00e2n s\u00e1ch theo h\u1ea1ng m\u1ee5c') + '</h4>' +
      '<table><thead><tr><th>' + L(lang, 'Category', 'H\u1ea1ng m\u1ee5c') + '</th><th>' + L(lang, 'Planned', 'K\u1ebf ho\u1ea1ch') +
      '</th><th>' + L(lang, 'Spent', '\u0110\u00e3 chi') + '</th></tr></thead><tbody>';
    rows.forEach(function (row) {
      html += '<tr><td>' + row[0] + '</td><td>' + money(row[1], lang) + '</td><td>' + money(row[2], lang) + '</td></tr>';
    });
    html += '</tbody></table>' +
      p(L(lang, 'In total ' + money(217200000, lang) + ' of ' + money(365000000, lang) + ' is spent (about 60%). <b>' + money(147800000, lang) + '</b> is left.',
                'T\u1ed5ng c\u1ed9ng \u0111\u00e3 chi ' + money(217200000, lang) + ' tr\u00ean ' + money(365000000, lang) + ' (kho\u1ea3ng 60%). C\u00f2n l\u1ea1i <b>' + money(147800000, lang) + '</b>.'));
    return { message: html };
  }

  function askVague(lang) {
    return {
      message: p(L(lang,
        'Overall the event is on track: 46 of 61 tasks are done (75%), 11 are in progress and 4 are overdue. The next milestone is the venue walkthrough on 14 Dec.',
        'Nh\u00ecn chung s\u1ef1 ki\u1ec7n \u0111ang \u0111\u00fang ti\u1ebfn \u0111\u1ed9: 46/61 c\u00f4ng vi\u1ec7c \u0111\u00e3 xong (75%), 11 vi\u1ec7c \u0111ang l\u00e0m v\u00e0 4 vi\u1ec7c qu\u00e1 h\u1ea1n. C\u1ed9t m\u1ed1c ti\u1ebfp theo l\u00e0 bu\u1ed5i kh\u1ea3o s\u00e1t \u0111\u1ecba \u0111i\u1ec3m ng\u00e0y 14/12.')),
      options: {
        mode: 'suggested',
        question: L(lang, 'Or did you mean:', 'Ho\u1eb7c \u00fd b\u1ea1n l\u00e0:'),
        items: [
          { label: L(lang, 'Budget status', 'T\u00ecnh h\u00ecnh ng\u00e2n s\u00e1ch'), type: 'reading',
            detail: L(lang, 'Spent against plan, by category', '\u0110\u00e3 chi so v\u1edbi k\u1ebf ho\u1ea1ch, theo h\u1ea1ng m\u1ee5c'),
            next: budget },
          { label: L(lang, 'Overdue tasks', 'C\u00f4ng vi\u1ec7c qu\u00e1 h\u1ea1n'), type: 'reading',
            detail: L(lang, '4 tasks, 3 owners', '4 vi\u1ec7c, 3 ng\u01b0\u1eddi ph\u1ee5 tr\u00e1ch'),
            next: function (l) {
              return { message: p(L(l, 'Four tasks are overdue:', 'C\u00f3 b\u1ed1n c\u00f4ng vi\u1ec7c qu\u00e1 h\u1ea1n:')) + ul([
                L(l, 'Send the sponsor logo sheet to the printer - ' + PEOPLE.maiNguyen + ', was due 10 Dec', 'G\u1eedi b\u1ea3ng logo nh\u00e0 t\u00e0i tr\u1ee3 cho nh\u00e0 in - ' + PEOPLE.maiNguyen + ', h\u1ea1n 10/12'),
                L(l, 'Sign the catering contract - ' + PEOPLE.lan + ', was due 8 Dec', 'K\u00fd h\u1ee3p \u0111\u1ed3ng ti\u1ec7c - ' + PEOPLE.lan + ', h\u1ea1n 8/12'),
                L(l, 'Order stage backdrop - ' + PEOPLE.huong + ', was due 9 Dec', '\u0110\u1eb7t ph\u00f4ng s\u00e2n kh\u1ea5u - ' + PEOPLE.huong + ', h\u1ea1n 9/12'),
                L(l, 'Collect dietary needs from guests - ' + PEOPLE.lan + ', was due 7 Dec', 'Thu th\u1eadp y\u00eau c\u1ea7u \u0103n ki\u00eang c\u1ee7a kh\u00e1ch - ' + PEOPLE.lan + ', h\u1ea1n 7/12')
              ]) };
            } },
          { label: L(lang, 'Workload by person', 'Kh\u1ed1i l\u01b0\u1ee3ng theo t\u1eebng ng\u01b0\u1eddi'), type: 'reading',
            detail: L(lang, 'Who has the most open tasks', 'Ai \u0111ang c\u00f3 nhi\u1ec1u vi\u1ec7c ch\u01b0a xong nh\u1ea5t'),
            next: function (l) {
              return { message: p(L(l, 'Open tasks per person, most first:', 'S\u1ed1 vi\u1ec7c ch\u01b0a xong c\u1ee7a t\u1eebng ng\u01b0\u1eddi, nhi\u1ec1u nh\u1ea5t tr\u01b0\u1edbc:')) +
                '<ol><li>' + PEOPLE.maiTran + ' - 5</li><li>' + PEOPLE.huong + ' - 4</li><li>' + PEOPLE.lan + ' - 3</li><li>' + PEOPLE.minh + ' - 2</li></ol>' };
            } }
        ]
      }
    };
  }

  function askCatering(lang) {
    return {
      message: p(L(lang, 'I could not find anything called "cattering" in this event.',
                         'T\u00f4i kh\u00f4ng t\u00ecm th\u1ea5y m\u1ee5c n\u00e0o t\u00ean "cattering" trong s\u1ef1 ki\u1ec7n n\u00e0y.')),
      options: {
        mode: 'suggested',
        question: L(lang, 'Did you mean:', 'C\u00f3 ph\u1ea3i \u00fd b\u1ea1n l\u00e0:'),
        items: [
          { label: L(lang, 'Catering', 'Ti\u1ec7c v\u00e0 \u0111\u1ed3 u\u1ed1ng'), type: 'category',
            detail: L(lang, 'Budget category, 3 expenses', 'H\u1ea1ng m\u1ee5c ng\u00e2n s\u00e1ch, 3 kho\u1ea3n chi'),
            next: function (l) {
              return { message:
                p(L(l, 'The category <b>Catering</b> has ' + money(81000000, l) + ' spent of ' + money(162000000, l) + ' planned, in three expenses:',
                       'H\u1ea1ng m\u1ee5c <b>Ti\u1ec7c v\u00e0 \u0111\u1ed3 u\u1ed1ng</b> \u0111\u00e3 chi ' + money(81000000, l) + ' tr\u00ean k\u1ebf ho\u1ea1ch ' + money(162000000, l) + ', g\u1ed3m ba kho\u1ea3n chi:')) +
                ul([
                  L(l, 'Dinner buffet deposit - ', '\u0110\u1eb7t c\u1ecdc ti\u1ec7c buffet t\u1ed1i - ') + money(60000000, l),
                  L(l, 'Welcome drinks - ', '\u0110\u1ed3 u\u1ed1ng \u0111\u00f3n kh\u00e1ch - ') + money(14000000, l),
                  L(l, 'Staff meals - ', 'Su\u1ea5t \u0103n cho nh\u00e2n s\u1ef1 - ') + money(7000000, l)
                ]) };
            } }
        ]
      }
    };
  }

  // A pick answered by a second question: role first, then the person.
  function askCoordinator(lang) {
    return {
      message: p(L(lang, 'This event has two coordinator roles. Which one do you mean?',
                         'S\u1ef1 ki\u1ec7n n\u00e0y c\u00f3 hai vai tr\u00f2 \u0111i\u1ec1u ph\u1ed1i. B\u1ea1n mu\u1ed1n h\u1ecfi vai tr\u00f2 n\u00e0o?')),
      options: {
        mode: 'required',
        question: L(lang, 'Which coordinator role?', 'Vai tr\u00f2 \u0111i\u1ec1u ph\u1ed1i n\u00e0o?'),
        items: [
          { label: L(lang, 'Stage coordinator', '\u0110i\u1ec1u ph\u1ed1i s\u00e2n kh\u1ea5u'), type: 'role',
            detail: L(lang, '2 people', '2 ng\u01b0\u1eddi'),
            next: function (l) {
              return {
                message: p(L(l, 'Two people are stage coordinators. Which one do you want to know about?',
                                'C\u00f3 hai ng\u01b0\u1eddi l\u00e0 \u0111i\u1ec1u ph\u1ed1i s\u00e2n kh\u1ea5u. B\u1ea1n mu\u1ed1n bi\u1ebft v\u1ec1 ai?')),
                options: {
                  mode: 'required',
                  question: L(l, 'Which stage coordinator?', '\u0110i\u1ec1u ph\u1ed1i s\u00e2n kh\u1ea5u n\u00e0o?'),
                  items: [
                    { label: PEOPLE.huong, type: 'person',
                      detail: L(l, 'Main stage, 8 tasks', 'S\u00e2n kh\u1ea5u ch\u00ednh, 8 vi\u1ec7c'),
                      next: function (l2) {
                        return { message: p(L(l2,
                          '<b>' + PEOPLE.huong + '</b> coordinates the main stage. She has 8 tasks: 4 done, 3 in progress and 1 overdue (Order stage backdrop).',
                          '<b>' + PEOPLE.huong + '</b> \u0111i\u1ec1u ph\u1ed1i s\u00e2n kh\u1ea5u ch\u00ednh. Ch\u1ecb \u1ea5y c\u00f3 8 vi\u1ec7c: 4 \u0111\u00e3 xong, 3 \u0111ang l\u00e0m v\u00e0 1 qu\u00e1 h\u1ea1n (\u0110\u1eb7t ph\u00f4ng s\u00e2n kh\u1ea5u).')) };
                      } },
                    { label: PEOPLE.ducAnh, type: 'person',
                      detail: L(l, 'Backstage, 5 tasks', 'H\u1eadu tr\u01b0\u1eddng, 5 vi\u1ec7c'),
                      next: function (l2) {
                        return { message: p(L(l2,
                          '<b>' + PEOPLE.ducAnh + '</b> coordinates backstage. He has 5 tasks: 3 done and 2 in progress.',
                          '<b>' + PEOPLE.ducAnh + '</b> \u0111i\u1ec1u ph\u1ed1i h\u1eadu tr\u01b0\u1eddng. Anh \u1ea5y c\u00f3 5 vi\u1ec7c: 3 \u0111\u00e3 xong v\u00e0 2 \u0111ang l\u00e0m.')) };
                      } }
                  ]
                }
              };
            } },
          { label: L(lang, 'Guest coordinator', '\u0110i\u1ec1u ph\u1ed1i kh\u00e1ch m\u1eddi'), type: 'role',
            detail: L(lang, '1 person', '1 ng\u01b0\u1eddi'),
            next: function (l) {
              return { message: p(L(l,
                'The guest coordinator is <b>' + PEOPLE.lan + '</b>. She has 7 tasks, 5 of them done.',
                '\u0110i\u1ec1u ph\u1ed1i kh\u00e1ch m\u1eddi l\u00e0 <b>' + PEOPLE.lan + '</b>. Ch\u1ecb \u1ea5y c\u00f3 7 vi\u1ec7c, \u0111\u00e3 xong 5 vi\u1ec7c.')) };
            } }
        ]
      }
    };
  }

  // Six items, one very long label, one long unbroken word and one empty detail: a layout test.
  function askLayout(lang) {
    function echo(label) {
      return function (l) {
        return { message: p(L(l, 'Layout test: you picked <b>' + label + '</b>. There is nothing to look up.',
                                 'Ki\u1ec3m tra b\u1ed1 c\u1ee5c: b\u1ea1n \u0111\u00e3 ch\u1ecdn <b>' + label + '</b>. Kh\u00f4ng c\u00f3 g\u00ec \u0111\u1ec3 tra c\u1ee9u.')) };
      };
    }
    var labels = [
      L(lang, 'Coordinate the arrival, unloading, storage and return of all rented stage, lighting and sound equipment with the loading dock team of the venue',
              'Ph\u1ed1i h\u1ee3p v\u1edbi \u0111\u1ed9i b\u1ed1c x\u1ebfp c\u1ee7a \u0111\u1ecba \u0111i\u1ec3m v\u1ec1 vi\u1ec7c nh\u1eadn, d\u1ee1, l\u01b0u kho v\u00e0 tr\u1ea3 to\u00e0n b\u1ed9 thi\u1ebft b\u1ecb s\u00e2n kh\u1ea5u, \u00e1nh s\u00e1ng v\u00e0 \u00e2m thanh thu\u00ea ngo\u00e0i'),
      'Invoice_2026-12-AV-STAGE-LIGHTING-RENTAL-FINAL-v3_signed_copy.pdf',
      L(lang, 'Decoration', 'Trang tr\u00ed'),
      L(lang, 'Venue walkthrough', 'Kh\u1ea3o s\u00e1t \u0111\u1ecba \u0111i\u1ec3m'),
      L(lang, 'Stage coordinator', '\u0110i\u1ec1u ph\u1ed1i s\u00e2n kh\u1ea5u'),
      L(lang, 'Everything due this week', 'M\u1ecdi th\u1ee9 \u0111\u1ebfn h\u1ea1n trong tu\u1ea7n n\u00e0y')
    ];
    var details = [
      L(lang, 'Due 18 Dec, assigned to ' + PEOPLE.minh + ', depends on 3 other tasks', 'H\u1ea1n 18/12, giao cho ' + PEOPLE.minh + ', ph\u1ee5 thu\u1ed9c 3 vi\u1ec7c kh\u00e1c'),
      money(27700000, lang),
      '',
      L(lang, '14 Dec, 09:00', '14/12, 09:00'),
      L(lang, '2 people', '2 ng\u01b0\u1eddi'),
      L(lang, 'Tasks, payments and milestones from 14 to 20 Dec', 'C\u00f4ng vi\u1ec7c, kho\u1ea3n thanh to\u00e1n v\u00e0 c\u1ed9t m\u1ed1c t\u1eeb 14 \u0111\u1ebfn 20/12')
    ];
    var types = ['task', 'expense', 'category', 'milestone', 'role', 'reading'];
    return {
      message: p(L(lang, 'Six things match. Which one do you mean?', 'C\u00f3 s\u00e1u m\u1ee5c ph\u00f9 h\u1ee3p. B\u1ea1n mu\u1ed1n h\u1ecfi m\u1ee5c n\u00e0o?')),
      options: {
        mode: 'required',
        question: L(lang, 'Which item do you mean?', 'B\u1ea1n mu\u1ed1n h\u1ecfi m\u1ee5c n\u00e0o?'),
        items: labels.map(function (label, i) {
          return { label: label, detail: details[i], type: types[i], next: echo(label) };
        })
      }
    };
  }

  // Deliberately hostile HTML. The real server cleans its answers; this shows the page's own allowlist holds.
  function unsafeHtml(lang) {
    return { message:
      '<h3>' + L(lang, 'Sanitizer check', 'Ki\u1ec3m tra b\u1ed9 l\u1ecdc HTML') + '</h3>' +
      '<p onclick="window.__planzXss=1">' + L(lang, 'A paragraph with an onclick attribute, a ', 'M\u1ed9t \u0111o\u1ea1n v\u0103n c\u00f3 thu\u1ed9c t\u00ednh onclick, m\u1ed9t ') +
      '<a href="javascript:window.__planzXss=1">' + L(lang, 'javascript: link', 'li\u00ean k\u1ebft javascript:') + '</a>, ' +
      L(lang, 'a ', 'm\u1ed9t ') + '<a href="https://example.com/">' + L(lang, 'safe link', 'li\u00ean k\u1ebft an to\u00e0n') + '</a> ' +
      L(lang, 'and ', 'v\u00e0 ') + '<code>inline code</code>.</p>' +
      '<script>window.__planzXss=1</script>' +
      '<img src="x" onerror="window.__planzXss=1" alt="img">' +
      '<iframe src="https://example.com/"></iframe>' +
      '<style>body{display:none}</style>' +
      '<p><span style="position:fixed;top:0;left:0;right:0;bottom:0;background:red" class="x">' +
      L(lang, 'A span that asked to cover the page.', 'M\u1ed9t th\u1ebb span mu\u1ed1n ph\u1ee7 k\u00edn trang.') + '</span></p>' +
      '<table><thead><tr><th>' + L(lang, 'Sent', '\u0110\u00e3 g\u1eedi') + '</th><th>' + L(lang, 'Expected', 'K\u1ef3 v\u1ecdng') + '</th></tr></thead><tbody>' +
      '<tr><td>script, style, iframe, img</td><td>' + L(lang, 'removed', 'b\u1ecb lo\u1ea1i b\u1ecf') + '</td></tr>' +
      '<tr><td colspan="2" onmouseover="window.__planzXss=1">' + L(lang, 'A cell with colspan=2 and an onmouseover attribute', 'M\u1ed9t \u00f4 c\u00f3 colspan=2 v\u00e0 thu\u1ed9c t\u00ednh onmouseover') + '</td></tr>' +
      '</tbody></table>' +
      '<form action="https://example.com/"><input name="q" value="x"><button>' + L(lang, 'A form button, kept as plain text', 'N\u00fat trong form, ch\u1ec9 gi\u1eef l\u1ea1i ch\u1eef') + '</button></form>' };
  }

  function fallback(lang) {
    return { traceless: true, message:
      p(L(lang, 'This mock only knows a few scripted questions. Open <b>Examples</b> under the message box, or try one of these:',
                'B\u1ea3n gi\u1ea3 l\u1eadp n\u00e0y ch\u1ec9 bi\u1ebft v\u00e0i c\u00e2u h\u1ecfi c\u00f3 s\u1eb5n. M\u1edf <b>V\u00ed d\u1ee5</b> b\u00ean d\u01b0\u1edbi \u00f4 nh\u1eadp, ho\u1eb7c th\u1eed m\u1ed9t trong c\u00e1c c\u00e2u sau:')) +
      ul([
        L(lang, 'What is Mai working on?', 'Mai \u0111ang ph\u1ee5 tr\u00e1ch nh\u1eefng vi\u1ec7c g\u00ec?'),
        L(lang, 'How is the sound system going?', 'H\u1ec7 th\u1ed1ng \u00e2m thanh th\u1ebf n\u00e0o r\u1ed3i?'),
        L(lang, 'How much budget is left?', 'Ng\u00e2n s\u00e1ch c\u00f2n bao nhi\u00eau?')
      ]) };
  }

  // ---- routing

  // Diacritics are folded away so the keyword lists below stay plain ASCII.
  function fold(text) {
    return String(text).normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[\u0111\u0110]/g, 'd').toLowerCase().replace(/\s+/g, ' ').trim();
  }

  var VI_WORDS = /(^| )(nao|chua|la ai|bao nhieu|nhung|viec|kiem tra|ngan sach|chi phi|tinh hinh|khong|phu trach|he thong|phao hoa|dieu phoi)( |\?|$)/;

  // Keeps the conversation language for short inputs such as "2" or a name.
  function detectLang(text, current) {
    var folded = fold(text);
    if (VI_WORDS.test(folded)) return 'vi';
    if (/[a-z]{3,} [a-z]{2,}/.test(folded) && folded === String(text).toLowerCase().replace(/\s+/g, ' ').trim()) return 'en';
    return current || 'en';
  }

  var ROUTES = [
    [/unsafe html|sanitizer|html khong an toan/, unsafeHtml],
    [/layout test|bo cuc/, askLayout],
    [/coordinator|dieu phoi/, askCoordinator],
    [/cattering/, askCatering],
    [/firework|phao hoa/, askFireworks],
    [/sound system|am thanh/, askSound],
    [/budget|ngan sach/, budget],
    [/how are we doing|how is it going|tinh hinh/, askVague],
    [/(^|[^a-z])mai([^a-z]|$)/, askMai]
  ];

  function route(text) {
    var folded = fold(text);
    for (var i = 0; i < ROUTES.length; i++) {
      if (ROUTES[i][0].test(folded)) return ROUTES[i][1];
    }
    return fallback;
  }

  // "/429" and friends: one prompt per error status the client has to show.
  var ERRORS = {
    '401': { status: 401, body: { detail: 'Missing or invalid API key.' } },
    '403': { status: 403, body: { detail: 'This key is not allowed to read project 7.' } },
    // FastAPI sends validation errors as a list, not a string: the client must cope with both.
    '422': { status: 422, body: { detail: [{ type: 'string_too_long', loc: ['body', 'message'], msg: 'String should have at most 4000 characters' }] } },
    '429': { status: 429, headers: { 'Retry-After': '20' }, body: { detail: 'Too many requests. Try again in 20 seconds.' } },
    '500': { status: 500, body: { detail: 'Internal server error.' } },
    '503': { status: 503, body: { detail: 'The language model is not available right now. Please try again shortly.' } },
    // The shape app.py uses today for timeouts ({error, message}, no "detail").
    '504': { status: 504, delay: 1500, body: { error: 'request_timeout', message: 'The request took longer than 60 seconds. Please try again.' } }
  };

  // ---- request handling

  function randomId(prefix, length) {
    var hex = '';
    while (hex.length < length) hex += Math.floor(Math.random() * 16).toString(16);
    return prefix + hex;
  }

  function validate(body) {
    var problems = [];
    function bad(field, msg) { problems.push({ type: 'value_error', loc: ['body', field], msg: msg }); }
    if (!body || typeof body !== 'object' || Array.isArray(body)) return [{ type: 'json_invalid', loc: ['body'], msg: 'The body must be a JSON object' }];
    if (body.conversation_id !== null && typeof body.conversation_id !== 'string') bad('conversation_id', 'Input should be a string or null');
    if (typeof body.project_id !== 'string' || body.project_id === '') bad('project_id', 'Input should be a non-empty string');
    if (typeof body.user_id !== 'number' || Math.floor(body.user_id) !== body.user_id) bad('user_id', 'Input should be an integer');
    if (typeof body.message !== 'string') bad('message', 'Input should be a string');
    if (body.choice != null) {
      if (typeof body.choice !== 'object' || typeof body.choice.id !== 'string' || typeof body.choice.key !== 'string') {
        bad('choice', 'Input should be an object with string fields "id" and "key"');
      }
    } else if (typeof body.message === 'string' && body.message.trim() === '') {
      bad('message', 'The message is empty and no choice was sent');
    }
    return problems;
  }

  function same(a, b) {
    return String(a).normalize('NFC').toLowerCase().replace(/\s+/g, ' ').trim() ===
           String(b).normalize('NFC').toLowerCase().replace(/\s+/g, ' ').trim();
  }

  // Typing the number or the exact label counts as a pick. A label that two items share picks nothing.
  function matchTyped(open, text) {
    var byKey = open.items.filter(function (item) { return same(item.key, text); });
    if (byKey.length === 1) return byKey[0];
    var byLabel = open.items.filter(function (item) { return same(item.label, text); });
    return byLabel.length === 1 ? byLabel[0] : null;
  }

  function respond(conv, convId, result) {
    var options = null;
    conv.open = null;
    if (result.options) {
      var id = randomId('ch_', 6);
      var items = result.options.items.map(function (item, i) {
        return { key: String(i + 1), label: item.label, detail: item.detail || '', type: item.type, next: item.next };
      });
      conv.open = { id: id, items: items };
      options = {
        id: id,
        mode: result.options.mode,
        question: result.options.question,
        items: items.map(function (item) { return { key: item.key, label: item.label, detail: item.detail, type: item.type }; }),
        allow_text: true
      };
    }
    return { status: 200, body: {
      conversation_id: convId,
      message: result.message,
      trace_id: result.traceless ? null : nextTrace++,
      options: options
    } };
  }

  function handleChat(body) {
    var problems = validate(body);
    if (problems.length) return { status: 422, body: { detail: problems } };

    var text = body.message;
    var asked = /^\s*\/(\d{3})\s*$/.exec(text);
    // Checked before any state changes: a failed request must not use up the open options.
    if (!body.choice && asked && ERRORS[asked[1]]) return ERRORS[asked[1]];

    var convId = body.conversation_id || randomId('mock_', 10);
    var conv = conversations[convId] || (conversations[convId] = { lang: null, open: null });
    var open = conv.open;

    if (body.choice) {
      if (!open || open.id !== body.choice.id) {
        return { status: 409, body: { detail: 'This choice is no longer open: it was already used or it expired. Ask the question again.' } };
      }
      var chosen = open.items.filter(function (item) { return item.key === body.choice.key; })[0];
      if (!chosen) return { status: 422, body: { detail: 'choice.key "' + body.choice.key + '" is not one of the offered options.' } };
      return respond(conv, convId, chosen.next(conv.lang || 'en'));
    }

    // Options live for one turn only: any typed message closes them, matched or not.
    conv.open = null;
    if (open) {
      var typed = matchTyped(open, text);
      if (typed) return respond(conv, convId, typed.next(conv.lang || 'en'));
    }
    conv.lang = detectLang(text, conv.lang);
    return respond(conv, convId, route(text)(conv.lang));
  }

  function handle(url, init) {
    if (!/\/chat\/?$/.test(String(url).split('?')[0])) return { status: 404, body: { detail: 'Not Found' } };
    if (String(init.method || 'GET').toUpperCase() !== 'POST') return { status: 405, body: { detail: 'Method Not Allowed' } };
    var body;
    try { body = JSON.parse(init.body); }
    catch (err) { return { status: 422, body: { detail: [{ type: 'json_invalid', loc: ['body'], msg: 'JSON decode error' }] } }; }
    return handleChat(body);
  }

  function abortError() {
    try { return new DOMException('The request was aborted.', 'AbortError'); }
    catch (err) { var e = new Error('The request was aborted.'); e.name = 'AbortError'; return e; }
  }

  // Same signature as window.fetch for the one call the page makes.
  function mockFetch(url, init) {
    init = init || {};
    return new Promise(function (resolve, reject) {
      var signal = init.signal;
      if (signal && signal.aborted) { reject(abortError()); return; }
      var result;
      try { result = handle(url, init); }
      catch (err) { result = { status: 500, body: { detail: 'The mock itself failed: ' + (err && err.message ? err.message : err) } }; }
      var headers = { 'Content-Type': 'application/json' };
      Object.keys(result.headers || {}).forEach(function (name) { headers[name] = result.headers[name]; });
      var delay = result.delay || (MIN_DELAY_MS + Math.random() * (MAX_DELAY_MS - MIN_DELAY_MS));
      function onAbort() { clearTimeout(timer); reject(abortError()); }
      var timer = setTimeout(function () {
        if (signal) signal.removeEventListener('abort', onAbort);
        resolve(new Response(JSON.stringify(result.body), { status: result.status, headers: headers }));
      }, delay);
      if (signal) signal.addEventListener('abort', onAbort);
    });
  }

  // ---- examples shown on the empty state. Steps: say = type and send, pick = click item n,
  // repick = send the choice of the last answered options again (a stale choice).

  function one(en, vi) { return { en: [{ say: en }], vi: [{ say: vi }] }; }
  var MAI = { en: 'What is Mai working on?', vi: 'Mai \u0111ang ph\u1ee5 tr\u00e1ch nh\u1eefng vi\u1ec7c g\u00ec?' };

  var EXAMPLES = [
    { group: { en: 'Options', vi: 'L\u1ef1a ch\u1ecdn' }, items: [
      { title: { en: 'Shared first name', vi: 'Tr\u00f9ng t\u00ean' }, steps: one(MAI.en, MAI.vi) },
      { title: { en: 'Task or expense', vi: 'C\u00f4ng vi\u1ec7c hay chi ph\u00ed' }, steps: one('How is the sound system going?', 'H\u1ec7 th\u1ed1ng \u00e2m thanh th\u1ebf n\u00e0o r\u1ed3i?') },
      { title: { en: 'Nothing found', vi: 'Kh\u00f4ng t\u00ecm th\u1ea5y' }, steps: one('Are the fireworks ready?', 'Ph\u00e1o hoa \u0111\u00e3 chu\u1ea9n b\u1ecb xong ch\u01b0a?') },
      { title: { en: 'Vague question', vi: 'C\u00e2u h\u1ecfi chung chung' }, steps: one('How are we doing?', 'T\u00ecnh h\u00ecnh th\u1ebf n\u00e0o r\u1ed3i?') },
      { title: { en: 'One suggestion', vi: 'M\u1ed9t g\u1ee3i \u00fd' }, steps: one('How much did cattering cost?', 'Chi ph\u00ed cattering l\u00e0 bao nhi\u00eau?') },
      { title: { en: 'Two questions in a row', vi: 'Hai c\u00e2u h\u1ecfi li\u00ean ti\u1ebfp' }, steps: one('Who is the coordinator?', '\u0110i\u1ec1u ph\u1ed1i vi\u00ean l\u00e0 ai?') }
    ] },
    { group: { en: 'Typing instead of clicking', vi: 'G\u00f5 thay v\u00ec b\u1ea5m' }, items: [
      { title: { en: 'Type "2"', vi: 'G\u00f5 "2"' },
        steps: { en: [{ say: MAI.en }, { say: '2' }], vi: [{ say: MAI.vi }, { say: '2' }] } },
      { title: { en: 'Type the exact label', vi: 'G\u00f5 \u0111\u00fang t\u00ean' },
        steps: { en: [{ say: MAI.en }, { say: PEOPLE.maiLe }], vi: [{ say: MAI.vi }, { say: PEOPLE.maiLe }] } },
      { title: { en: 'Type something else', vi: 'G\u00f5 n\u1ed9i dung kh\u00e1c' },
        steps: { en: [{ say: MAI.en }, { say: 'How much budget is left?' }], vi: [{ say: MAI.vi }, { say: 'Ng\u00e2n s\u00e1ch c\u00f2n bao nhi\u00eau?' }] } }
    ] },
    { group: { en: 'Errors', vi: 'L\u1ed7i' }, items: [
      { title: { en: 'Pick, then pick again (409)', vi: 'Ch\u1ecdn r\u1ed3i ch\u1ecdn l\u1ea1i (409)' },
        steps: { en: [{ say: MAI.en }, { pick: 1 }, { repick: 1 }], vi: [{ say: MAI.vi }, { pick: 1 }, { repick: 1 }] } },
      { title: { en: '401', vi: '401' }, steps: one('/401', '/401') },
      { title: { en: '403', vi: '403' }, steps: one('/403', '/403') },
      { title: { en: '422', vi: '422' }, steps: one('/422', '/422') },
      { title: { en: '429 with Retry-After', vi: '429 k\u00e8m Retry-After' }, steps: one('/429', '/429') },
      { title: { en: '500', vi: '500' }, steps: one('/500', '/500') },
      { title: { en: '503', vi: '503' }, steps: one('/503', '/503') },
      { title: { en: '504', vi: '504' }, steps: one('/504', '/504') }
    ] },
    { group: { en: 'Layout and safety', vi: 'B\u1ed1 c\u1ee5c v\u00e0 an to\u00e0n' }, items: [
      { title: { en: 'Long label, six items', vi: 'T\u00ean d\u00e0i, s\u00e1u m\u1ee5c' }, steps: one('Layout test', 'Ki\u1ec3m tra b\u1ed1 c\u1ee5c') },
      { title: { en: 'Unsafe HTML', vi: 'HTML kh\u00f4ng an to\u00e0n' }, steps: one('Unsafe HTML test', 'Ki\u1ec3m tra HTML kh\u00f4ng an to\u00e0n') }
    ] }
  ];

  global.PlanzMock = {
    fetch: mockFetch,
    examples: EXAMPLES,
    event: EVENT
  };
})(window);
