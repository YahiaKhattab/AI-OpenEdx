// === Behavior tracker loader ===
(function () {
  if (window.__edxTrackerInjected) return;
  window.__edxTrackerInjected = true;

  // Username comes from main.html on legacy pages; in the MFE iframe we fall back to a generic id.
  if (!window.OPENEDX_USERNAME) {
    try {
      window.OPENEDX_USERNAME =
        (window.parent && window.parent.OPENEDX_USERNAME) ||
        document.cookie.match(/edx-user-info=.*?\054 "username":"([^"]+)/)?.[1] ||
        "anonymous";
    } catch (e) {
      window.OPENEDX_USERNAME = "anonymous";
    }
  }

  var s = document.createElement("script");
  s.src = "http://localhost:8100/tracker.js";
  s.async = true;
  (document.head || document.documentElement).appendChild(s);
})();

function AdaptiveQuizXBlock(runtime, element, initArgs) {
  var LONG_TIME_CONTEXT_THRESHOLD_MS = 90 * 1000;
  var SHORT_READING_SLIP_THRESHOLD_MS = 6 * 1000;

  var MAX_Q = initArgs.max_questions || 10;
  var settings = initArgs.settings || { answer_mode: 'check', ask_confidence: true, appearance: 'auto' };
  var DISPLAY_NAME = initArgs.display_name || 'GUC StudyPath';

  var urlStart = runtime.handlerUrl(element, 'start_session');
  var urlSubmit = runtime.handlerUrl(element, 'submit_answer');
  var urlSubmitRecovery = runtime.handlerUrl(element, 'submit_recovery_answer');
  var urlExplain = runtime.handlerUrl(element, 'explain_simpler');
  var urlReport = runtime.handlerUrl(element, 'report_question');
  var urlStepByStep = runtime.handlerUrl(element, 'explain_step_by_step');
  var urlConceptBridge = runtime.handlerUrl(element, 'concept_bridge');
  var urlSimilar = runtime.handlerUrl(element, 'similar_question');
  var urlStartRecovery = runtime.handlerUrl(element, 'start_recovery_step');
  var urlPracticeRecovery = runtime.handlerUrl(element, 'practice_recovery_step');
  var urlDeclineRecovery = runtime.handlerUrl(element, 'decline_recovery_step');
  var urlProgress = runtime.handlerUrl(element, 'get_progress');
  var urlGetContent = runtime.handlerUrl(element, 'get_content');
  var urlGetCourses = runtime.handlerUrl(element, 'get_courses');
  var urlSessionHistory = runtime.handlerUrl(element, 'get_session_history');
  var urlSessionDetail = runtime.handlerUrl(element, 'get_session_detail');
  var urlMistakeJournal = runtime.handlerUrl(element, 'get_mistake_journal');
  var urlMistakeReview = runtime.handlerUrl(element, 'get_mistake_review');
  var urlGetDiagQ = runtime.handlerUrl(element, 'get_diagnostic_question');
  var urlSubmitDiagA = runtime.handlerUrl(element, 'submit_diagnostic_answer');
  var urlCompleteDiag = runtime.handlerUrl(element, 'complete_diagnostic_item');
  var urlFinalizeSession = runtime.handlerUrl(element, 'finalize_session');
  var urlGetResumableSession = runtime.handlerUrl(element, 'get_resumable_session');
  var urlResumeSession = runtime.handlerUrl(element, 'resume_session');
  var urlSaveSettings = runtime.handlerUrl(element, 'save_settings');
  var urlRetireResumableSession = runtime.handlerUrl(element, 'retire_resumable_session');

  var state = {
    currentQuestion: null,
    answered: false,
    questionStart: null,
    questionsSeenSoFar: initArgs.questions_seen || 0,
    sessionScore: initArgs.session_score || 0,
    lastTopic: '—',
    level: null,
    lastDifficulty: 3,
    maxQuestionsCurrent: initArgs.max_questions || 10,
    dashboardOrigin: 'start',
    historyOrigin: 'start',
    historySessions: [],
    historyShown: 0,
    explainSimplerPending: false,
    stepByStepExplanationPending: false,
    conceptBridgePending: false,
    recoveryStartPending: false,
    lastFeedbackContext: null,
    lastAnswerMeta: null,
    pendingAnswerKey: null,
    pendingTimeSpentMs: null,
    selectedConfidence: null,
    chosenKey: null,
    chosenAt: null,
    workedExamplePrimer: null,
    readingExplanation: false,
    explanationUtterance: null
  };

  var diagState = {
    items: [],    // [{content_id, title, topics, source_version, ...}]
    totalItems: 0,
    itemIndex: 0,
    questionIndex: 0,
    totalQuestions: 3,
    answered: false,
    questionStart: null,
    chosenKey: null,
    chosenAt: null,
    summaryPerItem: {},    // content_id → {title, correct, total, baseline, label, topicMasteries}
  };

  function getDiagnosticTargetForItem(item) {
    return parseInt((item && item.diagnostic_target_questions) || 0, 10) || 0;
  }

  function getDiagnosticTotalPlannedQuestions() {
    return diagState.items.reduce(function (sum, item) {
      return sum + getDiagnosticTargetForItem(item);
    }, 0);
  }

  function $(sel) { return element.querySelector(sel); }

  function supportsSpeechSynthesis() {
    return !!(window.speechSynthesis && window.SpeechSynthesisUtterance);
  }

  function cleanSpeechPart(text) {
    return String(text || '').replace(/\s+/g, ' ').trim();
  }

  function getCurrentExplanationSpeechText() {
    var expEl = $('#aq-explanation');
    if (!expEl) return '';
    var title = expEl.querySelector('.aq-explanation-title');
    return [cleanSpeechPart(title && title.textContent), cleanSpeechPart(expEl.getAttribute('data-explanation-body'))]
      .filter(Boolean).join('. ');
  }

  function updateReadAloudButtonState() {
    var btn = $('#aq-btn-read-explanation');
    if (!btn) return;

    if (!supportsSpeechSynthesis()) {
      btn.classList.add('aq-hidden');
      btn.disabled = true;
      btn.title = 'Read aloud is not supported in this browser.';
      return;
    }

    btn.classList.remove('aq-hidden');
    btn.disabled = !cleanSpeechPart(getCurrentExplanationSpeechText());
    btn.textContent = state.readingExplanation ? 'Stop reading' : 'Read aloud';
    btn.setAttribute('aria-pressed', state.readingExplanation ? 'true' : 'false');
    btn.title = state.readingExplanation ? 'Stop reading this explanation' : 'Read this explanation aloud';
    btn.onclick = handleExplanationReadAloud;
  }

  function stopExplanationReadAloud() {
    if (supportsSpeechSynthesis()) {
      window.speechSynthesis.cancel();
    }
    state.readingExplanation = false;
    state.explanationUtterance = null;
    updateReadAloudButtonState();
  }

  function handleExplanationReadAloud() {
    if (!supportsSpeechSynthesis()) {
      updateReadAloudButtonState();
      return;
    }

    if (state.readingExplanation) {
      stopExplanationReadAloud();
      return;
    }

    var text = getCurrentExplanationSpeechText();
    if (!text) {
      updateReadAloudButtonState();
      return;
    }

    window.speechSynthesis.cancel();
    var utterance = new window.SpeechSynthesisUtterance(text);
    state.explanationUtterance = utterance;
    state.readingExplanation = true;
    utterance.onend = function () {
      if (state.explanationUtterance === utterance) {
        state.readingExplanation = false;
        state.explanationUtterance = null;
        updateReadAloudButtonState();
      }
    };
    utterance.onerror = utterance.onend;
    window.speechSynthesis.speak(utterance);
    updateReadAloudButtonState();
  }

  var SCREENS = ['start', 'help', 'loading', 'diagnostic', 'diagnostic-results', 'question', 'worked-example', 'results', 'dashboard', 'history', 'review'];

  function showScreen(name) {
    if (name !== 'question' && state.readingExplanation) {
      stopExplanationReadAloud();
    }
    closeSettings();
    SCREENS.forEach(function (s) {
      var el = element.querySelector('#aq-screen-' + s);
      if (el) el.classList.toggle('aq-hidden', s !== name);
    });
    window.clearTimeout(state.slowTimer);
  }

  // Moves the keyboard and the screen reader to new content, and scrolls to it if needed.
  function focusOn(sel) {
    var el = $(sel);
    if (el) el.focus();
  }

  function showMessage(sel, message) {
    var el = $(sel);
    if (!el) return;
    el.textContent = message || '';
    el.classList.toggle('aq-hidden', !message);
  }

  // ── Settings ───────────────────────────────────────────────────────
  function settingsButtons() {
    return Array.prototype.slice.call(element.querySelectorAll('[data-aq-settings]'));
  }

  function openSettings() {
    var form = $('#aq-settings');
    if (!form) return;
    form.elements.answer_mode.value = settings.answer_mode;
    form.elements.ask_confidence.checked = settings.ask_confidence;
    form.elements.appearance.value = settings.appearance;
    showMessage('#aq-settings-status', '');
    form.classList.remove('aq-hidden');
    settingsButtons().forEach(function (btn) {
      btn.setAttribute('aria-expanded', 'true');
      // Headers differ in height, so the panel opens right under the visible button.
      if (btn.offsetParent) {
        form.style.top = Math.round(btn.getBoundingClientRect().bottom - $('#aq-root').getBoundingClientRect().top + 6) + 'px';
      }
    });
    focusOn('#aq-settings-title');
  }

  function closeSettings(returnFocus) {
    var form = $('#aq-settings');
    if (!form || form.classList.contains('aq-hidden')) return;
    form.classList.add('aq-hidden');
    settingsButtons().forEach(function (btn) {
      btn.setAttribute('aria-expanded', 'false');
      if (returnFocus && btn.offsetParent) btn.focus();
    });
  }

  function saveSettings() {
    var form = $('#aq-settings');
    settings = {
      answer_mode: form.elements.answer_mode.value,
      ask_confidence: form.elements.ask_confidence.checked,
      appearance: form.elements.appearance.value
    };
    applyAppearance();
    if (!settings.ask_confidence) state.selectedConfidence = null;
    renderAsk();
    renderDiagnosticAsk();
    jQuery.ajax({
      type: 'POST', url: urlSaveSettings,
      data: JSON.stringify(settings), contentType: 'application/json',
      success: function (data) {
        showMessage('#aq-settings-status', data && data.success
          ? 'Saved for all your quizzes.'
          : 'In use now, but it could not be saved for next time.');
      },
      error: function () { showMessage('#aq-settings-status', 'In use now, but it could not be saved for next time.'); }
    });
  }

  // ── Level line ─────────────────────────────────────────────────────
  // One line for both mastery and difficulty. startsAt is the mastery, in percent, from
  // which select_difficulty() in the backend picks that difficulty (a test compares them).
  var LEVELS = [
    { name: 'Very easy', startsAt: 0 },
    { name: 'Easy', startsAt: 48 },
    { name: 'Medium', startsAt: 61 },
    { name: 'Hard', startsAt: 73 },
    { name: 'Very hard', startsAt: 86 }
  ];

  function levelIndex(pct) {
    var index = 0;
    LEVELS.forEach(function (level, i) { if (pct >= level.startsAt) index = i; });
    return index;
  }

  function levelBarHtml(now, before) {
    var current = levelIndex(now);
    function percent(value) { return Math.max(0, Math.min(100, value)) + '%'; }
    var zones = '';
    LEVELS.forEach(function (level, i) {
      var end = i + 1 < LEVELS.length ? LEVELS[i + 1].startsAt : 100;
      var width = ' style="width:' + (end - level.startsAt) + '%"';
      zones += '<span' + width + (i === current ? ' class="is-current"' : '') + '></span>';
    });
    var change = typeof before === 'number' && before !== now
      ? '<span class="aq-level-moved ' + (now > before ? 'is-up' : 'is-down') + '" style="left:' +
        percent(Math.min(now, before)) + ';width:' + percent(Math.abs(now - before)) + '"></span>'
      : '';
    return '<div class="aq-level-zones">' + zones + '</div>' + change +
      '<span class="aq-level-mark" style="left:' + percent(now) + '"></span>';
  }

  // The bar with the names of this level, the next one and the last one.
  function levelLineHtml(now, before) {
    var current = levelIndex(now);
    var names = LEVELS.map(function (level, i) {
      var end = i + 1 < LEVELS.length ? LEVELS[i + 1].startsAt : 100;
      var isNamed = i === current || i === current + 1 || i === LEVELS.length - 1;
      return '<span style="width:' + (end - level.startsAt) + '%"' + (i === current ? ' class="is-current"' : '') + '>' +
        (isNamed ? level.name : '') + '</span>';
    }).join('');
    return levelBarHtml(now, before) + '<div class="aq-level-names">' + names + '</div>';
  }

  function nextLevelText(pct) {
    var next = LEVELS[levelIndex(pct) + 1];
    return next ? next.name + ' questions start at ' + next.startsAt + '%.' : '';
  }

  // level: { now, before, change } in percent. Without a level, the line stays hidden.
  function renderLevel(level, text) {
    var box = $('#aq-level');
    if (!box) return;
    box.classList.toggle('aq-hidden', !level);
    if (!level) return;

    $('#aq-level-now').textContent = level.now + '%';
    var changeEl = $('#aq-level-change');
    changeEl.textContent = level.change || '';
    changeEl.className = level.change && level.change.charAt(0) === '+' ? 'is-up' : 'is-down';
    $('#aq-level-line').innerHTML = levelLineHtml(level.now, level.before);
    $('#aq-level-text').textContent = text;
  }

  function renderLevelBeforeAnswer(question) {
    if (typeof question.topic_mastery !== 'number') {
      state.level = null;
      renderLevel(null);
      return;
    }
    var now = Math.round(question.topic_mastery * 100);
    state.level = now;
    if (question.is_recovery_step) {
      renderLevel({ now: now }, 'This is practice only. It does not change your level.');
      return;
    }
    var difficulty = Math.max(1, Math.min(5, question.difficulty || 3)) - 1;
    var fit = difficulty === levelIndex(now)
      ? ', which fits your level. '
      : difficulty > levelIndex(now) ? ', a step above your level. ' : ', a step below your level. ';
    var name = LEVELS[difficulty].name.toLowerCase();
    renderLevel({ now: now },
      'This is ' + (name === 'easy' ? 'an ' : 'a ') + name + ' question' + fit + nextLevelText(now));
  }

  function renderLevelAfterAnswer(data) {
    if (data.recovery_step_result || typeof data.updated_mastery !== 'number') return;

    var now = Math.round(data.updated_mastery * 100);
    if (typeof data.mastery_change !== 'number') {
      renderLevel({ now: now }, nextLevelText(now));
      return;
    }
    // Compare the rounded values, so the change always agrees with the numbers shown.
    var before = Math.round((data.updated_mastery - data.mastery_change) * 100);
    var points = Math.abs(now - before) || Math.abs(data.mastery_change * 100).toFixed(1);
    var sign = data.mastery_change > 0 ? '+' : data.mastery_change < 0 ? '−' : '';
    var text = data.mastery_reason || '';
    if (levelIndex(now) > levelIndex(before)) {
      text += ' You reached the ' + LEVELS[levelIndex(now)].name.toLowerCase() + ' level.';
    } else if (!text) {
      text = nextLevelText(now);
    }
    renderLevel({ now: now, before: before, change: sign ? sign + points + '%' : '' }, text.trim());
  }

  // ── Answer choices, shared by the quiz and the starting-level questions ──
  function renderOptions(prefix, options, onChoose) {
    ['A', 'B', 'C', 'D'].forEach(function (key) {
      var btn = $(prefix + key);
      if (!btn) return;
      btn.querySelector('.aq-opt-text').textContent = options[key] || '';
      btn.querySelector('.aq-opt-note').textContent = '';
      btn.className = 'aq-opt';
      btn.disabled = false;
      btn.setAttribute('aria-pressed', 'false');
      btn.onclick = function () { onChoose(key); };
    });
  }

  function markChosen(prefix, chosenKey) {
    ['A', 'B', 'C', 'D'].forEach(function (key) {
      var btn = $(prefix + key);
      if (!btn) return;
      btn.classList.toggle('selected', key === chosenKey);
      btn.setAttribute('aria-pressed', key === chosenKey ? 'true' : 'false');
    });
  }

  function lockOptions(prefix, isLocked) {
    ['A', 'B', 'C', 'D'].forEach(function (key) {
      var btn = $(prefix + key);
      if (btn) btn.disabled = isLocked;
    });
  }

  function markResult(prefix, chosenKey, correctKey) {
    ['A', 'B', 'C', 'D'].forEach(function (key) {
      var btn = $(prefix + key);
      if (!btn) return;
      btn.classList.remove('selected');
      btn.classList.toggle('correct', key === correctKey);
      btn.classList.toggle('incorrect', key === chosenKey && key !== correctKey);
      btn.classList.toggle('is-other', key !== chosenKey && key !== correctKey);
      btn.querySelector('.aq-opt-note').textContent = key === chosenKey
        ? 'Your answer'
        : key === correctKey ? 'Correct answer' : '';
    });
  }

  function renderVerdict(boxSel, titleSel, isCorrect, title) {
    var box = $(boxSel);
    box.classList.toggle('is-correct', isCorrect);
    box.classList.toggle('is-wrong', !isCorrect);
    box.classList.remove('aq-hidden');
    $(titleSel).textContent = title || (isCorrect ? 'Correct' : 'Not quite');
  }

  function renderSteps(sel, done, total) {
    var wrap = $(sel);
    if (!wrap) return;
    var html = '';
    for (var i = 0; i < total; i += 1) {
      html += '<span class="' + (i < done ? 'is-done' : i === done ? 'is-current' : '') + '"></span>';
    }
    wrap.innerHTML = html;
  }

  function renderCheckButton(sel, chosenKey, isSending) {
    var btn = $(sel);
    if (!btn) return;
    btn.disabled = !chosenKey || isSending;
    btn.textContent = isSending ? 'Checking…' : chosenKey ? 'Check answer' : 'Choose an answer';
    btn.classList.toggle('aq-hidden', settings.answer_mode === 'instant' && !chosenKey);
  }

  function setLoading(message) {
    showScreen('loading');
    $('#aq-loading-msg').textContent = message || 'Loading…';
    $('#aq-loading-slow').classList.add('aq-hidden');
    state.slowTimer = window.setTimeout(function () { $('#aq-loading-slow').classList.remove('aq-hidden'); }, 10000);
  }

  // ── Talking to the server ──────────────────────────────────────────
  // Resolves with the reply, or with null when the call failed, so callers handle one case.
  function post(url, payload, timeout) {
    return new Promise(function (resolve) {
      jQuery.ajax({
        type: 'POST', url: url,
        data: JSON.stringify(payload || {}), contentType: 'application/json',
        timeout: timeout || 0,
        success: function (data) { resolve(data && data.success !== false ? data : null); },
        error: function () { resolve(null); }
      });
    });
  }

  // A new question can take longer than one request may last. The server keeps working on it,
  // so asking again gets the same question. Resolves like post().
  function askForQuestion(url, payload, triesLeft) {
    var tries = triesLeft === undefined ? 4 : triesLeft;
    return new Promise(function (resolve) {
      jQuery.ajax({
        type: 'POST', url: url,
        data: JSON.stringify(payload || {}), contentType: 'application/json',
        success: function (data) {
          if (data && data.still_preparing && tries > 0) resolve(askForQuestion(url, payload, tries - 1));
          else resolve(data && data.success !== false ? data : null);
        },
        // The web server gave up first. One more try joins the same work.
        error: function () { resolve(tries > 0 ? askForQuestion(url, payload, 0) : null); }
      });
    });
  }

  // ── Colours ────────────────────────────────────────────────────────
  // Open edX's Indigo theme marks a dark page with this class (and this cookie).
  function pageIsDark() {
    return document.body.classList.contains('indigo-dark-theme') ||
      document.documentElement.getAttribute('data-paragon-theme-variant') === 'dark' ||
      /(^|; )indigo-toggle-dark=dark/.test(document.cookie);
  }

  function applyAppearance() {
    var isDark = settings.appearance === 'dark' || (settings.appearance !== 'light' && pageIsDark());
    $('#aq-root').setAttribute('data-theme', isDark ? 'dark' : 'light');
  }

  // ── Small building blocks ──────────────────────────────────────────
  function count(number, singular, plural) {
    return number + ' ' + (number === 1 ? singular : plural || singular + 's');
  }

  function percentText(value) {
    return Math.round((Number(value) || 0) * 100) + '%';
  }

  function dateText(isoString, withTime) {
    var date = isoString ? new Date(isoString) : null;
    if (!date || isNaN(date)) return '';
    return date.toLocaleString([], withTime
      ? { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' }
      : { day: 'numeric', month: 'short' });
  }

  function resultIcon(isCorrect) {
    return '<svg class="aq-row-icon ' + (isCorrect ? 'is-correct' : 'is-wrong') + '" viewBox="0 0 24 24" aria-hidden="true">' +
      '<path d="' + (isCorrect ? 'M4 12.5l5.5 5.5L20 7' : 'M6 6l12 12M18 6L6 18') + '"></path></svg>';
  }

  // A topic with its level line. With "before", the line also shows the change.
  function topicRowHtml(topic, now, before, note) {
    var change = typeof before === 'number' ? now - before : 0;
    return '<div class="aq-topic">' +
      '<div class="aq-topic-name"><strong>' + escapeHtml(topic) + '</strong>' +
      (note ? '<span>' + escapeHtml(note) + '</span>' : '') + '</div>' +
      '<div class="aq-level-bar" aria-hidden="true">' + levelBarHtml(now, before) + '</div>' +
      '<div class="aq-topic-value"><strong>' + now + '%</strong>' +
      (change ? ' <strong class="' + (change > 0 ? 'is-up' : 'is-down') + '">' + (change > 0 ? '+' : '−') + Math.abs(change) + '%</strong>' : '') +
      '</div></div>';
  }

  // Shows the first few. The button opens all of them in a box that scrolls, so the page stays short.
  function renderWithMore(listSel, moreSel, items, limit, moreLabel, toElement) {
    var list = $(listSel);
    var more = $(moreSel);
    function render(isOpen) {
      list.innerHTML = '';
      items.slice(0, isOpen ? items.length : limit).forEach(function (item) { list.appendChild(toElement(item)); });
      list.scrollTop = 0;
      list.classList.toggle('aq-scroll-box', isOpen);
      if (isOpen) list.setAttribute('tabindex', '0');
      else list.removeAttribute('tabindex');
      more.textContent = isOpen ? 'Show fewer' : moreLabel;
      more.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
      more.onclick = function () { render(!isOpen); };
    }
    render(false);
    more.classList.toggle('aq-hidden', items.length <= limit);
  }

  function elementFrom(html) {
    var holder = document.createElement('div');
    holder.innerHTML = html;
    return holder.firstElementChild;
  }

  // ── Start screen ───────────────────────────────────────────────────
  var selectedCourseId = initArgs.course_id || '';
  var selectedCourseName = '';
  var selectedContentIds = [];
  var allContentItems = [];
  var selectedMode = 'normal_practice';
  var startState = { courses: null, progress: null, resumable: null, modeTouched: false, loads: 0 };
  var CHALLENGE_READY_AVG_MASTERY = 0.70;
  var CHALLENGE_PROFICIENT_MASTERY = 0.65;

  function goHome() {
    showScreen('start');
    focusOn('#aq-start-title');
    loadStart();
  }

  // Back to the start with an explanation, when something could not be opened.
  function goHomeWithError(message) {
    showScreen('start');
    showMessage('#aq-start-error', message);
    focusOn('#aq-start-title');
    if (!allContentItems.length) loadStart(true);
  }

  function loadStart(keepError) {
    if (!keepError) showMessage('#aq-start-error', '');
    $('#aq-btn-start-retry').classList.add('aq-hidden');
    $('#aq-start-wait').classList.toggle('aq-hidden', !!allContentItems.length);

    if (startState.courses) {
      loadCourse();
      return;
    }
    post(urlGetCourses).then(function (data) {
      var courses = (data && data.courses) || [];
      if (!courses.length) {
        showNothingToPractise();
        return;
      }
      startState.courses = courses;
      var isKnown = courses.some(function (course) { return course.course_id === selectedCourseId; });
      if (!isKnown) selectedCourseId = courses[0].course_id;
      renderCourseChoice();
      loadCourse();
    });
  }

  function showNothingToPractise() {
    $('#aq-start-wait').classList.add('aq-hidden');
    $('#aq-start-form').classList.add('aq-hidden');
    showMessage('#aq-start-error', 'No lectures could be loaded. Either none were added yet, or the quiz server is not reachable.');
    $('#aq-btn-start-retry').classList.remove('aq-hidden');
  }

  function renderCourseChoice() {
    var select = $('#aq-course');
    select.innerHTML = '';
    startState.courses.forEach(function (course) {
      var option = document.createElement('option');
      option.value = course.course_id;
      option.textContent = course.course_name || course.course_id;
      select.appendChild(option);
    });
    select.value = selectedCourseId;
    selectedCourseName = select.options[select.selectedIndex].textContent;
    $('#aq-course-field').classList.toggle('aq-hidden', startState.courses.length < 2);
  }

  function changeCourse() {
    var select = $('#aq-course');
    selectedCourseId = select.value;
    selectedCourseName = select.options[select.selectedIndex].textContent;
    selectedContentIds = [];
    allContentItems = [];
    startState.resumable = null;
    startState.modeTouched = false;
    $('#aq-start-form').classList.add('aq-hidden');
    $('#aq-resume').classList.add('aq-hidden');
    loadStart();
  }

  function loadCourse() {
    startState.loads += 1;
    var load = startState.loads;
    Promise.all([
      post(urlProgress, { selected_course_id: selectedCourseId }),
      post(urlGetResumableSession, { selected_course_id: selectedCourseId })
    ]).then(function (replies) {
      if (load !== startState.loads) return;
      var progress = replies[0];
      if (!progress || !(progress.content_items || []).length) {
        showNothingToPractise();
        return;
      }
      startState.progress = progress;
      startState.resumable = (replies[1] && replies[1].session) || null;
      allContentItems = progress.content_items;
      var known = allContentItems.map(function (item) { return String(item.id); });
      selectedContentIds = selectedContentIds.filter(function (id) { return known.indexOf(String(id)) !== -1; });
      if (known.length === 1) selectedContentIds = known;

      $('#aq-start-wait').classList.add('aq-hidden');
      $('#aq-find').classList.toggle('aq-hidden', allContentItems.length <= 6);
      $('#aq-chosen').classList.toggle('aq-hidden', allContentItems.length < 2);
      renderResumeStrip();
      renderLectures();
      updateStart();
      $('#aq-start-form').classList.remove('aq-hidden');
    });
  }

  function renderResumeStrip() {
    var session = startState.resumable;
    $('#aq-resume').classList.toggle('aq-hidden', !session);
    if (!session) return;
    var titles = (session.selected_content_titles || []).join(', ');
    $('#aq-resume-text').textContent = getLearnerSessionLabel(session) +
      ', question ' + ((parseInt(session.questions_answered, 10) || 0) + 1) + ' of ' + (session.target_questions || '?') +
      (titles ? ' · ' + titles : '');
  }

  // Average level over the lecture's topics, or null when the learner has none yet.
  function lectureLevel(item) {
    var mastery = (startState.progress && startState.progress.topic_mastery) || {};
    var levels = normalizeTopicList(item.topics)
      .map(function (topic) { return mastery[topic]; })
      .filter(function (level) { return typeof level === 'number'; });
    return levels.length ? Math.round(levels.reduce(function (sum, level) { return sum + level; }, 0) / levels.length * 100) : null;
  }

  function lectureNote(item) {
    return (typeof item.week === 'number' ? 'Week ' + item.week + ' · ' : '') + count(normalizeTopicList(item.topics).length, 'topic');
  }

  function renderLectures() {
    var search = $('#aq-find-text').value.trim().toLowerCase();
    var visible = allContentItems.filter(function (item) {
      return String(item.title || '').toLowerCase().indexOf(search) !== -1;
    });
    var list = $('#aq-content-list');
    list.innerHTML = '';
    visible.forEach(function (item) {
      var level = lectureLevel(item);
      var row = elementFrom(
        '<label class="aq-lecture"><input type="checkbox" name="lecture">' +
        '<span class="aq-lecture-name">' + escapeHtml(item.title || 'Untitled lecture') + '</span>' +
        '<span class="aq-pick-level">' + (level === null
          ? '<span class="aq-pick-note">New</span>'
          : '<span class="aq-visually-hidden">Your level: ' + level + '%</span>' +
            '<span class="aq-level-bar" aria-hidden="true">' + levelBarHtml(level) + '</span>') +
        '</span></label>');
      row.title = lectureNote(item);
      var box = row.querySelector('input');
      box.value = item.id;
      box.checked = selectedContentIds.map(String).indexOf(String(item.id)) !== -1;
      list.appendChild(row);
    });
    $('#aq-content-empty').classList.toggle('aq-hidden', !!visible.length);
  }

  function changeLectures(event) {
    var id = event.target.value;
    selectedContentIds = selectedContentIds.filter(function (known) { return String(known) !== id; });
    if (event.target.checked) selectedContentIds.push(id);
    updateStart();
  }

  function toggleAllLectures() {
    var areAllSelected = selectedContentIds.length === allContentItems.length;
    selectedContentIds = areAllSelected ? [] : allContentItems.map(function (item) { return item.id; });
    renderLectures();
    updateStart();
  }

  function selectMode(mode) {
    selectedMode = mode;
    element.querySelectorAll('#aq-start-form input[name="mode"]').forEach(function (input) {
      input.checked = input.value === mode;
    });
  }

  function chosenCount() {
    var input = element.querySelector('#aq-start-form input[name="count"]:checked');
    return parseInt(input && input.value, 10) || MAX_Q;
  }

  // Everything on the start screen that depends on which lectures are chosen.
  function updateStart() {
    var hasLecture = selectedContentIds.length > 0;
    var challenge = buildChallengeReadiness(startState.progress);
    var framing = buildModeFraming(startState.progress, challenge);
    var isNew = hasLecture && framing.diagnosticRequired.required;

    $('#aq-first-time').classList.toggle('aq-hidden', !isNew);
    $('#aq-mode-field').classList.toggle('aq-hidden', isNew);
    $('#aq-first-time-text').textContent = selectedContentIds.length === 1
      ? 'This lecture is new to you. A few questions find your level, then practice starts.'
      : 'Some of these lectures are new to you. A few questions find your level, then practice starts.';

    if (!startState.modeTouched || (selectedMode === 'challenge' && !challenge.ready)) {
      selectMode(framing.recommendedMode || 'normal_practice');
    }
    element.querySelectorAll('.aq-pick[data-mode]').forEach(function (pick) {
      var mode = pick.getAttribute('data-mode');
      pick.querySelector('.aq-pick-tag').classList.toggle('aq-hidden', !hasLecture || mode !== framing.recommendedMode);
      if (mode !== 'challenge') return;
      pick.querySelector('input').disabled = !challenge.ready;
      pick.classList.toggle('is-off', !challenge.ready);
      pick.querySelector('.aq-pick-note').textContent = challenge.ready || !hasLecture
        ? 'Harder questions on your strongest topics.'
        : challenge.message;
    });

    $('#aq-chosen-count').textContent = selectedContentIds.length + ' of ' + allContentItems.length + ' chosen';
    $('#aq-btn-select-all').textContent = selectedContentIds.length === allContentItems.length ? 'Clear all' : 'Select all';
    var startBtn = $('#aq-btn-start');
    startBtn.disabled = !hasLecture;
    startBtn.textContent = !hasLecture ? 'Choose a lecture' : isNew ? 'Find my level' : 'Start ' + chosenCount() + ' questions';
    showMessage('#aq-start-note', hasLecture && startState.resumable ? 'Starting this closes your unfinished session.' : '');
  }

  function submitStart(event) {
    event.preventDefault();
    if (!selectedContentIds.length) return;
    var ids = selectedContentIds.slice();
    var mode = $('#aq-mode-field').classList.contains('aq-hidden') ? 'normal_practice' : selectedMode;
    function start() { startSessionWithIds(ids, selectedCourseId, mode, { questionCount: chosenCount() }); }

    if (!startState.resumable) {
      start();
      return;
    }
    setLoading('Preparing your quiz…');
    post(urlRetireResumableSession, {
      selected_course_id: selectedCourseId, session_id: startState.resumable.session_id
    }).then(function (data) {
      if (data) start();
      else goHomeWithError('The unfinished session could not be closed. Please try again.');
    });
  }

  function resumeSession() {
    var session = startState.resumable;
    if (!session) return;
    setLoading('Opening your session…');
    askForQuestion(urlResumeSession, { selected_course_id: selectedCourseId, session_id: session.session_id }).then(function (data) {
      if (!data || !data.question) {
        goHomeWithError('Your session could not be opened just now. It is still saved, so please try again.');
        return;
      }
      selectedMode = data.selected_mode || selectedMode;
      selectedContentIds = (data.selected_content_ids || []).slice();
      state.questionsSeenSoFar = data.questions_seen || 0;
      state.sessionScore = data.session_score || 0;
      renderQuestion(data);
    });
  }

  function getSelectedContentScopeTopics() {
    var selectedLookup = {};
    selectedContentIds.forEach(function (id) {
      selectedLookup[String(id)] = true;
    });

    var seen = {};
    var topics = [];
    allContentItems.forEach(function (item) {
      if (!selectedLookup[String(item.id)]) return;
      (item.topics || []).forEach(function (topic) {
        var normalized = String(topic || '').trim();
        if (!normalized || seen[normalized]) return;
        seen[normalized] = true;
        topics.push(normalized);
      });
    });
    return topics;
  }

  function getSelectedContentItems() {
    var selectedLookup = {};
    selectedContentIds.forEach(function (id) {
      selectedLookup[String(id)] = true;
    });

    return allContentItems.filter(function (item) {
      return selectedLookup[String(item.id)];
    });
  }

  function detectDiagnosticRequiredForSelectedScope(progressData) {
    var selectedItems = getSelectedContentItems();
    var selectedCount = selectedItems.length;
    if (!progressData) {
      return {
        required: false,
        reason: '',
        affectedCount: 0,
        selectedCount: selectedCount
      };
    }

    var mastery = (progressData && progressData.topic_mastery) || {};
    var hasProgress = !!(progressData && progressData.has_progress);
    var affectedCount = 0;

    selectedItems.forEach(function (item) {
      var topics = normalizeTopicList(item && item.topics);
      if (!topics.length) return;

      var explicitValue = item.diagnostic_needed ||
        item.diagnostic_required ||
        item.assessment_required ||
        item.requires_diagnostic ||
        item.needs_diagnostic;
      if (explicitValue === true || explicitValue === 'true' || explicitValue === 'required') {
        affectedCount += 1;
        return;
      }
      if (
        item.diagnostic_status === 'required' ||
        item.diagnostic_status === 'pending' ||
        item.diagnostic_status === 'needed' ||
        item.diagnostic_status === 'stale'
      ) {
        affectedCount += 1;
        return;
      }

      // Frontend-only V1 inference. The backend session/start endpoint remains
      // authoritative; exposing version-aware diagnostic status in get_content
      // would be preferable for a later pass.
      var hasAnyTopicMastery = topics.some(function (topic) {
        return Object.prototype.hasOwnProperty.call(mastery, topic);
      });
      if (!hasAnyTopicMastery) {
        affectedCount += 1;
      }
    });

    if (!affectedCount && progressData && hasProgress === false && getSelectedContentScopeTopics().length) {
      affectedCount = selectedCount || 1;
    }

    return {
      required: affectedCount > 0,
      reason: affectedCount > 0 ? 'missing_scope_mastery' : '',
      affectedCount: affectedCount,
      selectedCount: selectedCount
    };
  }

  function getScopedModeSignals(progressData) {
    var topics = getSelectedContentScopeTopics();
    var topicLookup = {};
    topics.forEach(function (topic) {
      topicLookup[topic] = true;
    });

    var mastery = (progressData && progressData.topic_mastery) || {};
    var labels = (progressData && progressData.topic_labels) || {};
    var weakLookup = {};
    var strongLookup = {};

    normalizeTopicList(progressData && progressData.weak_topics).forEach(function (topic) {
      if (topicLookup[topic]) weakLookup[topic] = true;
    });
    normalizeTopicList(progressData && progressData.strong_topics).forEach(function (topic) {
      if (topicLookup[topic]) strongLookup[topic] = true;
    });

    topics.forEach(function (topic) {
      var score = Number(mastery[topic]);
      var label = String(labels[topic] || '').toLowerCase();
      if (label === 'struggling' || (isFinite(score) && score < 0.50)) {
        weakLookup[topic] = true;
      }
      if (
        label === 'mastered' ||
        label === 'proficient' ||
        (isFinite(score) && score >= 0.70)
      ) {
        strongLookup[topic] = true;
      }
    });

    return {
      topics: topics,
      weakTopics: Object.keys(weakLookup),
      strongTopics: Object.keys(strongLookup)
    };
  }

  function buildModeFraming(progressData, challengeReadiness) {
    var signals = getScopedModeSignals(progressData);
    var diagnosticRequired = detectDiagnosticRequiredForSelectedScope(progressData);
    var weakTopicCount = signals.weakTopics.length;
    var strongTopicCount = signals.strongTopics.length;
    var hasMastery = !!(progressData && progressData.topic_mastery && Object.keys(progressData.topic_mastery).length);
    var overallAccuracy = typeof (progressData && progressData.overall_accuracy) === 'number'
      ? progressData.overall_accuracy
      : null;
    var hasProgress = !!(progressData && (progressData.has_progress || hasMastery || typeof overallAccuracy === 'number'));
    var repairByAccuracy = typeof overallAccuracy === 'number' && overallAccuracy < 0.60;
    var repairSignal = hasProgress && (
      weakTopicCount >= 2 ||
      weakTopicCount > strongTopicCount ||
      repairByAccuracy
    );
    var challengeReady = challengeReadiness.ready;
    var challengeRecommended = hasProgress &&
      challengeReady &&
      strongTopicCount >= 2 &&
      weakTopicCount < strongTopicCount &&
      !repairSignal;
    var recommendedMode = 'normal_practice';

    if (diagnosticRequired.required) {
      recommendedMode = '';
    } else if (repairSignal) {
      recommendedMode = 'weakness_review';
    } else if (challengeRecommended) {
      recommendedMode = 'challenge';
    } else if (!hasProgress) {
      recommendedMode = 'normal_practice';
    }

    return { recommendedMode: recommendedMode, diagnosticRequired: diagnosticRequired };
  }

  function buildChallengeReadiness(progressData) {
    var topics = getSelectedContentScopeTopics();
    var mastery = (progressData && progressData.topic_mastery) || {};
    var scopedScores = topics.map(function (topic) {
      var value = Number(mastery[topic]);
      return isFinite(value) ? value : 0.5;
    });
    var avgMastery = scopedScores.length
      ? scopedScores.reduce(function (sum, score) { return sum + score; }, 0) / scopedScores.length
      : 0;
    var proficientTopicCount = scopedScores.filter(function (score) {
      return score >= CHALLENGE_PROFICIENT_MASTERY;
    }).length;
    var requiredProficientTopics = topics.length <= 1 ? 1 : Math.ceil(topics.length / 2);
    var ready = false;

    if (topics.length === 1) {
      ready = scopedScores[0] >= CHALLENGE_READY_AVG_MASTERY;
    } else if (topics.length > 1) {
      ready = avgMastery >= CHALLENGE_READY_AVG_MASTERY && proficientTopicCount >= requiredProficientTopics;
    }

    var topicsNeeded = requiredProficientTopics - proficientTopicCount;
    return {
      ready: ready,
      message: avgMastery < CHALLENGE_READY_AVG_MASTERY
        ? 'Opens at ' + percentText(CHALLENGE_READY_AVG_MASTERY) + '. Your level here is ' + percentText(avgMastery) + '.'
        : 'Opens when ' + count(topicsNeeded, 'more topic reaches', 'more topics reach') + ' ' + percentText(CHALLENGE_PROFICIENT_MASTERY) + '.'
    };
  }

  // ── Question rendering ──────────────────────────────────────────────
  function updateHeader(question, seenNow) {
    var topic = $('#aq-badge-topic');
    var counter = $('#aq-counter');
    if (topic) topic.textContent = question.topic || 'General';
    if (counter) {
      counter.textContent = question.is_recovery_step
        ? 'Guided step: your turn'
        : 'Question ' + (seenNow + 1) + ' of ' + state.maxQuestionsCurrent;
    }
    renderSteps('#aq-progress-steps', seenNow, state.maxQuestionsCurrent);
  }

  function renderRecoveryIntro(question) {
    var isGuided = !!(question && question.is_recovery_step && question.recovery_intro_text);
    $('#aq-recovery-intro').classList.toggle('aq-hidden', !isGuided);
    if (!isGuided) return;
    $('#aq-recovery-intro-label').textContent = question.recovery_intro_title || 'Short reminder';
    $('#aq-recovery-intro-text').textContent = question.recovery_intro_text;
  }

  // The part of the panel where the learner says how sure they are and sends the answer.
  function renderAsk() {
    var ask = $('#aq-ask');
    if (!ask) return;
    var isWaiting = state.answered && !state.feedbackShown;
    ask.classList.toggle('aq-hidden', !!state.feedbackShown || !!state.pendingAnswerKey);
    $('#aq-confidence-box').classList.toggle('aq-hidden', !settings.ask_confidence || isWaiting);
    $('#aq-instant-hint').classList.toggle('aq-hidden', settings.answer_mode !== 'instant' || !!state.chosenKey);
    ['low', 'medium', 'high'].forEach(function (level) {
      $('#aq-confidence-' + level).setAttribute('aria-pressed', state.selectedConfidence === level ? 'true' : 'false');
    });
    renderCheckButton('#aq-btn-check', state.chosenKey, isWaiting);
  }

  function setConfidenceSelection(confidence) {
    if (state.answered) return;
    state.selectedConfidence = state.selectedConfidence === confidence ? null : confidence;
    renderAsk();
  }

  function setRecoveryLoading(isLoading, activeAction) {
    setAdaptiveActionButtonState('start_recovery', isLoading, activeAction === 'start' ? 'Preparing an example…' : null);
    setAdaptiveActionButtonState('continue_normally', isLoading, activeAction === 'continue' ? 'One moment…' : null);
    state.recoveryStartPending = isLoading;
  }

  function cloneFeedbackContextData(data) {
    if (!data) return null;
    return JSON.parse(JSON.stringify(data));
  }

  function createExplanationFormatsState() {
    return {
      simplerUsed: false,
      stepByStepUsed: false,
      conceptBridgeUsed: false,
      simplerText: null,
      stepByStepData: null,
      conceptBridgeData: null,
      conceptBridgeCandidate: null
    };
  }

  function getExplanationFormatsState() {
    if (!state.lastFeedbackContext) return createExplanationFormatsState();
    if (!state.lastFeedbackContext.explanationFormats) {
      state.lastFeedbackContext.explanationFormats = createExplanationFormatsState();
    }
    return state.lastFeedbackContext.explanationFormats;
  }

  function syncExplanationUsedUmbrella() {
    if (!state.lastFeedbackContext) return;
    var formats = getExplanationFormatsState();
    state.lastFeedbackContext.explanationAlreadyUsed = !!(
      formats.simplerUsed ||
      formats.stepByStepUsed ||
      formats.conceptBridgeUsed
    );
  }

  function normalizeTopicName(topic) {
    return String(topic || '').trim().toLowerCase();
  }

  function getContentItemId(item) {
    return String((item && (item.id || item.content_id)) || '').trim();
  }

  function getConceptBridgeCandidate(questionOrContext) {
    var currentTopic = String(
      (questionOrContext && (questionOrContext.topic || questionOrContext.currentTopic)) ||
      (state.currentQuestion && state.currentQuestion.topic) ||
      ''
    ).trim();
    var normalizedCurrentTopic = normalizeTopicName(currentTopic);
    if (!normalizedCurrentTopic || !selectedContentIds || !selectedContentIds.length) {
      return { available: false };
    }

    var selectedLookup = {};
    selectedContentIds.forEach(function (contentId) {
      selectedLookup[String(contentId)] = true;
    });

    var best = null;
    (allContentItems || []).forEach(function (item) {
      var contentId = getContentItemId(item);
      if (!contentId || !selectedLookup[contentId]) return;

      var topics = Array.isArray(item.topics) ? item.topics : [];
      var currentIndex = -1;
      for (var index = 0; index < topics.length; index++) {
        if (normalizeTopicName(topics[index]) === normalizedCurrentTopic) {
          currentIndex = index;
          break;
        }
      }
      if (currentIndex <= 0) return;

      var candidate = {
        available: true,
        fromTopic: String(topics[currentIndex - 1] || '').trim(),
        toTopic: currentTopic,
        contentId: contentId,
        contentTitle: item.title || '',
        contentTopics: topics.slice(),
        topicIndex: currentIndex
      };
      if (!candidate.fromTopic) return;
      if (!best || candidate.topicIndex < best.topicIndex) best = candidate;
    });

    return best || { available: false };
  }

  function normalizeSubmittedConfidence(confidence) {
    var normalized = confidence == null ? '' : String(confidence).trim().toLowerCase();
    if (normalized !== 'low' && normalized !== 'medium' && normalized !== 'high') normalized = '';
    return {
      confidence: normalized,
      confidenceProvided: normalized !== ''
    };
  }

  function hideWorkedExampleStatus() {
    showMessage('#aq-worked-screen-status', '');
  }

  function showWorkedExampleStatus(message) {
    showMessage('#aq-worked-screen-status', message);
  }

  function setWorkedExampleActionLoading(isLoading, action) {
    var continueBtn = $('#aq-btn-worked-example-continue');
    var practiceBtn = $('#aq-btn-worked-example-practice');
    if (continueBtn) {
      continueBtn.disabled = !!isLoading;
      continueBtn.textContent = isLoading && action === 'continue'
        ? 'Returning to quiz…'
        : 'Next question';
    }
    if (practiceBtn) {
      practiceBtn.disabled = !!isLoading;
      practiceBtn.textContent = isLoading && action === 'practice'
        ? 'Preparing practice question…'
        : 'Try one yourself';
    }
    state.recoveryStartPending = !!isLoading;
  }

  function renderWorkedExampleScreen(primer) {
    var topicBadge = $('#aq-worked-badge-topic');
    var titleEl = $('#aq-worked-screen-title');
    var subtitleEl = $('#aq-worked-screen-subtitle');
    var questionEl = $('#aq-worked-screen-question');
    var optionsWrap = $('#aq-worked-screen-options');
    var stepsEl = $('#aq-worked-screen-steps');
    var noteEl = $('#aq-worked-screen-note');
    if (!questionEl || !optionsWrap || !stepsEl) return;

    state.workedExamplePrimer = primer || null;
    hideWorkedExampleStatus();
    setWorkedExampleActionLoading(false);

    if (topicBadge) topicBadge.textContent = (primer && primer.topic) || (state.currentQuestion && state.currentQuestion.topic) || 'General';
    if (titleEl) titleEl.textContent = (primer && primer.title) || 'Worked example';
    if (subtitleEl) subtitleEl.textContent = (primer && primer.intro_text) || 'Here’s a solved example before you try again.';
    questionEl.textContent = (primer && primer.question_text) || 'Example unavailable.';

    var options = (primer && primer.options) || {};
    var correctAnswer = primer && primer.correct_answer;
    var correctKey = correctAnswer && correctAnswer.key ? correctAnswer.key : '';
    renderPastOptions(optionsWrap, options, null, correctKey);

    stepsEl.innerHTML = '';
    ((primer && primer.worked_steps) || []).forEach(function (step) {
      var li = document.createElement('li');
      li.textContent = step;
      stepsEl.appendChild(li);
    });

    if (noteEl) {
      if (primer && primer.tempting_note) {
        noteEl.textContent = primer.tempting_note;
        noteEl.classList.remove('aq-hidden');
      } else {
        noteEl.textContent = '';
        noteEl.classList.add('aq-hidden');
      }
    }
  }

  function openWorkedExampleScreen(primer) {
    renderWorkedExampleScreen(primer);
    showScreen('worked-example');
    focusOn('#aq-worked-screen-question');
  }

  function renderQuestion(resp) {
    stopExplanationReadAloud();
    if (!resp || !resp.success || !resp.question) {
      showQuestionProblem((resp && resp.error) || 'Could not load the question.');
      return;
    }
    if (resp.max_questions) state.maxQuestionsCurrent = resp.max_questions;

    var q = resp.question;
    state.currentQuestion = q;
    state.answered = false;
    state.feedbackShown = false;
    state.chosenKey = null;
    state.chosenAt = null;
    state.pendingAnswerKey = null;
    state.selectedConfidence = null;
    state.questionStart = Date.now();
    state.lastFeedbackContext = null;
    state.lastAnswerMeta = null;
    state.workedExamplePrimer = null;
    state.conceptBridgePending = false;
    state.recoveryStartPending = false;

    updateHeader(q, resp.questions_seen || state.questionsSeenSoFar);
    renderRecoveryIntro(q);
    $('#aq-question-text').textContent = q.question;
    renderOptions('#aq-opt-', q.options, handleOptionClick);
    renderLevelBeforeAnswer(q);

    $('#aq-feedback').classList.add('aq-hidden');
    $('#aq-report').classList.add('aq-hidden');
    showMessage('#aq-question-error', '');
    hideNextStepPanel();
    hideTimeContextPrompt();
    renderAsk();

    showScreen('question');
    focusOn('#aq-question-text');
  }

  // Keeps the learner where they are when a next question cannot be loaded.
  function showQuestionProblem(message) {
    if (state.feedbackShown) {
      showScreen('question');
      showMessage('#aq-question-error', message + ' Your progress is saved. Please try again.');
      return;
    }
    goHomeWithError(message);
  }

  function handleOptionClick(key) {
    if (state.answered) return;
    state.chosenKey = key;
    state.chosenAt = Date.now();
    markChosen('#aq-opt-', key);
    showMessage('#aq-question-error', '');
    if (settings.answer_mode === 'instant') sendChosenAnswer();
    else renderAsk();
  }

  function sendChosenAnswer() {
    if (state.answered || !state.chosenKey) return;
    state.answered = true;
    lockOptions('#aq-opt-', true);

    // Thinking time ends when the answer is chosen, whichever way it is sent.
    var timeSpentMs = state.chosenAt - (state.questionStart || state.chosenAt);
    if (timeSpentMs > LONG_TIME_CONTEXT_THRESHOLD_MS) {
      state.pendingAnswerKey = state.chosenKey;
      state.pendingTimeSpentMs = timeSpentMs;
      renderAsk();
      showTimeContextPrompt();
      return;
    }

    submitAnswer(state.chosenKey, timeSpentMs, null);
  }

  function submitAnswer(selectedKey, timeSpentMs, timeContext) {
    hideTimeContextPrompt();
    showMessage('#aq-question-error', '');
    renderAsk();
    state.lastAnswerMeta = {
      selectedKey: selectedKey || null,
      timeSpentMs: typeof timeSpentMs === 'number' ? timeSpentMs : null,
      timeContext: timeContext || null,
      confidence: state.selectedConfidence || null
    };
    var submitUrl = (state.currentQuestion && state.currentQuestion.is_recovery_step)
      ? urlSubmitRecovery
      : urlSubmit;
    jQuery.ajax({
      type: 'POST', url: submitUrl,
      data: JSON.stringify({
        selected_answer: selectedKey,
        time_spent_ms: timeSpentMs,
        time_context: timeContext || null,
        confidence: state.selectedConfidence || null
      }),
      contentType: 'application/json',
      success: function (data) {
        if (!data || !data.success) {
          allowAnswerRetry(selectedKey, data && data.error);
          return;
        }
        renderFeedback(data, selectedKey);
      },
      error: function () { allowAnswerRetry(selectedKey, 'Network error.'); }
    });
  }

  // The answer may have been saved even though the reply was lost, so only the
  // same choice can be sent again. The backend counts it once either way.
  function allowAnswerRetry(selectedKey, reason) {
    state.answered = false;
    lockOptions('#aq-opt-', false);
    // With the check button on, the choice stays and one more press sends it again.
    if (settings.answer_mode === 'instant') {
      state.chosenKey = null;
      markChosen('#aq-opt-', null);
    }
    renderAsk();
    showMessage('#aq-question-error', (reason || 'Something went wrong.') + ' Your answer was not sent. Please try again.');
  }

  function showTimeContextPrompt() {
    var prompt = $('#aq-time-context');
    if (prompt) prompt.classList.remove('aq-hidden');
  }

  function hideTimeContextPrompt() {
    var prompt = $('#aq-time-context');
    if (prompt) prompt.classList.add('aq-hidden');
  }

  function handleTimeContextChoice(timeContext) {
    if (!state.pendingAnswerKey || state.pendingTimeSpentMs === null) return;

    var selectedKey = state.pendingAnswerKey;
    var timeSpentMs = state.pendingTimeSpentMs;

    state.pendingAnswerKey = null;
    state.pendingTimeSpentMs = null;

    submitAnswer(selectedKey, timeSpentMs, timeContext);
  }

  function setAdaptiveActionButtonState(actionId, isDisabled, loadingLabel) {
    var buttons = element.querySelectorAll('[data-aq-action="' + actionId + '"]');
    Array.prototype.forEach.call(buttons, function (btn) {
      var defaultLabel = btn.getAttribute('data-default-label') || btn.textContent || '';
      btn.setAttribute('data-default-label', defaultLabel);
      btn.disabled = !!isDisabled;
      btn.textContent = isDisabled && loadingLabel ? loadingLabel : defaultLabel;
    });
  }

  function hideNextStepPanel() {
    $('#aq-next-step-panel').classList.add('aq-hidden');
    $('#aq-next-step-primary').innerHTML = '';
    $('#aq-next-step-secondary').innerHTML = '';
  }

  function createNextStepActionButton(action, className) {
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = className;
    btn.textContent = action.label;
    btn.setAttribute('data-default-label', action.label);
    btn.setAttribute('data-aq-action', action.id);
    // The names the usage tracker has always counted, so new and old numbers can be compared.
    if (action.trackLabel) btn.setAttribute('data-track-label', action.trackLabel);
    btn.onclick = function () {
      action.handler(btn);
    };
    return btn;
  }

  function classifyErrorType(context) {
    if (!context) return 'none';

    if (context.recoveryStepResult) {
      return context.isLowConfidence ? 'fragile_understanding' : 'none';
    }

    if (!context.isCorrect) {
      if (context.recoveryStepAvailable || context.recoveryReasonIndicatesRepeatedDifficulty) {
        return 'repeated_difficulty';
      }
      if (context.thoughtfulStruggleSignal) {
        return 'thoughtful_struggle';
      }
      if (context.isMediumOrHighConfidence) {
        return 'concept_confusion';
      }
      if (context.timeContext === 'distracted' || context.veryShortResponseTime) {
        return 'careless_reading';
      }
      return 'none';
    }

    if (context.isLowConfidence) {
      return 'fragile_understanding';
    }

    return 'none';
  }

  function buildNextStepContext(data, selectedKey, recoveryOfferVisible) {
    var supportFeatures = Array.isArray(data.support_features) ? data.support_features : [];
    var storedFeedbackMeta = state.lastFeedbackContext && state.lastFeedbackContext.answerMeta;
    var answerMeta = storedFeedbackMeta || state.lastAnswerMeta || {};
    var normalizedConfidence = normalizeSubmittedConfidence(answerMeta.confidence);
    var confidenceProvided = Object.prototype.hasOwnProperty.call(answerMeta, 'confidenceProvided')
      ? !!answerMeta.confidenceProvided
      : normalizedConfidence.confidenceProvided;
    var confidence = confidenceProvided ? normalizedConfidence.confidence : '';
    var timeContext = String(answerMeta.timeContext || '').trim().toLowerCase();
    var timeSpentMs = typeof answerMeta.timeSpentMs === 'number' ? answerMeta.timeSpentMs : null;
    var longResponseTime = typeof timeSpentMs === 'number' && timeSpentMs >= LONG_TIME_CONTEXT_THRESHOLD_MS;
    var veryShortResponseTime = typeof timeSpentMs === 'number' && timeSpentMs <= SHORT_READING_SLIP_THRESHOLD_MS;
    var thoughtfulStruggleSignal = timeContext === 'thinking' || (longResponseTime && timeContext !== 'distracted');
    var explanationFormats = getExplanationFormatsState();
    var simplerExplanationUsed = !!explanationFormats.simplerUsed;
    var stepByStepExplanationUsed = !!explanationFormats.stepByStepUsed;
    var conceptBridgeUsed = !!explanationFormats.conceptBridgeUsed;
    var conceptBridgeCandidate = explanationFormats.conceptBridgeCandidate;
    if (!conceptBridgeCandidate && !conceptBridgeUsed && data && !data.is_correct) {
      conceptBridgeCandidate = getConceptBridgeCandidate({
        topic: (state.currentQuestion && state.currentQuestion.topic) || data.recovery_topic || ''
      });
      if (conceptBridgeCandidate && conceptBridgeCandidate.available) {
        explanationFormats.conceptBridgeCandidate = conceptBridgeCandidate;
      }
    }
    var explanationAlreadyUsed = !!(
      (state.lastFeedbackContext && state.lastFeedbackContext.explanationAlreadyUsed) ||
      simplerExplanationUsed ||
      stepByStepExplanationUsed ||
      conceptBridgeUsed
    );
    var recoveryReason = data.recovery_reason || '';
    var normalizedRecoveryReason = String(recoveryReason).trim().toLowerCase();
    var recoveryReasonIndicatesRepeatedDifficulty = normalizedRecoveryReason.indexOf('repeat') !== -1 ||
      normalizedRecoveryReason.indexOf('repeated') !== -1 ||
      normalizedRecoveryReason.indexOf('meaningful struggle') !== -1 ||
      normalizedRecoveryReason.indexOf('struggle') !== -1;

    var context = {
      isCorrect: !!data.is_correct,
      sessionComplete: !!data.session_complete,
      recoveryStepAvailable: !!recoveryOfferVisible,
      recoveryStepResult: !!data.recovery_step_result,
      hasExplain: supportFeatures.indexOf('explain_simpler') !== -1 && !simplerExplanationUsed,
      hasStepByStep: supportFeatures.indexOf('explain_step_by_step') !== -1 && !stepByStepExplanationUsed,
      hasSimilar: !recoveryOfferVisible &&
        !data.recovery_step_result &&
        !data.session_complete &&
        supportFeatures.indexOf('one_more_like_this') !== -1,
      hasConceptBridge: false,
      conceptBridgeCandidate: conceptBridgeCandidate && conceptBridgeCandidate.available ? conceptBridgeCandidate : null,
      conceptBridgeUsed: conceptBridgeUsed,
      confidenceProvided: confidenceProvided,
      confidence: confidence,
      isLowConfidence: confidenceProvided && confidence === 'low',
      isMediumOrHighConfidence: confidenceProvided && (confidence === 'medium' || confidence === 'high'),
      timeContext: timeContext || 'unknown',
      timeSpentMs: timeSpentMs,
      longResponseTime: longResponseTime,
      veryShortResponseTime: veryShortResponseTime,
      thoughtfulStruggleSignal: thoughtfulStruggleSignal,
      explanationAlreadyUsed: explanationAlreadyUsed,
      simplerExplanationUsed: simplerExplanationUsed,
      stepByStepExplanationUsed: stepByStepExplanationUsed,
      currentTopicMastery: typeof data.updated_mastery === 'number' ? data.updated_mastery : null,
      topic: (state.currentQuestion && state.currentQuestion.topic) || data.recovery_topic || 'General',
      difficulty: state.currentQuestion && state.currentQuestion.difficulty,
      questionTextLength: state.currentQuestion && state.currentQuestion.question
        ? String(state.currentQuestion.question).length
        : 0,
      questionsSeenSoFar: state.questionsSeenSoFar || 0,
      isRecoveryQuestion: !!(state.currentQuestion && state.currentQuestion.is_recovery_step),
      selectedAnswer: selectedKey || answerMeta.selectedKey || null,
      recoveryMessage: data.recovery_message || '',
      recoveryReason: recoveryReason,
      recoveryReasonIndicatesRepeatedDifficulty: recoveryReasonIndicatesRepeatedDifficulty,
      recoveryTopic: data.recovery_topic || '',
      narrativeBridge: data.narrative_bridge || ''
    };

    context.errorType = classifyErrorType(context);
    context.hasConceptBridge = !!(
      !context.isCorrect &&
      !context.sessionComplete &&
      !context.recoveryStepResult &&
      !context.conceptBridgeUsed &&
      context.conceptBridgeCandidate &&
      (
        context.recoveryStepAvailable ||
        context.recoveryReasonIndicatesRepeatedDifficulty ||
        context.thoughtfulStruggleSignal ||
        context.isMediumOrHighConfidence ||
        context.isLowConfidence ||
        (typeof context.currentTopicMastery === 'number' && context.currentTopicMastery < 0.55)
      )
    );
    return context;
  }

  function getAvailableNextStepActions(data, context) {
    var actions = {};

    if (context.sessionComplete) {
      actions.see_results = {
        id: 'see_results',
        label: 'See results',
        handler: function () { showResults(data); }
      };
    } else {
      actions.advance = {
        id: 'advance',
        label: 'Next question',
        handler: function () { loadNextQuestion(); }
      };
    }

    if (context.hasExplain) {
      actions.explain_simpler = {
        id: 'explain_simpler',
        label: 'Use an analogy',
        trackLabel: 'Explain with an analogy',
        handler: function (btn) { handleExplainSimpler(btn); }
      };
    }

    if (context.hasStepByStep) {
      actions.step_by_step_explanation = {
        id: 'step_by_step_explanation',
        label: 'Step by step',
        trackLabel: 'Work through step by step',
        handler: function (btn) { handleStepByStepExplanation(btn); }
      };
    }

    if (context.hasConceptBridge) {
      actions.concept_bridge = {
        id: 'concept_bridge',
        label: 'Link to an earlier topic',
        trackLabel: 'Connect the concepts',
        handler: function (btn) { handleConceptBridge(btn); }
      };
    }

    if (!context.sessionComplete && context.hasSimilar) {
      actions.one_more_like_this = {
        id: 'one_more_like_this',
        label: 'Similar question',
        trackLabel: 'One more question like this',
        handler: function () { handleSimilarQuestion(); }
      };
    }

    if (!context.sessionComplete && context.recoveryStepAvailable) {
      actions.start_recovery = {
        id: 'start_recovery',
        label: 'Try a guided step',
        trackLabel: 'Try guided step',
        handler: function () { handleStartRecoveryStep(); }
      };
      actions.continue_normally = {
        id: 'continue_normally',
        label: 'Next question',
        handler: function () { handleDeclineRecoveryStep(); }
      };
    }

    return actions;
  }

  function getNextStepState(context) {
    if (context.sessionComplete) return 'session_wrap';
    if (!context.isCorrect && context.recoveryStepAvailable) return 'repeated_weakness';
    if (!context.isCorrect && context.thoughtfulStruggleSignal) return 'thoughtful_struggle';
    if (!context.isCorrect && context.isLowConfidence) return 'thoughtful_struggle';
    if (!context.isCorrect && context.isMediumOrHighConfidence) return 'confident_mistake';
    if (!context.isCorrect) return context.hasExplain ? 'confident_mistake' : 'thoughtful_struggle';
    if (context.isLowConfidence) return 'uncertain_success';
    return 'strong_momentum';
  }

  function getExplanationTextFromEl() {
    var expEl = $('#aq-explanation');
    if (!expEl) return '';
    return expEl.getAttribute('data-explanation-body') || expEl.textContent || '';
  }

  function normalizeExplanationText(text) {
    var value = String(text || '').trim();
    return value || 'Review the correct answer and compare it with the option you selected.';
  }

  function normalizeStepByStepExplanation(data) {
    function safeFallbackStepByStep(prose) {
      var text = String(prose || '').trim();
      var useProse = text && !looksLikeJsonishText(text);
      return {
        intro: 'Here is a clearer way to reason through it:',
        steps: [
          {
            title: 'Identify the concept',
            text: 'Start with the concept or situation described in the question.'
          },
          {
            title: 'Use the key cue',
            text: useProse
              ? text
              : 'Use the main clue in the question and compare it with the answer options.'
          },
          {
            title: 'Choose the best option',
            text: 'The correct answer follows the cue described in the explanation.'
          }
        ],
        takeaway: 'The correct answer follows from the key concept explained above.'
      };
    }

    function stripJsonFences(text) {
      var value = String(text || '').trim();
      if (value.indexOf('```') === 0) {
        var parts = value.split('```');
        if (parts.length >= 2) {
          value = parts[1].replace(/^json\s*/i, '').trim();
        }
      }
      return value;
    }

    function extractJsonObjectText(text) {
      var value = stripJsonFences(text);
      var start = value.indexOf('{');
      if (start === -1) return '';
      var depth = 0;
      var inString = false;
      var escape = false;
      for (var index = start; index < value.length; index++) {
        var char = value.charAt(index);
        if (escape) {
          escape = false;
          continue;
        }
        if (char === '\\') {
          escape = true;
          continue;
        }
        if (char === '"') {
          inString = !inString;
          continue;
        }
        if (inString) continue;
        if (char === '{') depth += 1;
        if (char === '}') {
          depth -= 1;
          if (depth === 0) return value.slice(start, index + 1);
        }
      }
      return '';
    }

    function looksLikeJsonishText(text) {
      var value = String(text || '').trim().toLowerCase();
      return !!(
        value.indexOf('{') === 0 ||
        value.indexOf('[') === 0 ||
        value.indexOf('"steps"') !== -1 ||
        value.indexOf('"title"') !== -1 ||
        value.indexOf('"intro"') !== -1 ||
        value.indexOf('```json') !== -1
      );
    }

    if (typeof data === 'string') {
      var stripped = stripJsonFences(data);
      var parsed = null;
      try {
        parsed = JSON.parse(extractJsonObjectText(stripped) || stripped);
      } catch (err) {
        parsed = null;
      }
      if (parsed) return normalizeStepByStepExplanation(parsed);
      return safeFallbackStepByStep(stripped);
    }

    data = data || {};
    var rawSteps = Array.isArray(data.steps) ? data.steps : [];
    var steps = rawSteps.map(function (step, index) {
      if (typeof step === 'string') {
        return {
          title: 'Step ' + (index + 1),
          text: step
        };
      }
      return {
        title: String((step && step.title) || ('Step ' + (index + 1))).trim(),
        text: String((step && step.text) || '').trim()
      };
    }).filter(function (step) {
      return step.title &&
        step.text &&
        !looksLikeJsonishText(step.title) &&
        !looksLikeJsonishText(step.text);
    }).slice(0, 5);

    if (!steps.length) {
      return safeFallbackStepByStep('');
    }
    if (steps.length < 3) return safeFallbackStepByStep('');

    return {
      intro: String(data.intro || 'Here is a clearer way to reason through it:').trim(),
      steps: steps,
      takeaway: String(data.takeaway || 'The correct answer follows from the key concept explained above.').trim()
    };
  }

  // One step at a time. All steps share one place, so the page keeps its height.
  function explanationStepsHtml(steps, takeaway) {
    if (takeaway) steps = steps.concat({ title: 'In short', text: takeaway });
    return '<div class="aq-stepper">' +
      '<div class="aq-stepper-steps">' + steps.map(function (step) {
        return '<div class="aq-stepper-step" tabindex="-1">' +
          '<strong>' + escapeHtml(step.title) + '</strong>' +
          '<p>' + escapeHtml(step.text) + '</p>' +
          '</div>';
      }).join('') + '</div>' +
      '<div class="aq-stepper-nav">' + steps.map(function (step, index) {
        return '<button type="button" class="aq-stepper-dot" data-step="' + index + '" aria-label="Step ' + (index + 1) + ' of ' +
          steps.length + ': ' + escapeHtml(step.title) + '">' + (index + 1) + '</button>';
      }).join('') +
      '<button type="button" class="aq-text-btn aq-stepper-next">Next step</button></div></div>';
  }

  function showExplanationStep(stepper, index, moveFocus) {
    var steps = stepper.querySelectorAll('.aq-stepper-step');
    steps.forEach(function (step, i) { step.classList.toggle('is-shown', i === index); });
    stepper.querySelectorAll('.aq-stepper-dot').forEach(function (dot, i) {
      if (i === index) dot.setAttribute('aria-current', 'step');
      else dot.removeAttribute('aria-current');
    });
    stepper.querySelector('.aq-stepper-next').classList.toggle('is-off', index === steps.length - 1);
    stepper.setAttribute('data-shown', index);
    if (moveFocus) steps[index].focus({ preventScroll: true });
  }

  function changeExplanationStep(event) {
    var stepper = event.target.closest('.aq-stepper');
    if (!stepper) return;
    var dot = event.target.closest('.aq-stepper-dot');
    if (dot) showExplanationStep(stepper, parseInt(dot.getAttribute('data-step'), 10), true);
    else if (event.target.closest('.aq-stepper-next')) {
      showExplanationStep(stepper, parseInt(stepper.getAttribute('data-shown'), 10) + 1, true);
    }
  }

  // Shows an explanation and keeps its plain text for "Read aloud".
  function renderExplanation(mode, title, body, extraHtml, spokenText) {
    var expEl = $('#aq-explanation');
    if (!expEl) return;
    stopExplanationReadAloud();
    expEl.classList.remove('aq-explanation-loading');
    expEl.setAttribute('data-explanation-body', spokenText || body || '');
    expEl.setAttribute('data-explanation-mode', mode);
    expEl.innerHTML =
      (title ? '<h4 class="aq-explanation-title">' + escapeHtml(title) + '</h4>' : '') +
      (body ? '<p class="aq-explanation-body">' + escapeHtml(body) + '</p>' : '') +
      (extraHtml || '');
    var stepper = expEl.querySelector('.aq-stepper');
    if (stepper) showExplanationStep(stepper, 0);
    updateReadAloudButtonState();
  }

  function spokenSteps(steps) {
    return steps.map(function (step) { return step.title + ': ' + step.text; }).join(' ');
  }

  function renderStepByStepExplanation(stepData) {
    var data = normalizeStepByStepExplanation(stepData);
    renderExplanation('step_by_step_explanation', 'Step by step', '',
      explanationStepsHtml(data.steps, data.takeaway),
      [data.intro, spokenSteps(data.steps), data.takeaway].filter(Boolean).join(' '));
  }

  function normalizeConceptBridgeData(data) {
    data = data || {};
    var rawSteps = Array.isArray(data.steps) ? data.steps : [];
    var steps = rawSteps.map(function (step, index) {
      if (typeof step === 'string') {
        return {
          title: 'Step ' + (index + 1),
          text: step
        };
      }
      return {
        title: String((step && step.title) || ('Step ' + (index + 1))).trim(),
        text: String((step && step.text) || '').trim()
      };
    }).filter(function (step) {
      return step.title && step.text;
    }).slice(0, 3);

    while (steps.length < 3) {
      var fallbackSteps = [
        {
          title: 'Earlier idea',
          text: 'Start with the earlier idea named in the selected lecture.'
        },
        {
          title: 'Connection',
          text: 'Connect that idea to the current topic before choosing an answer.'
        },
        {
          title: 'Apply it here',
          text: 'Use the question cue and the explanation to decide which option fits best.'
        }
      ];
      steps.push(fallbackSteps[steps.length]);
    }

    return {
      fromTopic: String(data.from_topic || data.fromTopic || '').trim(),
      toTopic: String(data.to_topic || data.toTopic || '').trim(),
      contentTitle: String(data.content_title || data.contentTitle || '').trim(),
      intro: String(data.intro || 'This topic connects to an earlier idea from the selected lecture.').trim(),
      steps: steps,
      takeaway: String(data.takeaway || 'The current topic becomes easier when this earlier idea is connected to the question cue.').trim()
    };
  }

  function renderConceptBridge(bridgeData) {
    var bridge = normalizeConceptBridgeData(bridgeData);
    renderExplanation('concept_bridge', 'From ' + (bridge.fromTopic || 'an earlier topic') + ' to ' + (bridge.toTopic || 'this one'),
      bridge.intro,
      explanationStepsHtml(bridge.steps, bridge.takeaway),
      [bridge.intro, spokenSteps(bridge.steps), bridge.takeaway].filter(Boolean).join(' '));
  }

  function firstAvailableAction(actions, preferredIds) {
    for (var i = 0; i < preferredIds.length; i++) {
      if (actions[preferredIds[i]]) return actions[preferredIds[i]];
    }
    return null;
  }

  function chooseNextLearningAction(context, actions) {
    var stateKey = getNextStepState(context);
    var primaryPreferenceMap = {
      session_wrap: ['see_results'],
      repeated_weakness: ['start_recovery', 'concept_bridge', 'step_by_step_explanation', 'explain_simpler', 'advance'],
      thoughtful_struggle: context.isLowConfidence
        ? ['explain_simpler', 'concept_bridge', 'step_by_step_explanation', 'one_more_like_this', 'advance']
        : ['concept_bridge', 'step_by_step_explanation', 'explain_simpler', 'one_more_like_this', 'advance'],
      confident_mistake: context.errorType === 'careless_reading'
        ? ['explain_simpler', 'one_more_like_this', 'concept_bridge', 'step_by_step_explanation', 'advance', 'start_recovery']
        : context.isMediumOrHighConfidence
          ? ['step_by_step_explanation', 'concept_bridge', 'explain_simpler', 'one_more_like_this', 'advance', 'start_recovery']
          : ['explain_simpler', 'concept_bridge', 'step_by_step_explanation', 'one_more_like_this', 'advance', 'start_recovery'],
      uncertain_success: ['one_more_like_this', 'step_by_step_explanation', 'advance'],
      strong_momentum: ['advance', 'one_more_like_this']
    };
    if (context.explanationAlreadyUsed) {
      primaryPreferenceMap.repeated_weakness = ['start_recovery', 'one_more_like_this', 'advance', 'concept_bridge', 'step_by_step_explanation', 'explain_simpler'];
      primaryPreferenceMap.thoughtful_struggle = ['one_more_like_this', 'advance', 'concept_bridge', 'step_by_step_explanation', 'explain_simpler'];
      primaryPreferenceMap.confident_mistake = ['one_more_like_this', 'advance', 'concept_bridge', 'step_by_step_explanation', 'explain_simpler'];
      primaryPreferenceMap.uncertain_success = ['one_more_like_this', 'advance', 'step_by_step_explanation'];
    }
    var fallbackOrder = ['see_results', 'start_recovery', 'concept_bridge', 'step_by_step_explanation', 'explain_simpler', 'one_more_like_this', 'continue_normally', 'advance'];
    var primary = firstAvailableAction(actions, primaryPreferenceMap[stateKey] || []) || firstAvailableAction(actions, fallbackOrder);

    if (!primary) return null;

    var secondaryPriority = primary.id === 'start_recovery'
      ? ['concept_bridge', 'step_by_step_explanation', 'explain_simpler', 'continue_normally', 'one_more_like_this', 'advance']
      : primary.id === 'explain_simpler'
        ? ['concept_bridge', 'step_by_step_explanation', 'one_more_like_this', 'continue_normally', 'advance']
        : primary.id === 'step_by_step_explanation'
          ? ['concept_bridge', 'explain_simpler', 'one_more_like_this', 'continue_normally', 'advance']
          : primary.id === 'concept_bridge'
            ? ['step_by_step_explanation', 'explain_simpler', 'one_more_like_this', 'continue_normally', 'advance']
            : ['concept_bridge', 'step_by_step_explanation', 'explain_simpler', 'one_more_like_this', 'continue_normally', 'advance'];
    var forwardActionId = null;
    if (!context.sessionComplete && primary.id !== 'advance' && primary.id !== 'continue_normally') {
      if (context.recoveryStepAvailable && actions.continue_normally) {
        forwardActionId = 'continue_normally';
      } else if (actions.advance) {
        forwardActionId = 'advance';
      }
    }
    var secondaryIds = secondaryPriority.filter(function (id) {
      return id !== primary.id && id !== forwardActionId && !!actions[id];
    });
    secondaryIds = secondaryIds.slice(0, 3);
    return {
      primary: primary,
      forward: forwardActionId ? actions[forwardActionId] : null,
      more: secondaryIds.map(function (id) { return actions[id]; })
    };
  }

  // Why the main button is what it is, in one sentence.
  function nextStepReason(primaryId, data) {
    if (data.recovery_step_result) return data.recovery_result_message || '';
    if (data.session_complete) return 'That was the last question.';
    var reasons = {
      start_recovery: 'A guided step shows you a solved example, then gives you one to practise.',
      step_by_step_explanation: 'Suggested first: see how to get to the answer.',
      explain_simpler: 'Suggested first: an analogy can make this idea clearer.',
      concept_bridge: 'Suggested first: link this to a topic you have already seen.',
      one_more_like_this: 'Suggested: one more question like this, to make it stick.'
    };
    return reasons[primaryId] || data.narrative_bridge || '';
  }

  function renderNextStepPanel(nextStep, data) {
    hideNextStepPanel();
    if (!nextStep) return;

    var main = $('#aq-next-step-primary');
    main.appendChild(createNextStepActionButton(nextStep.primary, 'aq-main-btn'));
    if (nextStep.forward) main.appendChild(createNextStepActionButton(nextStep.forward, 'aq-second-btn'));

    var more = $('#aq-next-step-secondary');
    nextStep.more.forEach(function (action) {
      more.appendChild(createNextStepActionButton(action, 'aq-text-btn aq-text-btn-underlined'));
    });
    showMessage('#aq-next-step-text', nextStepReason(nextStep.primary.id, data));
    $('#aq-next-step-panel').classList.remove('aq-hidden');
  }

  function refreshNextStepPanelFromCurrentFeedback() {
    var feedback = state.lastFeedbackContext;
    if (feedback && feedback.data) updateNextStep(feedback.data, feedback.selectedKey);
  }

  function updateNextStep(data, selectedKey) {
    var canGuide = !!(data.recovery_step_available && !data.session_complete && !data.recovery_step_result);
    var context = buildNextStepContext(data, selectedKey, canGuide);
    renderNextStepPanel(chooseNextLearningAction(context, getAvailableNextStepActions(data, context)), data);
  }

  function renderFeedback(data, selectedKey) {
    if (typeof data.questions_seen === 'number') state.questionsSeenSoFar = data.questions_seen;
    if (typeof data.session_score === 'number') state.sessionScore = data.session_score;
    if (data.max_questions) state.maxQuestionsCurrent = data.max_questions;
    if (typeof data.next_difficulty === 'number') state.lastDifficulty = data.next_difficulty;
    state.lastTopic = (state.currentQuestion && state.currentQuestion.topic) || 'General';
    state.feedbackShown = true;

    state.lastFeedbackContext = {
      data: cloneFeedbackContextData(data),
      selectedKey: selectedKey,
      answerMeta: state.lastAnswerMeta,
      explanationAlreadyUsed: false,
      explanationFormats: createExplanationFormatsState()
    };

    $('#aq-recovery-intro').classList.add('aq-hidden');
    markResult('#aq-opt-', selectedKey, data.correct_answer);
    renderVerdict('#aq-feedback', '#aq-feedback-label', !!data.is_correct);
    hideExplainStatus();
    setExplanationText(data.explanation);
    renderLevelAfterAnswer(data);
    updateNextStep(data, selectedKey);
    renderAsk();
    $('#aq-report').classList.remove('aq-hidden');
    $('#aq-btn-report').classList.remove('aq-hidden');
    $('#aq-report-status').textContent = '';
    openReport(false);
    focusOn('#aq-feedback-label');
  }

  // ── Report a question ──────────────────────────────────────────────
  function openReport(isOpen) {
    $('#aq-btn-report').setAttribute('aria-expanded', String(isOpen));
    $('#aq-report-reasons').classList.toggle('aq-hidden', !isOpen);
  }

  function sendReport(reason) {
    var question = state.currentQuestion;
    openReport(false);
    $('#aq-btn-report').focus();
    $('#aq-report-status').textContent = 'Sending…';
    post(urlReport, { reason: reason }, 20000).then(function (reply) {
      if (question !== state.currentQuestion) return;
      $('#aq-report-status').textContent = reply
        ? 'Reported. Your instructor will check it.'
        : 'Your report could not be sent. Please try again.';
      if (!reply) return;
      if (document.activeElement === $('#aq-btn-report')) focusOn('#aq-report-status');
      $('#aq-btn-report').classList.add('aq-hidden');
    });
  }

  // Shows "+2%" next to the mastery bar, and why, straight after each answer.
  function setExplanationText(text, options) {
    var isSimple = !!(options && options.modeOverride === 'simple');
    renderExplanation(isSimple ? 'explanation_already_used' : 'standard', isSimple ? 'With an analogy' : '',
      normalizeExplanationText(text));
  }

  function setExplanationLoading(message) {
    var expEl = $('#aq-explanation');
    if (!expEl) return;
    stopExplanationReadAloud();
    expEl.classList.add('aq-explanation-loading');
    expEl.removeAttribute('data-explanation-body');
    expEl.removeAttribute('data-explanation-mode');
    expEl.innerHTML = '<span class="aq-inline-spinner" aria-hidden="true"></span>' +
      '<span role="status">' + escapeHtml(message) + '</span>';
    updateReadAloudButtonState();
  }

  function showExplainStatus(message) {
    showMessage('#aq-explain-status', message);
  }

  function hideExplainStatus() {
    showMessage('#aq-explain-status', '');
  }

  function handleStartRecoveryStep() {
    if (state.recoveryStartPending) return;

    setRecoveryLoading(true, 'start');
    hideExplainStatus();

    jQuery.ajax({
      type: 'POST',
      url: urlStartRecovery,
      data: JSON.stringify({}),
      contentType: 'application/json',
      success: function (data) {
        if (!(data && data.success && data.worked_example_primer)) {
          setRecoveryLoading(false);
          showExplainStatus('Could not prepare the worked example just now.');
          return;
        }

        hideExplainStatus();
        openWorkedExampleScreen(data.worked_example_primer);
      },
      error: function () {
        setRecoveryLoading(false);
        showExplainStatus('Could not prepare the worked example just now.');
      }
    });
  }

  function handlePracticeRecoveryStep() {
    if (state.recoveryStartPending) return;

    setWorkedExampleActionLoading(true, 'practice');
    hideWorkedExampleStatus();

    jQuery.ajax({
      type: 'POST',
      url: urlPracticeRecovery,
      data: JSON.stringify({}),
      contentType: 'application/json',
      success: function (data) {
        if (!(data && data.success && data.question)) {
          setWorkedExampleActionLoading(false);
          showWorkedExampleStatus('Could not start the recovery practice just now.');
          return;
        }

        state.workedExamplePrimer = null;
        hideWorkedExampleStatus();
        setTimeout(function () {
          renderQuestion({
            success: true,
            question: data.question,
            questions_seen: state.questionsSeenSoFar,
            max_questions: state.maxQuestionsCurrent
          });
        }, 180);
      },
      error: function () {
        setWorkedExampleActionLoading(false);
        showWorkedExampleStatus('Could not start the recovery practice just now.');
      }
    });
  }

  function handleDeclineRecoveryStep() {
    if (state.recoveryStartPending) return;

    setRecoveryLoading(true, 'continue');
    jQuery.ajax({
      type: 'POST',
      url: urlDeclineRecovery,
      data: JSON.stringify({}),
      contentType: 'application/json',
      success: function (data) {
        setRecoveryLoading(false);
        if (!(data && data.success)) {
          showExplainStatus('Could not continue just now. Please try again.');
          return;
        }
        loadNextQuestion();
      },
      error: function () {
        setRecoveryLoading(false);
        showExplainStatus('Could not continue just now. Please try again.');
      }
    });
  }

  function handleContinueFromWorkedExample() {
    if (state.recoveryStartPending) return;

    setWorkedExampleActionLoading(true, 'continue');
    hideWorkedExampleStatus();

    jQuery.ajax({
      type: 'POST',
      url: urlDeclineRecovery,
      data: JSON.stringify({}),
      contentType: 'application/json',
      success: function (data) {
        setWorkedExampleActionLoading(false);
        if (!(data && data.success)) {
          showWorkedExampleStatus('Could not continue to the quiz just now.');
          return;
        }
        state.workedExamplePrimer = null;
        loadNextQuestion();
      },
      error: function () {
        setWorkedExampleActionLoading(false);
        showWorkedExampleStatus('Could not continue to the quiz just now.');
      }
    });
  }

  function setExplainSimplerButtonState(btn, isLoading) {
    if (!btn) return;
    var defaultLabel = btn.getAttribute('data-default-label') || 'Simpler explanation';
    btn.disabled = !!isLoading;
    btn.classList.toggle('aq-btn-support-disabled', !!isLoading);
    btn.textContent = isLoading ? 'Simplifying…' : defaultLabel;
    setAdaptiveActionButtonState('explain_simpler', !!isLoading, isLoading ? 'Simplifying…' : null);
  }

  function setStepByStepButtonState(btn, isLoading) {
    if (!btn) return;
    var defaultLabel = btn.getAttribute('data-default-label') || 'Work through step by step';
    btn.disabled = !!isLoading;
    btn.classList.toggle('aq-btn-support-disabled', !!isLoading);
    btn.textContent = isLoading ? 'Building steps…' : defaultLabel;
    setAdaptiveActionButtonState('step_by_step_explanation', !!isLoading, isLoading ? 'Building steps…' : null);
  }

  function setConceptBridgeButtonState(btn, isLoading) {
    if (!btn) return;
    var defaultLabel = btn.getAttribute('data-default-label') || 'Build concept bridge';
    btn.disabled = !!isLoading;
    btn.classList.toggle('aq-btn-support-disabled', !!isLoading);
    btn.textContent = isLoading ? 'Building bridge…' : defaultLabel;
    setAdaptiveActionButtonState('concept_bridge', !!isLoading, isLoading ? 'Building bridge…' : null);
  }

  function formatMs(ms) {
    if (!ms || ms <= 0) return '—';
    var seconds = Math.round(ms / 1000);
    if (seconds < 60) return seconds + 's';
    var mins = Math.floor(seconds / 60);
    var rem = seconds % 60;
    return mins + 'm ' + rem + 's';
  }

  function formatModeLabel(mode) {
    var m = String(mode || '').toLowerCase();
    if (m === 'normal_practice') return 'Normal practice';
    if (m === 'weakness_review') return 'Weakness review';
    if (m === 'challenge') return 'Challenge';
    if (m === 'auto') return 'Auto';
    return mode || '—';
  }

  function isFollowUpSession(sessionLike) {
    return String((sessionLike && sessionLike.session_origin) || '').toLowerCase() === 'followup';
  }

  function getRecommendedReviewTopics(sessionLike) {
    var recommendedTopics = normalizeTopicList(
      Array.isArray(sessionLike && sessionLike.recommended_review_topics)
        ? sessionLike.recommended_review_topics
        : []
    );

    if (recommendedTopics.length) return recommendedTopics.slice(0, 2);

    var fallbackTopic = String((sessionLike && sessionLike.recommended_review_topic) || '').trim();
    return fallbackTopic ? [fallbackTopic] : [];
  }

  function formatTopicList(topics) {
    var normalized = normalizeTopicList(topics);
    if (!normalized.length) return '';
    if (normalized.length === 1) return normalized[0];
    if (normalized.length === 2) return normalized[0] + ' and ' + normalized[1];
    return normalized.slice(0, -1).join(', ') + ', and ' + normalized[normalized.length - 1];
  }

  function formatMistakeCountLabel(count) {
    var total = parseInt(count, 10) || 0;
    return total + ' mistake' + (total === 1 ? '' : 's');
  }

  function getRecommendationData(sessionLike) {
    var title = String((sessionLike && sessionLike.recommendation_title) || '').trim();
    var text = String((sessionLike && sessionLike.recommendation_text) || (sessionLike && sessionLike.session_recommendation) || (sessionLike && sessionLike.recommendation) || '').trim();
    var code = String((sessionLike && sessionLike.recommendation_code) || '').trim();
    return {
      code: code,
      title: title,
      text: text
    };
  }

  function isPlaceholderLectureTitle(title) {
    var normalized = String(title || '').trim().toLowerCase();
    return !normalized || normalized === 'untitled content';
  }

  function getLearnerSessionLabel(sessionLike) {
    if (isFollowUpSession(sessionLike)) return 'Follow-up practice';
    return formatModeLabel(sessionLike && sessionLike.selected_mode);
  }

  function normalizeTopicList(topics) {
    if (!Array.isArray(topics)) return [];

    return topics
      .map(function (topic) { return String(topic || '').trim(); })
      .filter(function (topic, index, arr) {
        return topic && arr.indexOf(topic) === index;
      });
  }

  function getFollowUpContext(sessionLike) {
    if (isFollowUpSession(sessionLike)) {
      return null;
    }

    var topics = getRecommendedReviewTopics(sessionLike);
    var courseId = String((sessionLike && sessionLike.course_id) || '').trim();
    var contentIds = Array.isArray(sessionLike && sessionLike.selected_content_ids)
      ? sessionLike.selected_content_ids.filter(function (contentId) { return !!contentId; })
      : [];
    var questionCount = parseInt((sessionLike && sessionLike.target_questions) || state.maxQuestionsCurrent || MAX_Q, 10) || MAX_Q;

    if (!topics.length || !courseId || contentIds.length === 0) {
      return null;
    }

    return {
      topics: topics,
      topicText: formatTopicList(topics),
      courseId: courseId,
      contentIds: contentIds,
      questionCount: questionCount
    };
  }

  function startFocusedFollowUp(context) {
    if (!context) return;

    selectedCourseId = context.courseId;
    selectedContentIds = context.contentIds.slice();
    selectedMode = 'weakness_review';

    startSessionWithIds(context.contentIds, context.courseId, 'weakness_review', {
      focusTopics: context.topics,
      questionCount: context.questionCount,
      sessionOrigin: 'followup'
    });
  }

  function getSortedMasteryTopics(progressData, descending) {
    var mastery = (progressData && progressData.topic_mastery) || {};
    return Object.keys(mastery).sort(function (a, b) {
      var left = Number(mastery[a]);
      var right = Number(mastery[b]);
      if (!isFinite(left)) left = 0;
      if (!isFinite(right)) right = 0;
      return descending ? (right - left) : (left - right);
    });
  }

  function sortTopicsByMastery(topics, progressData, descending) {
    var mastery = (progressData && progressData.topic_mastery) || {};
    return normalizeTopicList(topics).slice().sort(function (a, b) {
      var left = Number(mastery[a]);
      var right = Number(mastery[b]);
      if (!isFinite(left)) left = descending ? 0 : 1;
      if (!isFinite(right)) right = descending ? 0 : 1;
      return descending ? (right - left) : (left - right);
    });
  }

  function deriveStrongTopics(progressData) {
    var mastery = (progressData && progressData.topic_mastery) || {};
    var topicLabels = (progressData && progressData.topic_labels) || {};
    var strongTopics = [];

    Object.keys(mastery).forEach(function (topic) {
      var score = Number(mastery[topic]);
      var label = String(topicLabels[topic] || '').toLowerCase();
      if (
        label === 'mastered' ||
        label === 'proficient' ||
        (isFinite(score) && score >= 0.70)
      ) {
        strongTopics.push(topic);
      }
    });

    return sortTopicsByMastery(strongTopics, progressData, true);
  }

  function deriveWeakTopics(progressData) {
    var mastery = (progressData && progressData.topic_mastery) || {};
    var topicLabels = (progressData && progressData.topic_labels) || {};
    var weakTopics = [];

    Object.keys(mastery).forEach(function (topic) {
      var score = Number(mastery[topic]);
      var label = String(topicLabels[topic] || '').toLowerCase();
      if (
        label === 'struggling' ||
        (isFinite(score) && score < 0.50)
      ) {
        weakTopics.push(topic);
      }
    });

    return sortTopicsByMastery(weakTopics, progressData, false);
  }

  function getDashboardTopicSignals(progressData) {
    var weakTopics = normalizeTopicList(progressData && progressData.weak_topics);
    var strongTopics = normalizeTopicList(progressData && progressData.strong_topics);

    return {
      weakTopics: weakTopics.length
        ? sortTopicsByMastery(weakTopics, progressData, false)
        : deriveWeakTopics(progressData),
      strongTopics: strongTopics.length
        ? sortTopicsByMastery(strongTopics, progressData, true)
        : deriveStrongTopics(progressData)
    };
  }

  function getStrongestCourseTopic(progressData, strongTopics) {
    var candidates = normalizeTopicList(strongTopics);
    if (candidates.length) return candidates[0];
    return getSortedMasteryTopics(progressData, true)[0] || '';
  }

  function getWeakestCourseTopic(progressData, weakTopics) {
    var candidates = normalizeTopicList(weakTopics);
    if (candidates.length) return candidates[0];
    return getSortedMasteryTopics(progressData, false)[0] || '';
  }

  function getLatestCourseSession(recentSessions) {
    if (!Array.isArray(recentSessions) || recentSessions.length === 0) return null;

    var sorted = recentSessions.slice().sort(function (a, b) {
      var left = new Date((a && (a.ended_at || a.started_at)) || 0).getTime();
      var right = new Date((b && (b.ended_at || b.started_at)) || 0).getTime();
      if (!isFinite(left)) left = 0;
      if (!isFinite(right)) right = 0;
      return right - left;
    });

    return sorted[0] || null;
  }

  function getRecentPerformanceSignals(recentSessions) {
    if (!Array.isArray(recentSessions) || recentSessions.length === 0) {
      return {
        recentAnswerCount: 0,
        recentCorrectCount: 0,
        recentIncorrectCount: 0,
        recentIncorrectRate: null
      };
    }

    var latestTwo = recentSessions.slice().sort(function (a, b) {
      var left = new Date((a && (a.ended_at || a.started_at)) || 0).getTime();
      var right = new Date((b && (b.ended_at || b.started_at)) || 0).getTime();
      if (!isFinite(left)) left = 0;
      if (!isFinite(right)) right = 0;
      return right - left;
    }).slice(0, 2);

    var totals = latestTwo.reduce(function (acc, session) {
      var answerCount = parseInt((session && session.target_questions), 10);
      var correctCount = parseInt((session && session.correct_answers), 10);

      if (!answerCount && session && Array.isArray(session.question_log) && session.question_log.length) {
        answerCount = session.question_log.length;
      }
      if (!isFinite(answerCount) || answerCount <= 0) return acc;

      if (!isFinite(correctCount) || correctCount < 0) correctCount = 0;
      if (correctCount > answerCount) correctCount = answerCount;

      acc.recentAnswerCount += answerCount;
      acc.recentCorrectCount += correctCount;
      acc.recentIncorrectCount += Math.max(answerCount - correctCount, 0);
      return acc;
    }, {
      recentAnswerCount: 0,
      recentCorrectCount: 0,
      recentIncorrectCount: 0,
      recentIncorrectRate: null
    });

    if (totals.recentAnswerCount > 0) {
      totals.recentIncorrectRate = totals.recentIncorrectCount / totals.recentAnswerCount;
    }

    return totals;
  }

  function chooseDashboardPerspective(model) {
    var hasRepairSignal =
      model.latestRecommendationCode === 'focused_follow_up' ||
      (typeof model.overallAccuracy === 'number' && model.overallAccuracy < 0.55) ||
      (typeof model.recentIncorrectRate === 'number' && model.recentIncorrectRate >= 0.40) ||
      model.weakTopics.length >= 3 ||
      model.weakTopics.length > (model.strongTopics.length + 1);

    if (hasRepairSignal) return 'repair';

    var strongStretchFallback =
      typeof model.recentIncorrectRate !== 'number' &&
      typeof model.overallAccuracy === 'number' &&
      model.overallAccuracy >= 0.72 &&
      model.strongTopics.length >= 3 &&
      model.weakTopics.length <= 1;

    var stretchReady =
      typeof model.overallAccuracy === 'number' &&
      model.overallAccuracy >= 0.72 &&
      (typeof model.recentIncorrectRate === 'number'
        ? model.recentIncorrectRate <= 0.25
        : strongStretchFallback) &&
      model.strongTopics.length >= 2 &&
      model.weakTopics.length < model.strongTopics.length;

    if (stretchReady) return 'stretch';

    return 'growth';
  }

  function hasAnyLearnerProgress(data) {
    if (!data) return false;

    var mastery = data.topic_mastery || {};
    var masteryCount = Object.keys(mastery).length;
    var sessionCount = parseInt(data.session_count || 0, 10) || 0;
    var totalAnswers = parseInt(data.total_answers || 0, 10) || 0;

    return !!data.has_progress || masteryCount > 0 || sessionCount > 0 || totalAnswers > 0;
  }

  function escapeHtml(str) {
    return String(str || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function handleExplainSimpler(btn) {
    if (state.explainSimplerPending) return;

    var originalExplanation = getExplanationTextFromEl();
    var formats = getExplanationFormatsState();

    if (formats.simplerText) {
      formats.simplerUsed = true;
      syncExplanationUsedUmbrella();
      setExplanationText(formats.simplerText, { modeOverride: 'simple' });
      hideExplainStatus();
      refreshNextStepPanelFromCurrentFeedback();
      return;
    }

    state.explainSimplerPending = true;
    hideExplainStatus();
    setExplainSimplerButtonState(btn, true);
    setExplanationLoading('Simplifying explanation…');

    jQuery.ajax({
      type: 'POST', url: urlExplain,
      data: JSON.stringify({}), contentType: 'application/json',
      success: function (data) {
        state.explainSimplerPending = false;
        setExplainSimplerButtonState(btn, false);

        if (data && data.success) {
          if (state.lastFeedbackContext) {
            var latestFormats = getExplanationFormatsState();
            latestFormats.simplerUsed = true;
            latestFormats.simplerText = data.simpler_explanation || '';
            syncExplanationUsedUmbrella();
          }
          setExplanationText(data.simpler_explanation, { modeOverride: 'simple' });
          hideExplainStatus();
          refreshNextStepPanelFromCurrentFeedback();
          return;
        }
        setExplanationText(originalExplanation);
        showExplainStatus('Could not simplify the explanation just now.');
      },
      error: function () {
        state.explainSimplerPending = false;
        setExplainSimplerButtonState(btn, false);
        setExplanationText(originalExplanation);
        showExplainStatus('Could not simplify the explanation just now.');
      }
    });
  }

  function handleStepByStepExplanation(btn) {
    if (state.stepByStepExplanationPending) return;

    var originalExplanation = getExplanationTextFromEl();
    var formats = getExplanationFormatsState();

    if (formats.stepByStepData) {
      formats.stepByStepUsed = true;
      syncExplanationUsedUmbrella();
      renderStepByStepExplanation(formats.stepByStepData);
      hideExplainStatus();
      refreshNextStepPanelFromCurrentFeedback();
      return;
    }

    state.stepByStepExplanationPending = true;
    hideExplainStatus();
    setStepByStepButtonState(btn, true);
    setExplanationLoading('Building step-by-step explanation…');

    jQuery.ajax({
      type: 'POST',
      url: urlStepByStep,
      data: JSON.stringify({
        selected_answer: state.lastFeedbackContext && state.lastFeedbackContext.selectedKey
      }),
      contentType: 'application/json',
      success: function (data) {
        state.stepByStepExplanationPending = false;
        setStepByStepButtonState(btn, false);

        if (data && data.success && data.step_by_step_explanation) {
          if (state.lastFeedbackContext) {
            var latestFormats = getExplanationFormatsState();
            latestFormats.stepByStepUsed = true;
            latestFormats.stepByStepData = data.step_by_step_explanation;
            syncExplanationUsedUmbrella();
          }
          renderStepByStepExplanation(data.step_by_step_explanation);
          hideExplainStatus();
          refreshNextStepPanelFromCurrentFeedback();
          return;
        }

        setExplanationText(originalExplanation);
        showExplainStatus('Could not build the step-by-step explanation just now.');
      },
      error: function () {
        state.stepByStepExplanationPending = false;
        setStepByStepButtonState(btn, false);
        setExplanationText(originalExplanation);
        showExplainStatus('Could not build the step-by-step explanation just now.');
      }
    });
  }

  function handleConceptBridge(btn) {
    if (state.conceptBridgePending) return;
    if (!state.lastFeedbackContext || !state.lastFeedbackContext.data) return;

    var originalExplanation = getExplanationTextFromEl();
    var formats = getExplanationFormatsState();
    var candidate = formats.conceptBridgeCandidate || getConceptBridgeCandidate({
      topic: state.currentQuestion && state.currentQuestion.topic
    });

    if (!candidate || !candidate.available) {
      showExplainStatus('Could not find an earlier concept to bridge from this question.');
      refreshNextStepPanelFromCurrentFeedback();
      return;
    }

    formats.conceptBridgeCandidate = candidate;

    if (formats.conceptBridgeData) {
      formats.conceptBridgeUsed = true;
      syncExplanationUsedUmbrella();
      renderConceptBridge(formats.conceptBridgeData);
      hideExplainStatus();
      refreshNextStepPanelFromCurrentFeedback();
      return;
    }

    state.conceptBridgePending = true;
    hideExplainStatus();
    setConceptBridgeButtonState(btn, true);
    setExplanationLoading('Building concept bridge…');

    jQuery.ajax({
      type: 'POST',
      url: urlConceptBridge,
      data: JSON.stringify({
        candidate: candidate,
        selected_answer: state.lastFeedbackContext.selectedKey,
        selected_content_ids: selectedContentIds.slice()
      }),
      contentType: 'application/json',
      success: function (data) {
        state.conceptBridgePending = false;
        setConceptBridgeButtonState(btn, false);

        if (data && data.success && data.concept_bridge) {
          if (state.lastFeedbackContext) {
            var latestFormats = getExplanationFormatsState();
            latestFormats.conceptBridgeUsed = true;
            latestFormats.conceptBridgeData = data.concept_bridge;
            latestFormats.conceptBridgeCandidate = candidate;
            syncExplanationUsedUmbrella();
          }
          renderConceptBridge(data.concept_bridge);
          hideExplainStatus();
          refreshNextStepPanelFromCurrentFeedback();
          return;
        }

        setExplanationText(originalExplanation);
        showExplainStatus('Could not build the concept bridge just now.');
      },
      error: function () {
        state.conceptBridgePending = false;
        setConceptBridgeButtonState(btn, false);
        setExplanationText(originalExplanation);
        showExplainStatus('Could not build the concept bridge just now.');
      }
    });
  }

  function handleSimilarQuestion() {
    if (state.questionsSeenSoFar >= state.maxQuestionsCurrent) {
      return;
    }

    showMessage('#aq-question-error', '');
    setLoading('Finding a similar question…');
    jQuery.ajax({
      type: 'POST', url: urlSimilar,
      data: JSON.stringify({}), contentType: 'application/json',
      success: function (data) {
        if (data.success) renderQuestion({ success: true, question: data.question, questions_seen: state.questionsSeenSoFar });
        else showQuestionProblem('Could not find a similar question.');
      },
      error: function () { showQuestionProblem('Could not find a similar question.'); }
    });
  }

  function loadNextQuestion() {
    showMessage('#aq-question-error', '');
    setLoading('Preparing your question…');
    askForQuestion(runtime.handlerUrl(element, 'get_question')).then(function (data) {
      if (data) renderQuestion(data);
      else showQuestionProblem('No question could be prepared just now.');
    });
  }

  // ── Results ────────────────────────────────────────────────────────
  // ── Results ────────────────────────────────────────────────────────
  function showResults(data) {
    var total = state.maxQuestionsCurrent;
    var recommendation = getRecommendationData(data);
    var followUp = recommendation.code === 'focused_follow_up' ? getFollowUpContext(data) : null;
    $('#aq-results-title').textContent = (data.session_score || state.sessionScore || 0) + ' of ' + total + ' correct';
    $('#aq-results-text').textContent = recommendation.text;
    $('#aq-results-answers').innerHTML = $('#aq-results-changes').innerHTML = waitingHtml('Loading…');

    var mainBtn = $('#aq-btn-results-main');
    mainBtn.textContent = followUp ? 'Practise ' + followUp.topicText : 'Practise again';
    mainBtn.onclick = followUp
      ? function () { startFocusedFollowUp(followUp); }
      : function () { startSessionWithIds(selectedContentIds, selectedCourseId, selectedMode, { questionCount: total }); };

    showScreen('results');
    focusOn('#aq-results-title');

    Promise.all([
      post(urlSessionHistory, { selected_course_id: selectedCourseId, limit: 1, include_questions: true }),
      post(urlProgress, { selected_course_id: selectedCourseId })
    ]).then(function (replies) {
      var session = ((replies[0] && replies[0].sessions) || [])[0];
      renderResultAnswers(session ? countedQuestions(session) : []);
      renderResultChanges(session ? countedQuestions(session) : [], replies[1], data);
    });
  }

  function waitingHtml(text) {
    return '<p class="aq-explanation-loading aq-inline-wait"><span class="aq-inline-spinner" aria-hidden="true"></span>' + text + '</p>';
  }

  // Guided steps are practice only, so they are left out of scores and reviews.
  function countedQuestions(session) {
    return (session.question_log || []).filter(function (entry) { return !entry.is_recovery_step; });
  }

  function renderResultAnswers(questions) {
    var list = $('#aq-results-answers');
    list.innerHTML = questions.length ? '' : '<p class="aq-level-text">Your answers are saved. Open Past sessions to review them.</p>';
    questions.forEach(function (question, index) {
      var row = elementFrom('<button type="button" class="aq-row">' + resultIcon(question.is_correct) +
        '<span class="aq-row-text"><strong>' + escapeHtml(question.question_text) + '</strong>' +
        '<span>' + escapeHtml(question.topic) + ' · ' + (question.is_correct ? 'Correct' : 'Wrong') + '</span></span></button>');
      row.onclick = function () {
        openReview(questions, index, function () { showScreen('results'); focusOn('#aq-results-title'); });
      };
      list.appendChild(row);
    });
  }

  function renderResultChanges(questions, progress, data) {
    var mastery = (progress && progress.topic_mastery) || {};
    var changes = {};
    questions.forEach(function (question) {
      if (typeof question.mastery_change !== 'number' || typeof mastery[question.topic] !== 'number') return;
      changes[question.topic] = (changes[question.topic] || 0) + question.mastery_change;
    });
    var html = Object.keys(changes).map(function (topic) {
      return topicRowHtml(topic, Math.round(mastery[topic] * 100), Math.round((mastery[topic] - changes[topic]) * 100));
    }).join('');
    // Sessions from before changes were saved per answer: show the lecture averages instead.
    if (!html) {
      html = (data.content_mastery_summaries || []).map(function (item) {
        return topicRowHtml(item.title || 'Lecture', Math.round(item.avg_mastery_after * 100), Math.round(item.avg_mastery_before * 100));
      }).join('');
    }
    $('#aq-results-changes').innerHTML = html || '<p class="aq-level-text">The change could not be loaded. Open My progress to see your level.</p>';
  }

  // ── My progress ────────────────────────────────────────────────────
  // Topics that are no longer in any lecture are left out. Nothing is deleted.
  function keepCurrentTopics(progress) {
    var kept = {};
    var hidden = 0;
    var mastery = progress.topic_mastery || {};
    Object.keys(mastery).forEach(function (topic) {
      if (lectureOfTopic(topic, progress.content_items)) kept[topic] = mastery[topic];
      else hidden += 1;
    });
    function isKept(topic) { return topic in kept; }
    return Object.assign({}, progress, {
      topic_mastery: kept,
      weak_topics: normalizeTopicList(progress.weak_topics).filter(isKept),
      strong_topics: normalizeTopicList(progress.strong_topics).filter(isKept),
      hidden_topics: hidden
    });
  }

  function buildDashboardModel(progress, sessions, mistakeGroups) {
    function isCurrent(topic) { return !!lectureOfTopic(topic, progress.content_items); }
    var recentSignals = getRecentPerformanceSignals(sessions);
    var topicSignals = getDashboardTopicSignals(progress);
    var latestSession = getLatestCourseSession(sessions);
    var model = {
      progress: progress,
      sessions: sessions,
      mistakes: listMistakes(mistakeGroups).filter(function (mistake) { return isCurrent(mistake.topic); }),
      overallAccuracy: typeof progress.overall_accuracy === 'number' ? progress.overall_accuracy : null,
      recentIncorrectRate: recentSignals.recentIncorrectRate,
      weakTopics: topicSignals.weakTopics,
      strongTopics: topicSignals.strongTopics,
      latestRecommendationCode: getRecommendationData(latestSession).code,
      strongestTopic: getStrongestCourseTopic(progress, topicSignals.strongTopics),
      weakestTopic: getWeakestCourseTopic(progress, topicSignals.weakTopics)
    };
    model.reviewTopic = getRecommendedReviewTopics(latestSession).filter(isCurrent)[0] || model.weakestTopic;
    model.perspective = chooseDashboardPerspective(model);
    return model;
  }

  // One entry per lecture and topic, most recent first.
  function listMistakes(groups) {
    var mistakes = [];
    (groups || []).forEach(function (group) {
      if (isPlaceholderLectureTitle(group.lecture_title)) return;
      (group.topics || []).forEach(function (topic) {
        mistakes.push({
          lectureKey: group.lecture_key,
          topic: topic.topic || 'General',
          total: parseInt(topic.mistake_count, 10) || 0,
          latestAt: topic.latest_at
        });
      });
    });
    return mistakes.sort(function (a, b) { return new Date(b.latestAt || 0) - new Date(a.latestAt || 0); });
  }

  function loadDashboard(origin) {
    state.dashboardOrigin = origin;
    setLoading('Loading your progress…');
    Promise.all([
      post(urlProgress, { selected_course_id: selectedCourseId }),
      post(urlSessionHistory, { selected_course_id: selectedCourseId, limit: 3, include_questions: false }, 8000),
      post(urlMistakeJournal, { selected_course_id: selectedCourseId }, 8000)
    ]).then(function (replies) {
      if (!replies[0]) {
        goHomeWithError('Your progress could not be loaded. Please try again.');
        return;
      }
      renderDashboard(buildDashboardModel(
        keepCurrentTopics(replies[0]), (replies[1] && replies[1].sessions) || [], (replies[2] && replies[2].groups) || []));
    });
  }

  function lectureOfTopic(topic, items) {
    return (items || []).filter(function (item) { return normalizeTopicList(item.topics).indexOf(topic) !== -1; })[0] || null;
  }

  function renderDashboard(model) {
    var progress = model.progress;
    var hasProgress = hasAnyLearnerProgress(progress);
    var facts = [count(progress.session_count || 0, 'session'), count(progress.total_answers || 0, 'answer')];
    if (typeof progress.overall_accuracy === 'number') facts.push(percentText(progress.overall_accuracy) + ' correct');
    $('#aq-dashboard-summary').textContent = [selectedCourseName, hasProgress ? facts.join(', ') : ''].filter(Boolean).join(' · ');
    $('#aq-btn-dashboard-back').textContent = state.dashboardOrigin === 'results' ? 'Back to results' : 'Back to start';
    showMessage('#aq-dashboard-error', '');

    renderDashboardAdvice(model, hasProgress);
    $('#aq-dashboard-body').classList.toggle('aq-hidden', !hasProgress);

    var mastery = progress.topic_mastery || {};
    renderWithMore('#aq-dashboard-topics', '#aq-btn-all-topics', getSortedMasteryTopics(progress, false), 6,
      'Show all ' + Object.keys(mastery).length + ' topics', function (topic) {
        var level = Math.round(mastery[topic] * 100);
        var lecture = lectureOfTopic(topic, progress.content_items);
        return elementFrom(topicRowHtml(topic, level, null,
          (lecture && typeof lecture.week === 'number' ? 'Week ' + lecture.week + ' · ' : '') + LEVELS[levelIndex(level)].name + ' questions'));
      });

    if (!Object.keys(mastery).length) $('#aq-dashboard-topics').innerHTML = '<p class="aq-level-text">No level yet in your current lectures.</p>';
    showMessage('#aq-hidden-topics', progress.hidden_topics
      ? count(progress.hidden_topics, 'older topic') + (progress.hidden_topics === 1 ? ' is' : ' are') + ' not shown, because your lectures no longer have ' +
        (progress.hidden_topics === 1 ? 'it.' : 'them.')
      : '');

    renderWithMore('#aq-dashboard-mistakes', '#aq-btn-all-mistakes', model.mistakes, 3,
      'Show all ' + model.mistakes.length + ' topics with mistakes', function (mistake) {
        var row = elementFrom('<div class="aq-row"><span class="aq-row-text"><strong>' + escapeHtml(mistake.topic) + '</strong>' +
          '<span>' + formatMistakeCountLabel(mistake.total) + (mistake.latestAt ? ', latest ' + dateText(mistake.latestAt) : '') + '</span></span>' +
          '<button type="button" class="aq-second-btn aq-small-btn">Review</button></div>');
        row.querySelector('button').setAttribute('aria-label', 'Review mistakes in ' + mistake.topic);
        row.querySelector('button').onclick = function () { openMistakes(mistake); };
        return row;
      });
    if (!model.mistakes.length) $('#aq-dashboard-mistakes').innerHTML = '<p class="aq-level-text">No mistakes to review.</p>';

    $('#aq-dashboard-sessions').innerHTML = model.sessions.length
      ? '<table class="aq-table"><thead><tr><th scope="col">Date</th><th scope="col">Mode</th><th scope="col">Correct</th></tr></thead><tbody>' +
        model.sessions.map(function (session) {
          return '<tr><th scope="row">' + dateText(session.ended_at || session.started_at) + '</th><td>' +
            escapeHtml(getLearnerSessionLabel(session)) + '</td><td>' + sessionScore(session) + '</td></tr>';
        }).join('') + '</tbody></table>'
      : '<p class="aq-level-text">No finished sessions yet.</p>';
    $('#aq-btn-view-all-sessions').classList.toggle('aq-hidden', !model.sessions.length);

    showScreen('dashboard');
    focusOn('#aq-dashboard-title');
  }

  function sessionScore(session) {
    return (session.correct_answers || 0) + ' of ' + (session.target_questions || session.questions_answered || 0);
  }

  // One suggestion, chosen from the learner's signals: repair, stretch or keep growing.
  function renderDashboardAdvice(model, hasProgress) {
    var title = 'Nothing practised yet';
    var text = 'Your level and mistakes will appear here after your first session.';
    var label = 'Start practising';
    var action = goHome;

    if (hasProgress && model.perspective === 'repair' && model.reviewTopic) {
      var topic = model.reviewTopic;
      var lecture = lectureOfTopic(topic, model.progress.content_items);
      var mistakes = model.mistakes.filter(function (mistake) { return mistake.topic === topic; })
        .reduce(function (sum, mistake) { return sum + mistake.total; }, 0);
      title = 'Next: ' + topic;
      text = (topic === model.weakestTopic ? 'Your lowest topic' : 'This topic needs another look') +
        (mistakes ? ', with ' + formatMistakeCountLabel(mistakes) + ' so far.' : '.');
      if (lecture) {
        label = 'Practise now';
        action = function () {
          startFocusedFollowUp({ topics: [topic], courseId: selectedCourseId, contentIds: [lecture.id], questionCount: 5 });
        };
      }
    } else if (hasProgress && model.perspective === 'stretch') {
      title = 'You are ready for harder questions';
      text = model.strongestTopic + ' is your strongest topic. Choose Challenge for lectures where it is open.';
      label = 'Choose a lecture';
    } else if (hasProgress) {
      title = 'Next: another practice session';
      text = model.weakestTopic
        ? model.weakestTopic + ' has the most room to grow.'
        : 'Regular practice keeps your level moving.';
    }

    $('#aq-dashboard-next-title').textContent = title;
    $('#aq-dashboard-next-text').textContent = text;
    $('#aq-btn-dashboard-next').textContent = label;
    $('#aq-btn-dashboard-next').onclick = action;
  }

  function openMistakes(mistake) {
    setLoading('Loading your mistakes…');
    post(urlMistakeReview, {
      selected_course_id: selectedCourseId, lecture_key: mistake.lectureKey, topic: mistake.topic
    }).then(function (data) {
      function back() { showScreen('dashboard'); focusOn('#aq-dashboard-title'); }
      if (data && data.entries && data.entries.length) {
        openReview(data.entries, 0, back);
        return;
      }
      back();
      showMessage('#aq-dashboard-error', 'These mistakes could not be loaded. Please try again.');
    });
  }

  // ── Past sessions ──────────────────────────────────────────────────
  var HISTORY_PAGE_SIZE = 8;

  function loadFullSessionHistory(origin) {
    state.historyOrigin = origin;
    setLoading('Loading your sessions…');
    post(urlSessionHistory, { selected_course_id: selectedCourseId, limit: 50, include_questions: true }).then(function (data) {
      state.historySessions = (data && data.sessions) || [];
      state.historyShown = HISTORY_PAGE_SIZE;
      showMessage('#aq-history-error', data ? '' : 'Your sessions could not be loaded. Please try again.');
      $('#aq-btn-history-back').textContent = origin === 'dashboard' ? 'Back to My progress' : 'Back to start';
      $('#aq-history-summary').textContent = [selectedCourseName, data && !state.historySessions.length ? 'No finished sessions yet' : '']
        .filter(Boolean).join(' · ');
      renderHistory();
      showScreen('history');
      focusOn('#aq-history-title');
    });
  }

  function renderHistory() {
    var list = $('#aq-history-list');
    list.innerHTML = '';
    state.historySessions.slice(0, state.historyShown).forEach(function (session) {
      var questions = countedQuestions(session);
      var followUp = getFollowUpContext(session);
      var best = session.strongest_topic_this_session;
      var weakest = session.weakest_topic_this_session;
      var topics = best && weakest && best !== weakest ? 'Best: ' + best + '. Needs practice: ' + weakest + '.' : '';
      var row = elementFrom('<div class="aq-row aq-row-wide"><span class="aq-row-text">' +
        '<strong>' + sessionScore(session) + ' correct · ' + escapeHtml(getLearnerSessionLabel(session)) + '</strong>' +
        '<span>' + dateText(session.ended_at || session.started_at, true) +
        ((session.selected_content_titles || []).length ? ' · ' + escapeHtml(session.selected_content_titles.join(', ')) : '') + '</span>' +
        (topics ? '<span>' + escapeHtml(topics) + '</span>' : '') +
        '</span><span class="aq-row-actions"></span></div>');
      var actions = row.querySelector('.aq-row-actions');
      function addAction(label, handler) {
        var btn = elementFrom('<button type="button" class="aq-second-btn aq-small-btn"></button>');
        btn.textContent = label;
        btn.onclick = handler;
        actions.appendChild(btn);
      }
      if (questions.length) {
        addAction('Review', function () {
          openReview(questions, 0, function () { showScreen('history'); focusOn('#aq-history-title'); });
        });
      }
      if (followUp) addAction('Practise weak topics', function () { startFocusedFollowUp(followUp); });
      list.appendChild(row);
    });
    $('#aq-btn-history-more').classList.toggle('aq-hidden', state.historySessions.length <= state.historyShown);
  }

  // ── Review of past questions ───────────────────────────────────────
  var reviewState = { items: [], index: 0, back: null };

  function openReview(items, index, back) {
    reviewState = { items: items, index: index || 0, back: back };
    renderReview();
    showScreen('review');
    focusOn('#aq-review-question-text');
  }

  function moveReview(step) {
    var next = reviewState.index + step;
    if (next < 0 || next >= reviewState.items.length) return;
    reviewState.index = next;
    renderReview();
    focusOn('#aq-review-question-text');
  }

  function closeReview() {
    if (reviewState.back) reviewState.back();
  }

  function renderReview() {
    var question = reviewState.items[reviewState.index];
    var total = reviewState.items.length;
    $('#aq-review-counter').textContent = 'Reviewing ' + (reviewState.index + 1) + ' of ' + total;
    renderSteps('#aq-review-steps', reviewState.index, Math.min(total, 20));
    $('#aq-review-topic').textContent = question.topic || 'General';
    $('#aq-review-question-text').textContent = question.question_text || question.question_id || 'This question was not saved.';
    renderPastOptions($('#aq-review-options'), question.options, question.selected_answer, question.correct_answer);
    renderVerdict('#aq-review-verdict', '#aq-review-label', !!question.is_correct);
    $('#aq-review-explanation').textContent = question.explanation || 'No explanation was saved for this question.';

    var context = question.recovery_context || {};
    var change = typeof question.mastery_change === 'number' ? Math.round(question.mastery_change * 100) : 0;
    var facts = [
      ['Difficulty', LEVELS[Math.max(1, Math.min(5, question.difficulty || 3)) - 1].name],
      ['Time', formatMs(question.time_spent_ms)],
      ['How sure', { low: 'Not sure', medium: 'Somewhat', high: 'Very sure' }[question.confidence]],
      ['Level', change ? (change > 0 ? '+' : '−') + Math.abs(change) + '%' : ''],
      ['Answered', dateText(question.session_ended_at || question.logged_at, true)],
      ['Guided step', context.guided_recovery_used
        ? (context.recovery_outcome === 'recovered' ? 'Taken, answered correctly' : 'Taken')
        : context.worked_example_primer_used ? 'Solved example viewed' : '']
    ];
    $('#aq-review-facts').innerHTML = facts.filter(function (fact) { return fact[1] && fact[1] !== '—'; }).map(function (fact) {
      return '<div><dt>' + fact[0] + '</dt><dd>' + escapeHtml(fact[1]) + '</dd></div>';
    }).join('');

    $('#aq-btn-review-prev').disabled = reviewState.index === 0;
    var nextBtn = $('#aq-btn-review-next');
    var isLast = reviewState.index === total - 1;
    nextBtn.textContent = isLast ? 'Close review' : 'Next';
    nextBtn.onclick = isLast ? closeReview : function () { moveReview(1); };
  }

  // Answer choices that can no longer be changed.
  function renderPastOptions(wrap, options, chosenKey, correctKey) {
    wrap.innerHTML = ['A', 'B', 'C', 'D'].filter(function (key) { return options && options[key]; }).map(function (key) {
      var kind = key === correctKey ? 'correct' : key === chosenKey ? 'incorrect' : 'is-other';
      var note = key === chosenKey ? 'Your answer' : key === correctKey ? 'Correct answer' : '';
      return '<div class="aq-opt is-past ' + kind + '"><span class="aq-opt-key">' + key + '</span>' +
        '<span class="aq-opt-text">' + escapeHtml(options[key]) + '</span><span class="aq-opt-note">' + note + '</span></div>';
    }).join('');
  }

  // ── Session start ───────────────────────────────────────────────────
  function startSessionWithIds(ids, courseId, mode, options) {
    options = options || {};
    var questionCount = parseInt(options.questionCount, 10) || MAX_Q;
    var focusTopics = normalizeTopicList(options.focusTopics);
    var sessionOrigin = String(options.sessionOrigin || 'standard').toLowerCase();
    var normalizedIds = Array.isArray(ids) ? ids.slice() : [];
    var activeCourseId = courseId || selectedCourseId;

    selectedCourseId = activeCourseId;
    selectedContentIds = normalizedIds.slice();
    selectedMode = mode || 'normal_practice';
    state.questionsSeenSoFar = 0;
    state.sessionScore = 0;
    state.lastTopic = '—';
    state.level = null;
    state.lastDifficulty = 3;
    setLoading('Preparing your quiz…');
    jQuery.ajax({
      type: 'POST', url: urlStart,
      data: JSON.stringify({
        question_count: questionCount,
        selected_course_id: activeCourseId,
        content_ids: normalizedIds,
        mode: selectedMode,
        session_origin: sessionOrigin,
        focus_topics: focusTopics
      }),
      contentType: 'application/json',
      success: function (data) {
        if (!data || data.success === false) {
          goHomeWithError((data && (data.message || data.error)) || 'The quiz could not start. Please try again.');
          return;
        }
        if (data && data.diagnostic_needed) {
          state.maxQuestionsCurrent = questionCount;
          startDiagnosticFlow(data);
        } else {
          state.maxQuestionsCurrent = questionCount;
          loadNextQuestion();
        }
      },
      error: function () { goHomeWithError('The quiz server is not reachable. Please try again.'); }
    });
  }

  function startDiagnosticFlow(data) {
    diagState.items = data.diagnostic_items || [];
    diagState.totalItems = diagState.items.length;
    diagState.itemIndex = 0;
    diagState.questionIndex = 0;
    diagState.totalQuestions = getDiagnosticTotalPlannedQuestions();
    diagState.answered = false;
    diagState.summaryPerItem = {};

    loadDiagnosticQuestion();
  }

  function loadDiagnosticQuestion() {
    setLoading('Preparing assessment question…');
    askForQuestion(urlGetDiagQ).then(function (data) {
      if (data) renderDiagnosticQuestion(data);
      else goHomeWithError('The next question could not be prepared. Please try again.');
    });
  }

  function renderDiagnosticQuestion(data) {
    var q = data.question;
    diagState.answered = false;
    diagState.questionStart = Date.now();
    diagState.itemIndex = data.item_index || 0;
    diagState.questionIndex = data.question_index || 0;

    var currentItemTarget = data.total_questions || getDiagnosticTargetForItem(diagState.items[diagState.itemIndex]);
    var subEl = $('#aq-diag-sub');
    var itemLbl = $('#aq-diag-item-label');

    if (subEl) {
      subEl.textContent = currentItemTarget + ' questions on "' + (data.content_title || 'this lecture') +
        '". They set the level you start from. This is not graded.';
    }

    if (itemLbl) {
      itemLbl.textContent = data.total_items > 1
        ? 'Lecture ' + (data.item_index + 1) + ' / ' + data.total_items
        : '';
    }

    $('#aq-diag-progress-label').textContent = 'Question ' + (diagState.questionIndex + 1) + ' of ' + currentItemTarget;
    renderSteps('#aq-diag-steps', diagState.questionIndex, currentItemTarget);
    $('#aq-diag-badge-topic').textContent = q.topic || data.topic || 'General';
    $('#aq-diag-question-text').textContent = q.question;

    diagState.feedbackShown = false;
    diagState.chosenKey = null;
    renderOptions('#aq-diag-opt-', q.options, handleDiagnosticOption);
    $('#aq-diag-feedback').classList.add('aq-hidden');
    showMessage('#aq-diag-error', '');
    renderDiagnosticAsk();

    showScreen('diagnostic');
    focusOn('#aq-diag-question-text');
  }

  function renderDiagnosticAsk() {
    renderCheckButton('#aq-diag-btn-check', diagState.chosenKey, diagState.answered && !diagState.feedbackShown);
    if (diagState.feedbackShown) $('#aq-diag-btn-check').classList.add('aq-hidden');
    $('#aq-diag-btn-next').classList.toggle('aq-hidden', !diagState.feedbackShown);
  }

  function handleDiagnosticOption(key) {
    if (diagState.answered) return;
    diagState.chosenKey = key;
    diagState.chosenAt = Date.now();
    markChosen('#aq-diag-opt-', key);
    showMessage('#aq-diag-error', '');
    if (settings.answer_mode === 'instant') sendDiagnosticAnswer();
    else renderDiagnosticAsk();
  }

  function sendDiagnosticAnswer() {
    if (diagState.answered || !diagState.chosenKey) return;
    var chosenKey = diagState.chosenKey;
    diagState.answered = true;
    showMessage('#aq-diag-error', '');
    lockOptions('#aq-diag-opt-', true);
    renderDiagnosticAsk();

    function allowRetry() {
      diagState.answered = false;
      lockOptions('#aq-diag-opt-', false);
      renderDiagnosticAsk();
      showMessage('#aq-diag-error', 'Your answer was not sent. Please try again.');
    }

    jQuery.ajax({
      type: 'POST',
      url: urlSubmitDiagA,
      data: JSON.stringify({
        selected_answer: chosenKey,
        time_spent_ms: diagState.chosenAt - (diagState.questionStart || diagState.chosenAt)
      }),
      contentType: 'application/json',
      success: function (data) {
        if (!data || data.success === false) allowRetry();
        else renderDiagnosticFeedback(data, chosenKey);
      },
      error: allowRetry
    });
  }

  function renderDiagnosticFeedback(data, selectedKey) {
    diagState.feedbackShown = true;
    markResult('#aq-diag-opt-', selectedKey, data.correct_answer);
    renderVerdict('#aq-diag-feedback', '#aq-diag-feedback-label', !!data.is_correct);
    $('#aq-diag-explanation').textContent = data.explanation || '';

    var nextBtn = $('#aq-diag-btn-next');
    nextBtn.textContent = !data.last_question_for_item
      ? 'Next question'
      : data.last_item ? 'See your starting level' : 'Next lecture';
    nextBtn.onclick = function () { advanceDiagnostic(data); };
    renderDiagnosticAsk();
    focusOn('#aq-diag-feedback-label');
  }

  function advanceDiagnostic(data) {
    if (data.last_question_for_item) {
      setLoading('Analysing your responses…');
      jQuery.ajax({
        type: 'POST', url: urlCompleteDiag,
        data: JSON.stringify({}), contentType: 'application/json',
        success: function (result) {
          if (!result.success) {
            goHomeWithError(result.error || 'Your starting level could not be saved. Please try again.');
            return;
          }

          // Store for summary screen
          var cid = result.content_id;
          diagState.summaryPerItem[cid] = {
            title: result.content_title || cid,
            correct: result.correct_answers,
            total: result.total_questions,
            baseline: result.lecture_baseline,
            label: result.lecture_label,
            topicMasteries: result.topic_masteries || {},
          };

          if (result.all_done) {
            showDiagnosticSummary();
          } else {
            // XBlock already advanced item_index — just load next question
            diagState.itemIndex = (diagState.itemIndex + 1);
            diagState.questionIndex = 0;
            loadDiagnosticQuestion();
          }
        },
        error: function () {
          goHomeWithError('Your starting level could not be saved. Please try again.');
        }
      });

    } else {
      // Next question within same item
      diagState.questionIndex += 1;
      loadDiagnosticQuestion();
    }
  }

  function showDiagnosticSummary() {
    $('#aq-diag-results-list').innerHTML = Object.keys(diagState.summaryPerItem).map(function (id) {
      var lecture = diagState.summaryPerItem[id];
      var topics = Object.keys(lecture.topicMasteries).map(function (topic) {
        var level = Math.round(lecture.topicMasteries[topic] * 100);
        return topicRowHtml(topic, level, null, 'Starts with ' + LEVELS[levelIndex(level)].name.toLowerCase() + ' questions');
      }).join('');
      return '<h3 class="aq-section-title">' + escapeHtml(lecture.title) + '</h3>' +
        '<p class="aq-level-text">' + lecture.correct + ' of ' + lecture.total + ' correct</p>' + topics;
    }).join('');
    showScreen('diagnostic-results');
    focusOn('#aq-diag-results-title');
  }

  function finalizeDiagnosticSession() {
    setLoading('Preparing your quiz…');
    post(urlFinalizeSession).then(function (data) {
      if (data) loadNextQuestion();
      else goHomeWithError('The quiz could not start. Your starting level is saved, so you can start again from here.');
    });
  }

  // ── Buttons and keys ───────────────────────────────────────────────
  element.querySelectorAll('[data-aq-home]').forEach(function (btn) { btn.onclick = goHome; });
  settingsButtons().forEach(function (btn) {
    btn.onclick = function (event) {
      event.stopPropagation();
      if (btn.getAttribute('aria-expanded') === 'true') closeSettings(true);
      else openSettings();
    };
  });

  var clicks = {
    '#aq-btn-start-retry': function () { loadStart(); },
    '#aq-btn-select-all': toggleAllLectures,
    '#aq-btn-resume': resumeSession,
    '#aq-btn-progress-start': function () { loadDashboard('start'); },
    '#aq-btn-history-start': function () { loadFullSessionHistory('start'); },
    '#aq-btn-help': function () { showScreen('help'); focusOn('#aq-help-title'); },
    '#aq-btn-settings-close': function () { closeSettings(true); },
    '#aq-btn-check': sendChosenAnswer,
    '#aq-btn-leave': goHome,
    '#aq-time-thinking': function () { handleTimeContextChoice('thinking'); },
    '#aq-time-distracted': function () { handleTimeContextChoice('distracted'); },
    '#aq-time-skip': function () { handleTimeContextChoice('unknown'); },
    '#aq-confidence-low': function () { setConfidenceSelection('low'); },
    '#aq-confidence-medium': function () { setConfidenceSelection('medium'); },
    '#aq-confidence-high': function () { setConfidenceSelection('high'); },
    '#aq-btn-report': function () { openReport($('#aq-report-reasons').classList.contains('aq-hidden')); },
    '#aq-diag-btn-check': sendDiagnosticAnswer,
    '#aq-btn-diag-start': finalizeDiagnosticSession,
    '#aq-btn-worked-example-continue': handleContinueFromWorkedExample,
    '#aq-btn-worked-example-practice': handlePracticeRecoveryStep,
    '#aq-btn-progress': function () { loadDashboard('results'); },
    '#aq-btn-retry': goHome,
    '#aq-btn-dashboard-back': function () {
      if (state.dashboardOrigin !== 'results') { goHome(); return; }
      showScreen('results');
      focusOn('#aq-results-title');
    },
    '#aq-btn-view-all-sessions': function () { loadFullSessionHistory('dashboard'); },
    '#aq-btn-history-back': function () {
      if (state.historyOrigin === 'dashboard') loadDashboard(state.dashboardOrigin);
      else goHome();
    },
    '#aq-btn-history-more': function () { state.historyShown += HISTORY_PAGE_SIZE; renderHistory(); },
    '#aq-btn-review-prev': function () { moveReview(-1); },
    '#aq-btn-review-close': closeReview
  };
  Object.keys(clicks).forEach(function (sel) { $(sel).onclick = clicks[sel]; });

  $('#aq-report-reasons').onclick = function (event) {
    var button = event.target.closest('[data-aq-report]');
    if (button) sendReport(button.getAttribute('data-aq-report'));
  };
  $('#aq-course').onchange = changeCourse;
  $('#aq-find-text').oninput = renderLectures;
  $('#aq-content-list').onchange = changeLectures;
  $('#aq-start-form').onsubmit = submitStart;
  $('#aq-start-form').addEventListener('change', function (event) {
    if (event.target.name === 'mode') {
      startState.modeTouched = true;
      selectedMode = event.target.value;
    }
    if (event.target.name === 'count') updateStart();
  });

  $('#aq-settings').addEventListener('change', saveSettings);
  $('#aq-explanation').addEventListener('click', changeExplanationStep);
  $('#aq-settings').addEventListener('submit', function (event) { event.preventDefault(); });
  $('#aq-settings').addEventListener('keydown', function (event) {
    if (event.key === 'Escape') closeSettings(true);
  });
  element.addEventListener('click', function (event) {
    if (!$('#aq-settings').contains(event.target)) closeSettings();
  });

  $('#aq-screen-review').addEventListener('keydown', function (event) {
    if (event.key === 'ArrowLeft') moveReview(-1);
    else if (event.key === 'ArrowRight') moveReview(1);
    else if (event.key === 'Escape') closeReview();
  });

  // A to D choose an answer. Not with Ctrl, Cmd or Alt, so copying text (Ctrl+C) stays copying.
  document.addEventListener('keydown', function (e) {
    if (e.ctrlKey || e.metaKey || e.altKey || !e.key) return;
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) || e.target.isContentEditable) return;
    var key = e.key.toUpperCase();
    if (['A', 'B', 'C', 'D'].indexOf(key) === -1) return;
    ['#aq-opt-', '#aq-diag-opt-'].forEach(function (prefix) {
      var btn = $(prefix + key);
      if (btn && btn.offsetParent && !btn.disabled) {
        e.preventDefault();
        btn.click();
        btn.focus();
      }
    });
  });

  // ── First view ─────────────────────────────────────────────────────
  $('#aq-start-title').textContent = DISPLAY_NAME;
  element.querySelectorAll('#aq-start-form input[name="count"]').forEach(function (input) {
    input.checked = parseInt(input.value, 10) === MAX_Q;
  });
  if (!element.querySelector('#aq-start-form input[name="count"]:checked')) {
    element.querySelector('#aq-start-form input[name="count"][value="10"]').checked = true;
  }
  applyAppearance();
  // The page's own dark switch changes a class, so follow it while the quiz is open.
  new MutationObserver(applyAppearance).observe(document.body, { attributes: true, attributeFilter: ['class'] });
  showScreen('start');
  loadStart();
}
