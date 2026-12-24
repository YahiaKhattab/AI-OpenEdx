// The instructor's page in Studio: lectures, saved questions and settings.
function AdaptiveQuizStudio(runtime, element, initArgs) {
  var root = jQuery(element).find('#aq-studio')[0];
  var settings = initArgs;
  var lectures = [];
  var questionCounts = {};
  var topics = [];
  var lecture = null;            // the lecture in the form
  var questions = { page: 1, openId: null, editId: null, items: [] };
  var editing = null;            // the open form and what it held when it was last saved
  var afterDiscard = null;
  var reading = null;            // the request that reads a PDF, so Cancel can stop it
  var REASONS = {
    wrong_answer: 'the marked answer is wrong',
    unclear: 'the question is unclear',
    not_in_lecture: 'it is not in the lecture'
  };
  var LEVELS = ['Very easy', 'Easy', 'Medium', 'Hard', 'Very hard'];

  // ── Small helpers ──────────────────────────────────────────────────
  function $(sel) { return root.querySelector(sel); }

  function show(sel, isShown) { $(sel).classList.toggle('aq-hidden', !isShown); }

  function showText(sel, text) {
    $(sel).textContent = text || '';
    show(sel, !!text);
  }

  function count(number, word) { return number + ' ' + word + (number === 1 ? '' : 's'); }

  // el('p', { class: 'x' }, ['text', node]). Text is never read as HTML.
  function el(tag, attributes, children) {
    var node = document.createElement(tag);
    Object.keys(attributes || {}).forEach(function (name) {
      if (name === 'onclick') node.onclick = attributes[name];
      else if (attributes[name] !== undefined && attributes[name] !== null && attributes[name] !== false) node.setAttribute(name, attributes[name]);
    });
    [].concat(children === undefined ? [] : children).forEach(function (child) {
      if (child) node.append(child);
    });
    return node;
  }

  function button(text, onclick, label, kind) {
    return el('button', { type: 'button', class: (kind || 'aq-second-btn') + ' aq-small-btn', onclick: onclick, 'aria-label': label }, text);
  }

  function problem(text, retry) {
    return el('div', { class: 'aqs-empty', role: 'alert' }, [el('p', {}, text), button('Try again', retry)]);
  }

  // Studio saves the block after every request, so requests go one after another.
  // Always resolves with a reply that has "success", and "error" when it failed.
  var queue = Promise.resolve();
  function post(handler, payload, timeout, onStart) {
    queue = queue.then(function () {
      return new Promise(function (resolve) {
        var request = jQuery.ajax({
          type: 'POST', url: runtime.handlerUrl(element, handler),
          data: JSON.stringify(payload || {}), contentType: 'application/json', timeout: timeout || 30000,
          success: function (reply) { resolve(reply || { success: false, error: 'The server sent an empty reply.' }); },
          error: function (_, status) {
            resolve({ success: false, stopped: status === 'abort', error: 'The server did not answer. Please try again.' });
          }
        });
        if (onStart) onStart(request);
      });
    });
    return queue;
  }

  // ── Unsaved changes ────────────────────────────────────────────────
  function snapshot(form) {
    var values = [];
    new FormData(form).forEach(function (value, name) { if (typeof value === 'string') values.push([name, value.trim()]); });
    return JSON.stringify([values, form === $('#aqs-lecture-view') ? topics : null]);
  }

  function startEditing(form, isNew) { editing = { form: form, saved: isNew ? '' : snapshot(form) }; }

  function hasUnsavedChanges() { return !!editing && root.isConnected && snapshot(editing.form) !== editing.saved; }

  // Runs the action now, or after the instructor chose to discard the changes.
  function leave(action) {
    if (!hasUnsavedChanges()) {
      editing = null;
      show('#aqs-unsaved', false);
      action();
      return;
    }
    afterDiscard = action;
    show('#aqs-unsaved', true);
    $('#aqs-unsaved-keep').focus();
  }

  $('#aqs-unsaved-keep').onclick = function () {
    show('#aqs-unsaved', false);
    if (questions.asked) {  // a filter that was changed while a question was open
      ['lecture_id', 'status', 'search'].forEach(function (name) { filters.elements[name].value = questions.asked[name]; });
    }
    editing.form.querySelector('input:not([type="radio"]), textarea').focus();
  };
  $('#aqs-unsaved-discard').onclick = function () {
    editing = null;
    leave(afterDiscard);
  };
  window.addEventListener('beforeunload', function (event) {
    if (!hasUnsavedChanges()) return;
    event.preventDefault();
    event.returnValue = '';
  });

  // ── Tabs ───────────────────────────────────────────────────────────
  var TABS = ['lectures', 'questions', 'settings'];

  function openTab(name) {
    TABS.forEach(function (tab) {
      var isOpen = tab === name;
      $('#aqs-tab-' + tab).setAttribute('aria-selected', String(isOpen));
      $('#aqs-tab-' + tab).tabIndex = isOpen ? 0 : -1;
      show('#aqs-panel-' + tab, isOpen);
    });
    if (name === 'lectures') showLectures();
    if (name === 'questions') loadQuestions();
    if (name === 'settings') openSettings();
  }

  $('.aqs-tabs').onclick = function (event) {
    var tab = event.target.closest('[role="tab"]');
    if (tab && tab.getAttribute('aria-selected') !== 'true') leave(function () { openTab(tab.id.replace('aqs-tab-', '')); tab.focus(); });
  };
  $('.aqs-tabs').onkeydown = function (event) {
    var step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
    if (!step) return;
    var current = TABS.indexOf(event.target.id.replace('aqs-tab-', ''));
    $('#aqs-tab-' + TABS[(current + step + TABS.length) % TABS.length]).focus();
  };

  // ── Lectures: the list ─────────────────────────────────────────────
  function showLectureView(name) {
    ['lectures', 'source', 'lecture'].forEach(function (view) { show('#aqs-' + view + '-view', view === name); });
  }

  function showLectures(message) {
    showLectureView('lectures');
    loadLectures(message);
  }

  function loadLectures(message) {
    $('#aqs-lectures-course').textContent = 'Course ' + settings.course_id + '.';
    $('#aqs-lectures-status').textContent = message || (lectures.length ? '' : 'Loading…');
    return post('list_content_studio', { course_id: settings.course_id }).then(function (reply) {
      $('#aqs-lectures-status').textContent = message || '';
      if (!reply.success) {
        $('#aqs-lectures-list').replaceChildren(problem(reply.error, function () { loadLectures(); }));
        return;
      }
      lectures = reply.items;
      renderLectures();
      return post('list_bank_questions', { course_id: settings.course_id }).then(function (bank) {
        if (!bank.success) return;
        showCounts(bank);
        renderLectures();
      });
    });
  }

  function showCounts(bank) {
    questionCounts = bank.lectures;
    $('#aqs-tab-reports').textContent = bank.counts.reported ? bank.counts.reported + ' reported' : '';
  }

  function renderLectures() {
    if (!lectures.length) {
      $('#aqs-lectures-list').replaceChildren(el('p', { class: 'aqs-empty' }, 'No lectures yet. Add the first one from a PDF file or from text.'));
      return;
    }
    var focused = document.activeElement && document.activeElement.id;
    $('#aqs-lectures-list').replaceChildren.apply($('#aqs-lectures-list'), lectures.map(function (item) {
      var facts = ['Week ' + (item.week || '?'), count(item.topics.length, 'topic')];
      if (item.id in questionCounts) facts.push(count(questionCounts[item.id], 'question'));
      var toggle = button(item.active ? 'Hide' : 'Show', function () { toggleLecture(item); }, (item.active ? 'Hide ' : 'Show ') + item.title);
      toggle.id = 'aqs-toggle-' + item.id;
      return el('div', { class: 'aqs-item aqs-lecture' }, [
        el('div', { class: 'aqs-item-text' }, [
          el('strong', {}, item.title),
          el('span', { class: 'aqs-item-meta' }, [facts.join(' · '), !item.active && ' · ', !item.active && el('span', { class: 'aqs-tag' }, 'Hidden from students')])
        ]),
        el('div', { class: 'aq-row-actions' }, [
          button('Edit', function () { editLecture(item.id); }, 'Edit ' + item.title),
          button('Questions', function () { showQuestionsOf(item.id); }, 'Questions of ' + item.title),
          toggle
        ])
      ]);
    }));
    if (focused && focused.indexOf('aqs-toggle-') === 0 && root.querySelector('#' + CSS.escape(focused))) $('#' + CSS.escape(focused)).focus();
  }

  function toggleLecture(item) {
    var active = !item.active;
    post('toggle_content_item', { content_id: item.id, active: active }).then(function (reply) {
      if (reply.success) item.active = active;
      $('#aqs-lectures-status').textContent = !reply.success ? 'Nothing was changed. ' + reply.error
        : '“' + item.title + '” is ' + (active ? 'shown to' : 'hidden from') + ' students.';
      renderLectures();
    });
  }

  function editLecture(id) {
    $('#aqs-lectures-status').textContent = 'Opening the lecture…';
    post('get_content_item_studio', { content_id: id }).then(function (reply) {
      $('#aqs-lectures-status').textContent = reply.success ? '' : reply.error;
      if (reply.success) openLecture(reply.item);
    });
  }

  // ── Lectures: reading a PDF or text ────────────────────────────────
  function chosenSource() { return $('input[name="source"]:checked').value; }

  function setReading(text) {
    $('#aqs-reading').replaceChildren(el('span', { class: 'aq-inline-spinner', 'aria-hidden': 'true' }), text || '');
    show('#aqs-reading', !!text);
    $('#aqs-read').disabled = !!text;
  }

  $('#aqs-add-lecture').onclick = function () {
    $('#aqs-source-view').reset();
    $('#aqs-source-view').onchange();
    showLectureView('source');
    startEditing($('#aqs-source-view'));
    $('#aqs-source-title').focus();
  };

  $('#aqs-source-view').onchange = function () {
    show('#aqs-pdf-box', chosenSource() === 'pdf');
    show('#aqs-text-box', chosenSource() === 'text');
    showText('#aqs-source-error', '');
  };

  $('#aqs-source-cancel').onclick = function () {
    if (reading) reading.abort();
    leave(function () { showLectures(); $('#aqs-add-lecture').focus(); });
  };

  $('#aqs-source-view').onsubmit = function (event) {
    event.preventDefault();
    var file = $('#aqs-pdf').files[0];
    var text = $('#aqs-text').value.trim();
    showText('#aqs-source-error', '');
    if (chosenSource() === 'text') {
      if (text.length < 50) showText('#aqs-source-error', 'Please paste the lecture text first. A few words are not enough for questions.');
      else readLecture({ raw_text: text });
      return;
    }
    if (!file || !/\.pdf$/i.test(file.name)) {
      showText('#aqs-source-error', file ? 'This file is not a PDF.' : 'Please choose a PDF file first.');
      return;
    }
    setReading('Opening the file…');
    var reader = new FileReader();
    reader.onload = function () { readLecture({ pdf_base64: reader.result.split(',')[1] }); };
    reader.onerror = function () { setReading(''); showText('#aqs-source-error', 'Your browser could not open this file.'); };
    reader.readAsDataURL(file);
  };

  function readLecture(payload) {
    setReading('Reading the lecture. This can take up to a minute.');
    post('parse_pdf', payload, 60000, function (request) { reading = request; }).then(function (reply) {
      reading = null;
      setReading('');
      if (reply.stopped) return;
      if (!reply.success) { showText('#aqs-source-error', reply.error); return; }
      var found = reply.extracted;
      openLecture({
        title: found.suggested_title, week: found.suggested_week || 1, topics: found.topics,
        course_id: settings.course_id,
        course_name: lectures.length ? lectures[0].course_name : found.course_name,
        source_text: found.source_text, active: true
      }, reply.ai_failed
        ? 'The text was read, but the AI is busy. Please type the title and the topics yourself.'
        : 'Please check what the AI suggested, then save. ' + (found.summary || ''));
    });
  }

  // ── Lectures: the form ─────────────────────────────────────────────
  function openLecture(item, note) {
    var form = $('#aqs-lecture-view');
    lecture = item;
    form.reset();
    ['title', 'week', 'course_name', 'course_id', 'source_text'].forEach(function (name) {
      form.elements[name].value = item[name] || '';
    });
    topics = (item.topics || []).slice();
    renderTopics();
    $('#aqs-lecture-title').textContent = item.id ? 'Edit “' + item.title + '”' : 'Check the new lecture';
    showText('#aqs-lecture-note', note);
    showText('#aqs-lecture-error', '');
    show('#aqs-reassess-box', !!item.id);
    form.oninput();
    showLectureView('lecture');
    startEditing(form, !item.id);
    $('#aqs-lecture-title').focus();
  }

  $('#aqs-lecture-view').oninput = function () {
    var text = $('#aqs-source').value;
    $('#aqs-source-count').textContent = text.length.toLocaleString() + ' characters.';
    show('#aqs-text-changed', !!lecture.id && text.trim() !== (lecture.source_text || '').trim());
  };

  function renderTopics() {
    $('#aqs-topics').replaceChildren.apply($('#aqs-topics'), topics.map(function (topic, index) {
      return el('li', {}, [topic, button('Remove', function () {
        topics.splice(index, 1);
        renderTopics();
        $('#aqs-topic').focus();
      }, 'Remove topic ' + topic, 'aq-text-btn')]);
    }));
  }

  function addTopic() {
    var topic = $('#aqs-topic').value.trim();
    if (topic && topics.indexOf(topic) === -1) topics.push(topic);
    $('#aqs-topic').value = '';
    renderTopics();
  }

  $('#aqs-add-topic').onclick = function () { addTopic(); $('#aqs-topic').focus(); };
  $('#aqs-topic').onkeydown = function (event) {
    if (event.key !== 'Enter') return;
    event.preventDefault();
    addTopic();
  };

  $('#aqs-lecture-cancel').onclick = function () { leave(function () { showLectures(); $('#aqs-add-lecture').focus(); }); };

  // Marks the first field with a problem, says what is wrong and goes there.
  function complain(form, errorSel, checks) {
    form.querySelectorAll('[aria-invalid]').forEach(function (field) { field.removeAttribute('aria-invalid'); });
    var failed = checks.filter(function (check) { return !check[1]; })[0];
    showText(errorSel, failed && failed[2]);
    if (!failed) return false;
    failed[0].setAttribute('aria-invalid', 'true');
    failed[0].focus();
    return true;
  }

  root.addEventListener('input', function (event) {
    if (!event.target.hasAttribute('aria-invalid')) return;
    event.target.removeAttribute('aria-invalid');
    event.target.form.querySelector('.aq-side-error').classList.add('aq-hidden');
  });

  $('#aqs-lecture-view').onsubmit = function (event) {
    event.preventDefault();
    var form = event.target;
    var value = function (name) { return form.elements[name].value.trim(); };
    addTopic();  // one that was typed but not added yet
    if (complain(form, '#aqs-lecture-error', [
      [form.elements.title, value('title'), 'Please give the lecture a title.'],
      [form.elements.week, Number(value('week')) >= 1, 'Please enter the week as a number, starting at 1.'],
      [form.elements.course_name, value('course_name'), 'Please enter the course name.'],
      [form.elements.course_id, value('course_id'), 'Please enter the course ID.'],
      [$('#aqs-topic'), topics.length, 'Please add at least one topic.'],
      [form.elements.source_text, value('source_text').length >= 50, 'The lecture text is too short for questions.']
    ])) return;

    var save = $('#aqs-save-lecture');
    save.disabled = true;
    save.textContent = 'Saving…';
    post(lecture.id ? 'update_content_item' : 'save_content_item', {
      content_id: lecture.id, title: value('title'), week: Number(value('week')), topics: topics,
      course_id: value('course_id'), course_name: value('course_name'), source_text: value('source_text'),
      active: lecture.active !== false, require_reassessment: form.elements.require_reassessment.checked
    }).then(function (reply) {
      save.disabled = false;
      save.textContent = 'Save lecture';
      if (!reply.success) { showText('#aqs-lecture-error', reply.error); return; }
      editing = null;
      show('#aqs-unsaved', false);
      showLectures('“' + value('title') + '” was saved' + (value('course_id') === settings.course_id ? '.' : ' in course ' + value('course_id') + '.'));
      $('#aqs-add-lecture').focus();
    });
  };

  // ── Questions ──────────────────────────────────────────────────────
  var filters = $('#aqs-filters');
  var searchTimer = null;

  function showQuestionsOf(lectureId) {
    filters.reset();
    fillLectureFilter(lectureId);
    questions.page = 1;
    openTab('questions');
    $('#aqs-tab-questions').focus();
  }

  function fillLectureFilter(chosen) {
    $('#aqs-filter-lecture').replaceChildren.apply($('#aqs-filter-lecture'), [el('option', { value: '' }, 'All lectures')].concat(
      lectures.map(function (item) { return el('option', { value: item.id }, item.title); })));
    $('#aqs-filter-lecture').value = chosen || '';
  }

  function loadQuestions(message) {
    fillLectureFilter($('#aqs-filter-lecture').value);
    var asked = {
      course_id: settings.course_id, page: questions.page, lecture_id: filters.elements.lecture_id.value,
      status: filters.elements.status.value, search: filters.elements.search.value.trim()
    };
    questions.asked = asked;
    questions.editId = null;
    $('#aqs-questions-status').textContent = 'Loading…';
    return post('list_bank_questions', asked).then(function (reply) {
      if (questions.asked !== asked) return;  // the filters changed in the meantime
      $('#aqs-questions-status').textContent = '';
      show('#aqs-pages', reply.success && reply.pages > 1);
      if (!reply.success) {
        $('#aqs-questions-list').replaceChildren(problem(reply.error, function () { loadQuestions(); }));
        return;
      }
      showCounts(reply);
      questions.items = reply.questions;
      questions.page = reply.page;
      questions.isFiltered = !!(asked.lecture_id || asked.status || asked.search);
      $('#aqs-questions-status').textContent = (message ? message + ' ' : '') + count(reply.total, 'question') + (questions.isFiltered ? ' found.' : '.');
      $('#aqs-page-text').textContent = 'Page ' + reply.page + ' of ' + reply.pages;
      $('#aqs-page-back').disabled = reply.page === 1;
      $('#aqs-page-next').disabled = reply.page === reply.pages;
      renderQuestions();
    });
  }

  function reloadFromFirstPage() {
    leave(function () {
      questions.page = 1;
      questions.openId = null;
      loadQuestions();
    });
  }

  filters.onsubmit = function (event) { event.preventDefault(); };
  filters.onchange = function (event) { if (event.target.name !== 'search') reloadFromFirstPage(); };
  filters.elements.search.oninput = function () {
    window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(reloadFromFirstPage, 400);
  };

  function turnPage(step) {
    leave(function () {
      questions.page += step;
      questions.openId = null;
      loadQuestions().then(function () { focusQuestion(); });
    });
  }
  $('#aqs-page-back').onclick = function () { turnPage(-1); };
  $('#aqs-page-next').onclick = function () { turnPage(1); };

  function focusQuestion(id) {
    var head = $('.aqs-question-head' + (id ? '[data-id="' + CSS.escape(id) + '"]' : '')) || $('.aqs-question-head');
    if (head) head.focus();
  }

  function renderQuestions() {
    if (!questions.items.length) {
      $('#aqs-questions-list').replaceChildren(el('p', { class: 'aqs-empty' }, questions.isFiltered
        ? 'No question matches.'
        : 'No saved questions yet. They appear here when students practise.'));
      return;
    }
    $('#aqs-questions-list').replaceChildren.apply($('#aqs-questions-list'), questions.items.map(function (item) {
      var isOpen = item.id === questions.openId;
      return el('div', { class: 'aqs-item' }, [
        el('button', {
          type: 'button', class: 'aqs-question-head', 'data-id': item.id, 'aria-expanded': String(isOpen),
          onclick: function () { leave(function () { openQuestion(isOpen ? null : item.id, null, item.id); }); }
        }, [
          el('span', { class: 'aqs-item-text' }, [
            el('strong', {}, item.question),
            el('span', { class: 'aqs-item-meta' }, [
              [item.topic, LEVELS[item.difficulty - 1], 'Shown ' + count(item.times_shown, 'time')].join(' · '),
              item.edited && ' · Edited',
              item.hidden && ' · ', item.hidden && el('span', { class: 'aqs-tag' }, 'Hidden'),
              item.reports.length > 0 && ' · ', item.reports.length > 0 && el('span', { class: 'aqs-tag aqs-tag-warn' }, count(item.reports.length, 'report'))
            ])
          ]),
          el('span', { class: 'aqs-arrow', 'aria-hidden': 'true' })
        ]),
        isOpen && (item.id === questions.editId ? questionForm(item) : questionDetails(item))
      ]);
    }));
  }

  function openQuestion(id, editId, focusId) {
    questions.openId = id;
    questions.editId = editId;
    renderQuestions();
    if (editId) {
      startEditing($('.aqs-question-form'));
      $('#aqs-q-text').focus();
    } else {
      focusQuestion(focusId);
    }
  }

  function changeQuestion(handler, payload, message) {
    $('#aqs-questions-status').textContent = 'Saving…';
    return post(handler, payload).then(function (reply) {
      if (!reply.success) {
        $('#aqs-questions-status').textContent = 'Nothing was changed. ' + reply.error;
        return reply;
      }
      editing = null;
      show('#aqs-unsaved', false);
      return loadQuestions(message).then(function () { focusQuestion(payload.question_id); return reply; });
    });
  }

  function questionDetails(item) {
    var reasons = Object.keys(REASONS).filter(function (reason) { return item.reports.indexOf(reason) !== -1; });
    return el('div', { class: 'aqs-question-body' }, [
      reasons.length > 0 && el('div', { class: 'aqs-reports' }, [
        el('strong', {}, 'Reported by students'),
        el('p', {}, reasons.map(function (reason) {
          return count(item.reports.filter(function (given) { return given === reason; }).length, 'student') + ': ' + REASONS[reason];
        }).join('. ') + '.')
      ]),
      el('ul', { class: 'aqs-answers' }, ['A', 'B', 'C', 'D'].map(function (letter) {
        var isRight = letter === item.correct_answer;
        return el('li', { class: isRight ? 'is-right' : null }, [el('b', {}, letter), el('span', {}, item.options[letter]), isRight && el('em', {}, 'Right answer')]);
      })),
      el('div', {}, [el('strong', {}, 'Explanation'), el('p', {}, item.explanation)]),
      el('div', { class: 'aqs-actions' }, [
        button('Edit question', function () { openQuestion(item.id, item.id); }),
        button(item.hidden ? 'Show to students' : 'Hide from students', function () {
          changeQuestion('set_bank_question_visibility', { question_id: item.id, hidden: !item.hidden },
            item.hidden ? 'Students can get this question again.' : 'Students will not get this question any more.');
        }),
        reasons.length > 0 && button('The question is fine', function () {
          changeQuestion('resolve_bank_reports', { question_id: item.id }, 'The reports were closed.');
        })
      ])
    ]);
  }

  function questionForm(item) {
    function area(id, name, label, rows) {
      var field = el('textarea', { id: id, name: name, rows: rows });
      field.value = item[name];
      return el('div', { class: 'aqs-field' }, [el('label', { for: id }, label), field]);
    }
    var form = el('form', { class: 'aqs-question-body aqs-question-form', novalidate: '' }, [
      area('aqs-q-text', 'question', 'Question', 3),
      el('fieldset', { class: 'aqs-field' }, [
        el('legend', {}, [el('strong', {}, 'Answers'), el('span', { class: 'aqs-hint' }, ' Mark the right one.')])
      ].concat(['A', 'B', 'C', 'D'].map(function (letter) {
        return el('div', { class: 'aqs-option' }, [
          el('label', {}, [
            el('input', { type: 'radio', name: 'correct_answer', value: letter, checked: letter === item.correct_answer && '', 'aria-label': letter + ' is the right answer' }),
            letter
          ]),
          el('input', { type: 'text', name: letter, value: item.options[letter], 'aria-label': 'Answer ' + letter, autocomplete: 'off' })
        ]);
      }))),
      area('aqs-q-explanation', 'explanation', 'Explanation', 4),
      el('p', { class: 'aqs-hint' }, 'Students who had this question before will not get it again.'),
      el('p', { class: 'aq-side-error aq-hidden', id: 'aqs-q-error', role: 'alert' }),
      el('div', { class: 'aqs-actions' }, [
        el('button', { type: 'submit', class: 'aq-main-btn aq-small-btn' }, 'Save question'),
        button('Cancel', function () { leave(function () { openQuestion(item.id, null, item.id); }); })
      ])
    ]);
    form.onsubmit = function (event) {
      event.preventDefault();
      var fields = form.elements;
      var options = {};
      ['A', 'B', 'C', 'D'].forEach(function (letter) { options[letter] = fields[letter].value.trim(); });
      var texts = Object.keys(options).map(function (letter) { return options[letter].toLowerCase(); });
      if (complain(form, '#aqs-q-error', [
        [fields.question, fields.question.value.trim().length >= 5, 'Please write the question.']
      ].concat(['A', 'B', 'C', 'D'].map(function (letter, index) {
        return [fields[letter], texts[index] && texts.indexOf(texts[index]) === index,
          texts[index] ? 'Two answers are the same.' : 'Please fill in answer ' + letter + '.'];
      })).concat([[fields.explanation, fields.explanation.value.trim().length >= 5, 'Please explain the right answer.']]))) return;

      var save = form.querySelector('[type="submit"]');
      save.disabled = true;
      changeQuestion('update_bank_question', {
        question_id: item.id, question: fields.question.value.trim(), options: options,
        correct_answer: fields.correct_answer.value, explanation: fields.explanation.value.trim()
      }, 'The question was saved.').then(function (reply) {
        save.disabled = false;
        if (!reply.success) showText('#aqs-q-error', reply.error);
      });
    };
    return form;
  }

  // ── Settings ───────────────────────────────────────────────────────
  var settingsForm = $('#aqs-settings');
  var SETTINGS = ['display_name', 'max_questions', 'course_id', 'backend_url'];

  if (settings.address_is_fixed) {
    settingsForm.elements.backend_url.disabled = true;
    $('#aqs-set-url-hint').textContent = 'Set by the administrator for the whole site.';
  }

  function openSettings() {
    SETTINGS.forEach(function (name) { settingsForm.elements[name].value = settings[name]; });
    $('#aqs-settings-status').textContent = '';
    complain(settingsForm, '#aqs-settings-error', []);
    startEditing(settingsForm);
  }

  settingsForm.oninput = function () { $('#aqs-settings-status').textContent = ''; };
  settingsForm.onsubmit = function (event) {
    event.preventDefault();
    var values = {};
    SETTINGS.forEach(function (name) { values[name] = settingsForm.elements[name].value.trim(); });
    values.max_questions = Number(values.max_questions);
    values.backend_url = values.backend_url.replace(/\/+$/, '');
    if (complain(settingsForm, '#aqs-settings-error', [
      [settingsForm.elements.display_name, values.display_name, 'Please enter a title.'],
      [settingsForm.elements.max_questions, values.max_questions >= 1 && values.max_questions <= 50 && values.max_questions % 1 === 0, 'Please enter a number from 1 to 50.'],
      [settingsForm.elements.course_id, values.course_id, 'Please enter the course ID.'],
      [settingsForm.elements.backend_url, /^https?:\/\/[^\s/]+/.test(values.backend_url), 'The address must start with http:// or https://.']
    ])) return;
    $('#aqs-save-settings').disabled = true;
    var changed = Object.assign({}, values);
    if (settings.address_is_fixed) delete changed.backend_url;
    post('studio_submit', changed).then(function (reply) {
      $('#aqs-save-settings').disabled = false;
      if (!reply.success) { showText('#aqs-settings-error', reply.error); return; }
      if (values.course_id !== settings.course_id) lectures = [];
      settings = Object.assign({}, settings, values);
      startEditing(settingsForm);
      show('#aqs-unsaved', false);
      $('#aqs-settings-status').textContent = 'Saved.';
      $('.aqs-name').textContent = values.display_name;
    });
  };

  $('.aqs-name').textContent = settings.display_name || 'Adaptive quiz';
  openTab('lectures');
}
