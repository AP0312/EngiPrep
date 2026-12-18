// -- VIEWS --

function showView(name) {
  document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
  document.getElementById(`${name}-view`).classList.add('active');

  // Hide all top bars, then show the right one
  document.getElementById('top-bar-landing').style.display = name === 'landing' ? '' : 'none';
  document.getElementById('top-bar-study').style.display = name === 'study' ? '' : 'none';
  document.getElementById('top-bar-interview').style.display = name === 'interview' ? '' : 'none';

  // Hide the top-bar entirely on the home page
  const topBar = document.querySelector('.top-bar');
  if (topBar) topBar.style.display = name === 'home' ? 'none' : 'block';
}

function enterApp() {
  showView('landing');
}

function enterAppWithCategory(category) {
  showView('landing');
  // Select the category tab
  selectedCategory = category;
  document.querySelectorAll('.cat-tab').forEach(t => t.classList.remove('selected'));
  const tab = document.querySelector(`.cat-tab[data-cat="${category}"]`);
  if (tab) tab.classList.add('selected');
  renderProblems();
}

// ── MODE SELECTION ──

function selectMode(el) {
  document.querySelectorAll('.mode-btn').forEach(b => b.classList.remove('selected'));
  el.classList.add('selected');
  interviewMode = el.dataset.mode;
}

// ── START INTERVIEW ──

async function startDirectInterview(problemId) {
  let problem = typeof allProblems !== 'undefined' ? allProblems.find(p => String(p.id) === String(problemId)) : null;
  if (!problem || !problem._ephemeral) {
    const res = await fetch('/api/problems/' + problemId);
    problem = await res.json();
  }
  currentInterviewProblem = problem;
  currentInterviewProblemId = String(problemId);
  await startInterview(problem.category, problemId);
}

async function startRandomInterview() {
  const roundType = document.getElementById('round-type-select')?.value || 'dsa';
  if (roundType === 'system_design' || roundType === 'behavioral') {
    await startInterview(roundType, null);
    return;
  }
  const filtered = getFilteredProblems();
  if (filtered.length > 0) {
    const randomProblem = filtered[Math.floor(Math.random() * filtered.length)];
    await startDirectInterview(randomProblem.id);
    return;
  }
  const focus = selectedCategory === 'all' ? 'general' : selectedCategory;
  await startInterview(focus, null);
}

async function startSelectedRound() {
  await startRandomInterview();
}

async function startInterview(focus, problemId) {
  const btn = document.getElementById('start-btn');
  btn.disabled = true;
  btn.textContent = 'Starting...';

  try {
    const roundType = document.getElementById('round-type-select')?.value || 'dsa';
    const timedMode = !!document.getElementById('timed-mode-checkbox')?.checked;
    const voiceLang = document.getElementById('voice-lang-select')?.value || 'en';
    const body = {
      focus,
      mode: interviewMode,
      language: currentLanguage,
      round_type: roundType,
      timed_minutes: timedMode ? 45 : 0,
      voice_lang: voiceLang,
    };
    if (problemId && (roundType === 'dsa' || roundType === 'lld')) body.problem_id = problemId;

    const res = await fetch('/api/sessions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const data = await res.json();

    if (data.error) {
      if (data.error.includes('OPENAI_API_KEY')) {
        document.getElementById('key-modal').style.display = 'flex';
      } else {
        alert(data.error);
      }
      return;
    }

    currentSessionId = data.id;
    currentInterviewProblemId = problemId != null ? String(problemId) : null;
    interviewTutorHistory = [];
    if (typeof resetHintLadder === 'function') resetHintLadder();
    const tutorMessages = document.getElementById('interview-tutor-messages');
    if (tutorMessages) tutorMessages.innerHTML = '<div class="study-chat-placeholder">Ask for hints, concept explanations, or complexity guidance. The tutor won\'t give away the solution.</div>';
    setTutorSidebar(false);
    const problem = problemId != null ? allProblems.find(p => String(p.id) === String(problemId)) : null;
    currentInterviewProblem = problem || null;
    const title = problem ? problem.title : 'Technical Interview';
    const starterCode = problem?.starter_code || '# Write your solution here\n\n';
    originalStarterCode = starterCode;
    translatedCodeCache = { python: starterCode };
    document.getElementById('top-bar-title').textContent = title;
    document.getElementById('chat-messages').innerHTML =
      problem ? renderInterviewProblemHeader(problem) : '';
    editor.setValue(starterCode);
    resetOutputPanel();

    const studyBtn = document.getElementById('interview-study-btn');
    if (studyBtn) studyBtn.style.display = problemId ? '' : 'none';

    const refPanel = document.getElementById('ref-panel');
    refPanel.style.display = 'none';
    if (problemId) {
      // For ephemeral problems, use data already in memory
      if (problem && problem._ephemeral) {
        document.getElementById('ref-panel-body').innerHTML = buildReferenceContent(problem);
      } else {
        fetch(`/api/problems/${problemId}`).then(r => r.json()).then(fullProblem => {
          document.getElementById('ref-panel-body').innerHTML = buildReferenceContent(fullProblem);
        }).catch(() => { });
      }
    }

    if (interviewMode === 'voice') {
      document.getElementById('text-input-area').style.display = 'none';
      document.getElementById('voice-controls').style.display = '';
    } else {
      document.getElementById('text-input-area').style.display = '';
      document.getElementById('voice-controls').style.display = 'none';
    }

    showView('interview');
    setTimeout(() => editor.refresh(), 100);
    startTimer(timedMode ? 45 * 60 : 0);

    if (interviewMode === 'voice') {
      await startVoiceSession(focus);
    } else {
      await streamInterviewStart(currentSessionId);
    }
  } finally {
    btn.disabled = false;
    btn.textContent = 'Surprise Me';
  }
}

async function resumeSession(id) {
  const drawer = document.getElementById('history-drawer');
  if (drawer.classList.contains('open')) toggleHistoryDrawer();
  currentSessionId = id;
  const res = await fetch(`/api/sessions/${id}`);
  const session = await res.json();

  const title = session.problem_title || 'Technical Interview';
  document.getElementById('top-bar-title').textContent = title;

  document.getElementById('text-input-area').style.display = '';
  document.getElementById('voice-controls').style.display = 'none';
  currentLanguage = session.language || 'python';
  const langSelect = document.getElementById('lang-select');
  if (langSelect) langSelect.value = currentLanguage;
  const langLabel = document.getElementById('editor-lang-label');
  const langConfig = LANGUAGE_CONFIG[currentLanguage] || LANGUAGE_CONFIG.python;
  if (langLabel) langLabel.textContent = langConfig.label;
  editor.setOption('mode', langConfig.mode);
  editor.setOption('indentUnit', langConfig.indentUnit);
  editor.setOption('tabSize', langConfig.tabSize);
  editor.setOption('indentWithTabs', langConfig.indentWithTabs);

  const container = document.getElementById('chat-messages');
  if (typeof resetHintLadder === 'function') {
    unlockedHintLevel = Math.min(3, Number(session.hints_used_count) || 0);
    updateHintLadderUI();
  }
  activeScorecard = session.scorecard || null;
  currentInterviewProblemId = session.problem_id != null ? String(session.problem_id) : null;
  if (session.problem_id != null) {
    const resumeProblem = allProblems.find(p => String(p.id) === String(session.problem_id));
    currentInterviewProblem = resumeProblem || null;
    container.innerHTML = resumeProblem ? renderInterviewProblemHeader(resumeProblem) : '';
  } else {
    currentInterviewProblem = null;
    container.innerHTML = '';
  }
  resetOutputPanel();
  editor.setValue(session.code || '# Write your solution here\n\n');

  for (const msg of session.messages) {
    if (msg.role === 'system') continue;
    appendMessage(msg.role === 'assistant' ? 'assistant' : 'user', msg.content);
  }

  showView('interview');
  setTimeout(() => editor.refresh(), 100);
  startTimer();
  scrollToBottom();
}

function exitInterview() {
  stopTimer();
  cleanupVoice();
  currentSessionId = null;
  currentInterviewProblem = null;
  currentInterviewProblemId = null;
  showView('landing');
  loadSessions();
}

function switchInterviewToStudy() {
  const problemId = currentInterviewProblemId;
  stopTimer();
  cleanupVoice();
  currentSessionId = null;
  loadSessions();
  if (problemId) showStudyView(problemId);
  else showView('landing');
}

function endCurrentInterview() {
  if (!currentSessionId) return;
  openScorecardModal(true);
}

let activeScorecard = null;

function closeScorecardModal() {
  const modal = document.getElementById('scorecard-modal');
  if (modal) modal.style.display = 'none';
}

function finishAndExitInterview() {
  if (currentSessionId) {
    fetch(`/api/sessions/${currentSessionId}/end`, { method: 'POST' });
  }
  closeScorecardModal();
  exitInterview();
}

function verdictClass(verdict) {
  const v = String(verdict || '').toLowerCase();
  if (v.includes('strong hire') || v === 'hire') return 'verdict-good';
  if (v.includes('lean hire') || v === 'mixed') return 'verdict-mid';
  return 'verdict-low';
}

function renderScorecard(sc) {
  const dimLabels = {
    communication: 'Communication',
    problem_solving: 'Problem Solving',
    code_quality: 'Code Quality',
    edge_cases: 'Edge Cases',
    complexity: 'Complexity',
  };
  const dimsHtml = Object.entries(dimLabels).map(([key, label]) => {
    const entry = (sc.dimensions && sc.dimensions[key]) || { score: 0, comment: '' };
    const score = Math.max(0, Math.min(5, Number(entry.score) || 0));
    const pct = (score / 5) * 100;
    const barCls = score >= 4 ? 'bar-good' : (score >= 3 ? 'bar-mid' : 'bar-low');
    return `
      <div class="scorecard-dim">
        <div class="scorecard-dim-row">
          <span class="scorecard-dim-label">${escapeHtml(label)}</span>
          <span class="scorecard-dim-score">${score}/5</span>
        </div>
        <div class="scorecard-bar-track"><div class="scorecard-bar-fill ${barCls}" style="width:${pct}%"></div></div>
        <div class="scorecard-dim-comment">${escapeHtml(entry.comment || '')}</div>
      </div>`;
  }).join('');

  const strengthsHtml = (sc.strengths || []).map(s => `<li>${escapeHtml(s)}</li>`).join('') || '<li>—</li>';
  const improveHtml = (sc.improvements || []).map(s => `<li>${escapeHtml(s)}</li>`).join('') || '<li>—</li>';

  return `
    <div class="scorecard-hero">
      <div class="scorecard-verdict-wrap">
        <span class="scorecard-verdict ${verdictClass(sc.verdict)}">${escapeHtml(sc.verdict)}</span>
        <span class="scorecard-overall">${Number(sc.overall_score || 0).toFixed(1)} <span>/ 5.0</span></span>
      </div>
      <div class="scorecard-pills">
        <span class="scorecard-pill">Time: ${escapeHtml(sc.time_complexity || 'N/A')}</span>
        <span class="scorecard-pill">Space: ${escapeHtml(sc.space_complexity || 'N/A')}</span>
        <span class="scorecard-pill">Hints: ${Number(sc.hints_used || 0)}/3</span>
      </div>
    </div>
    ${sc.summary ? `<p class="scorecard-summary">${escapeHtml(sc.summary)}</p>` : ''}
    <div class="scorecard-dims">${dimsHtml}</div>
    <div class="scorecard-lists">
      <div class="scorecard-list-card">
        <h4>Strengths</h4>
        <ul>${strengthsHtml}</ul>
      </div>
      <div class="scorecard-list-card">
        <h4>To Improve</h4>
        <ul>${improveHtml}</ul>
      </div>
    </div>`;
}

async function openScorecardModal(autoEnd = false) {
  if (!currentSessionId) return;
  const modal = document.getElementById('scorecard-modal');
  const body = document.getElementById('scorecard-modal-body');
  const exportBtn = document.getElementById('scorecard-export-btn');
  if (!modal || !body) return;

  modal.style.display = 'flex';
  if (exportBtn) exportBtn.style.display = 'none';
  body.innerHTML = '<div class="scorecard-loading">Evaluating your interview &amp; building scorecard...</div>';

  if (autoEnd) {
    stopTimer();
    cleanupVoice();
  }

  try {
    const res = await fetch(`/api/sessions/${currentSessionId}/evaluate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        code: typeof editor !== 'undefined' && editor ? editor.getValue() : '',
        language: currentLanguage,
        force_refresh: !autoEnd ? false : true,
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.scorecard) {
      body.innerHTML = `<div class="tests-error">${escapeHtml(data.error || `Could not evaluate session (HTTP ${res.status})`)}</div>`;
      return;
    }
    activeScorecard = data.scorecard;
    body.innerHTML = renderScorecard(data.scorecard);
    if (exportBtn) exportBtn.style.display = 'inline-flex';
    const pdfBtn = document.getElementById('scorecard-pdf-btn');
    if (pdfBtn) pdfBtn.style.display = 'inline-flex';
  } catch (e) {
    body.innerHTML = `<div class="tests-error">Connection error: ${escapeHtml(e.message)}</div>`;
  }
}

function exportScorecardMarkdown() {
  if (!activeScorecard) return;
  const sc = activeScorecard;
  const lines = [
    `# Interview Scorecard: ${sc.problem_title || 'Coding Interview'}`,
    '',
    `- **Verdict:** ${sc.verdict}`,
    `- **Overall Score:** ${Number(sc.overall_score || 0).toFixed(1)} / 5.0`,
    `- **Time Complexity:** ${sc.time_complexity || 'N/A'}`,
    `- **Space Complexity:** ${sc.space_complexity || 'N/A'}`,
    `- **Hints Used:** ${sc.hints_used || 0}/3`,
    '',
    '## Summary',
    sc.summary || '',
    '',
    '## Dimensions',
    ...Object.entries(sc.dimensions || {}).map(([k, v]) => `- **${k.replace('_', ' ')}:** ${v.score}/5 — ${v.comment}`),
    '',
    '## Strengths',
    ...(sc.strengths || []).map(s => `- ${s}`),
    '',
    '## Areas to Improve',
    ...(sc.improvements || []).map(s => `- ${s}`),
  ];
  const blob = new Blob([lines.join('\n')], { type: 'text/markdown;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `engiprep-scorecard-${currentSessionId || 'session'}.md`;
  a.click();
  URL.revokeObjectURL(a.href);
}

// ── TEXT CHAT ──

async function streamInterviewStart(sessionId) {
  isStreaming = true;
  setInputEnabled(false);
  const msgEl = appendStreamingMessage();

  try {
    const res = await fetch(`/api/sessions/${sessionId}/start`, { method: 'POST' });
    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      updateStreamingMessage(msgEl, `Error: ${errData.error || `Server error ${res.status}`}`);
    } else {
      let hadError = false;
      const fullContent = await readSSEStream(res, {
        onContent: (full) => {
          if (!hadError) updateStreamingMessage(msgEl, full);
        },
        onError: (err) => {
          hadError = true;
          updateStreamingMessage(msgEl, `Error: ${err}`);
        },
      });
      if (!hadError) {
        if (fullContent) {
          finalizeStreamingMessage(msgEl, fullContent);
        } else {
          updateStreamingMessage(msgEl, 'Error: AI provider returned an empty response. Check AI Provider Settings.');
        }
      }
    }
  } catch (e) {
    updateStreamingMessage(msgEl, `Connection error: ${e.message}`);
  }

  isStreaming = false;
  setInputEnabled(true);
  document.getElementById('chat-input').focus();
}

async function sendMessage() {
  if (isStreaming || !currentSessionId) return;

  const input = document.getElementById('chat-input');
  const text = input.value.trim();
  if (!text) return;

  input.value = '';
  input.style.height = 'auto';
  appendMessage('user', text);

  isStreaming = true;
  setInputEnabled(false);
  const msgEl = appendStreamingMessage();

  try {
    const res = await fetch(`/api/sessions/${currentSessionId}/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: text, language: currentLanguage }),
    });
    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      updateStreamingMessage(msgEl, `Error: ${errData.error || `Server error ${res.status}`}`);
    } else {
      let hadError = false;
      const fullContent = await readSSEStream(res, {
        onContent: (full) => {
          if (!hadError) updateStreamingMessage(msgEl, full);
        },
        onError: (err) => {
          hadError = true;
          updateStreamingMessage(msgEl, `Error: ${err}`);
        },
      });
      if (!hadError) {
        if (fullContent) {
          finalizeStreamingMessage(msgEl, fullContent);
        } else {
          updateStreamingMessage(msgEl, 'Error: AI provider returned an empty response. Check AI Provider Settings.');
        }
      }
    }
  } catch (e) {
    updateStreamingMessage(msgEl, `Connection error: ${e.message}`);
  }

  isStreaming = false;
  setInputEnabled(true);
  document.getElementById('chat-input').focus();
}

async function submitCode() {
  if (isStreaming || !currentSessionId) return;

  const code = editor.getValue().trim();
  if (!code || code === '# Write your solution here') {
    alert('Write some code in the editor first.');
    return;
  }

  const input = document.getElementById('chat-input');
  const text = input.value.trim() || "Here's my solution:";
  input.value = '';
  input.style.height = 'auto';

  const langConfig = LANGUAGE_CONFIG[currentLanguage] || LANGUAGE_CONFIG.python;
  const displayText = text + '\n\n```' + currentLanguage + '\n' + code + '\n```';
  appendMessage('user', displayText);

  isStreaming = true;
  setInputEnabled(false);
  const msgEl = appendStreamingMessage();

  try {
    const res = await fetch(`/api/sessions/${currentSessionId}/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: text, code: code, language: currentLanguage }),
    });
    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      updateStreamingMessage(msgEl, `Error: ${errData.error || `Server error ${res.status}`}`);
    } else {
      let hadError = false;
      const fullContent = await readSSEStream(res, {
        onContent: (full) => {
          if (!hadError) updateStreamingMessage(msgEl, full);
        },
        onTestResults: (results) => renderTestResults(results, msgEl),
        onError: (err) => {
          hadError = true;
          updateStreamingMessage(msgEl, `Error: ${err}`);
        },
      });
      if (!hadError) {
        if (fullContent) {
          finalizeStreamingMessage(msgEl, fullContent);
        } else {
          updateStreamingMessage(msgEl, 'Error: AI provider returned an empty response. Check AI Provider Settings.');
        }
        // Trigger live Time/Space complexity analyzer badge asynchronously
        analyzeSubmittedComplexity(currentSessionId, code, currentLanguage, msgEl);
      }
    }

    // Mark problem as attempted after successful submission
    if (currentInterviewProblemId) {
      if (!attemptedProblems[currentInterviewProblemId]) {
        attemptedProblems[currentInterviewProblemId] = { rating: null };
      }
      updateProgressChip();
      renderProblems();
    }
  } catch (e) {
    updateStreamingMessage(msgEl, `Connection error: ${e.message}`);
  }

  isStreaming = false;
  setInputEnabled(true);
  document.getElementById('chat-input').focus();
}

function renderTestResults(testData, beforeEl) {
  const container = document.getElementById('chat-messages');
  const div = document.createElement('div');
  div.className = 'message test-results';

  const built = buildTestResultsHtml(testData);
  if (built.errorHtml) {
    div.innerHTML = `
      <div class="message-label">Test Runner</div>
      <div class="test-results-panel">${built.errorHtml}</div>
    `;
  } else {
    div.innerHTML = `
      <div class="message-label">Test Runner</div>
      <div class="test-results-panel">
        ${built.summaryHtml}
        <div class="test-cases-list">${built.rowsHtml}</div>
      </div>
    `;
  }

  container.insertBefore(div, beforeEl);
  scrollToBottom();
}

// ── MESSAGE RENDERING ──

function appendMessage(role, content) {
  const container = document.getElementById('chat-messages');
  const div = document.createElement('div');
  div.className = `message ${role}`;

  const label = role === 'assistant' ? 'Interviewer' : 'You';
  const rendered = role === 'assistant' ? renderMarkdown(content) : renderUserMessage(content);

  div.innerHTML = `
    <div class="message-label">${label}</div>
    <div class="message-bubble">${rendered}</div>
  `;
  container.appendChild(div);
  scrollToBottom();
  return div;
}

function appendStreamingMessage() {
  const container = document.getElementById('chat-messages');
  const div = document.createElement('div');
  div.className = 'message assistant';
  div.innerHTML = `
    <div class="message-label">Interviewer</div>
    <div class="message-bubble">
      <div class="typing-indicator">
        <div class="typing-dot"></div>
        <div class="typing-dot"></div>
        <div class="typing-dot"></div>
      </div>
    </div>
  `;
  container.appendChild(div);
  scrollToBottom();
  return div;
}

function updateStreamingMessage(el, content) {
  const bubble = el.querySelector('.message-bubble');
  bubble.innerHTML = renderMarkdown(content);
  scrollToBottom();
}

function finalizeStreamingMessage(el, content) {
  if (content) {
    const bubble = el.querySelector('.message-bubble');
    bubble.innerHTML = renderMarkdown(content);
    scrollToBottom();
  }
}

function setInputEnabled(enabled) {
  document.getElementById('chat-input').disabled = !enabled;
  document.getElementById('send-btn').disabled = !enabled;
  document.getElementById('submit-code-btn').disabled = !enabled;
}

// ── REFERENCE PANEL ──

function toggleReferencePanel() {
  const panel = document.getElementById('ref-panel');
  const isVisible = panel.style.display !== 'none';
  panel.style.display = isVisible ? 'none' : '';
}

function buildReferenceContent(problem) {
  let html = '';

  if (problem.description) {
    html += `
      <div class="study-section">
        <div class="study-section-title">Problem</div>
        <div class="study-section-body">${renderMarkdown(problem.description)}</div>
      </div>
    `;
  }

  if (problem.constraints && problem.constraints.length) {
    const items = problem.constraints.map(c => `<li>${renderMarkdown(c)}</li>`).join('');
    html += `
      <div class="study-section">
        <div class="study-section-title">Constraints</div>
        <ul class="study-constraints">${items}</ul>
      </div>
    `;
  }

  if (problem.examples && problem.examples.length) {
    let exHtml = '';
    problem.examples.slice(0, 2).forEach((ex, i) => {
      exHtml += `
        <div class="study-example">
          <div class="study-example-label">Example ${i + 1}</div>
          <pre>${escapeHtml((ex.input || '').trim())}</pre>
          <div class="study-example-label">Output</div>
          <pre>${escapeHtml((ex.output || '').trim())}</pre>
        </div>
      `;
    });
    html += `
      <div class="study-section">
        <div class="study-section-title">Examples</div>
        ${exHtml}
      </div>
    `;
  }

  return html;
}

async function analyzeSubmittedComplexity(sessionId, code, language, beforeEl) {
  try {
    const res = await fetch(`/api/sessions/${sessionId}/analyze-complexity`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code, language }),
    });
    if (!res.ok) return;
    const data = await res.json().catch(() => ({}));
    if (!data.time && !data.space) return;
    const badge = document.createElement('div');
    badge.className = 'complexity-badge-row';
    badge.innerHTML = `
      <span class="complexity-pill">Time: ${escapeHtml(data.time || 'N/A')}</span>
      <span class="complexity-pill">Space: ${escapeHtml(data.space || 'N/A')}</span>
      ${data.bottleneck ? `<span class="complexity-note">${escapeHtml(data.bottleneck)}</span>` : ''}`;
    if (beforeEl && beforeEl.parentNode) {
      beforeEl.parentNode.insertBefore(badge, beforeEl.nextSibling);
      scrollToBottom();
    }
  } catch (e) {}
}

function exportScorecardPDF() {
  if (!activeScorecard) return;
  const bodyHtml = renderScorecard(activeScorecard);
  const win = window.open('', '_blank', 'width=820,height=900');
  if (!win) {
    alert('Allow popups to export PDF report.');
    return;
  }
  win.document.write(`<!DOCTYPE html><html><head><meta charset="utf-8"><title>EngiPrep Scorecard</title>
    <style>
      body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;padding:32px;color:#111;max-width:740px;margin:0 auto;}
      h1{font-size:20px;margin:0 0 16px;}
      .scorecard-hero{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;margin-bottom:16px;}
      .scorecard-verdict{padding:5px 12px;border-radius:999px;font-weight:700;font-size:13px;background:#eef2ff;color:#3730a3;}
      .verdict-good{background:#dcfce7;color:#166534;} .verdict-mid{background:#fef3c7;color:#92400e;} .verdict-low{background:#fee2e2;color:#991b1b;}
      .scorecard-overall{font-size:24px;font-weight:800;margin-left:10px;}
      .scorecard-pill{display:inline-block;padding:3px 8px;border:1px solid #ddd;border-radius:6px;font-size:11px;margin-right:6px;font-family:monospace;}
      .scorecard-dim{margin-bottom:10px;}
      .scorecard-dim-row{display:flex;justify-content:space-between;font-size:12px;font-weight:600;margin-bottom:3px;}
      .scorecard-bar-track{height:7px;background:#eee;border-radius:999px;overflow:hidden;}
      .scorecard-bar-fill{height:100%;} .bar-good{background:#16a34a;} .bar-mid{background:#d97706;} .bar-low{background:#dc2626;}
      .scorecard-dim-comment{font-size:11px;color:#555;margin-top:2px;}
      .scorecard-lists{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:16px;}
      .scorecard-list-card{border:1px solid #ddd;border-radius:8px;padding:12px;}
      .scorecard-list-card h4{margin:0 0 6px;font-size:12px;}
      ul{margin:0;padding-left:16px;font-size:12px;line-height:1.5;}
      @media print{body{padding:12px;}}
    </style></head><body>
    <h1>EngiPrep Interview Scorecard — ${escapeHtml(activeScorecard.problem_title || 'Coding Interview')}</h1>
    ${bodyHtml}
    <script>window.onload=function(){setTimeout(function(){window.print();},200);};</script>
    </body></html>`);
  win.document.close();
}

// ── TIMER ──

let countdownMode = false;
let warnedFiveMin = false;

function startTimer(countdownSeconds = 0) {
  stopTimer();
  countdownMode = countdownSeconds > 0;
  warnedFiveMin = false;
  timerSeconds = countdownMode ? countdownSeconds : 0;
  updateTimerDisplay();
  timerInterval = setInterval(() => {
    if (countdownMode) {
      timerSeconds = Math.max(0, timerSeconds - 1);
      updateTimerDisplay();
      if (timerSeconds === 300 && !warnedFiveMin) {
        warnedFiveMin = true;
        appendMessage('assistant', 'Heads up: 5 minutes remaining in this timed round. Start wrapping up edge cases and complexity.');
      }
      if (timerSeconds === 0) {
        stopTimer();
        appendMessage('assistant', "Time's up! Click **Scorecard** or **End Interview** to get your full debrief.");
      }
    } else {
      timerSeconds++;
      updateTimerDisplay();
    }
  }, 1000);
}

function stopTimer() {
  clearInterval(timerInterval);
  timerInterval = null;
}

function updateTimerDisplay() {
  const mins = Math.floor(timerSeconds / 60).toString().padStart(2, '0');
  const secs = (timerSeconds % 60).toString().padStart(2, '0');
  const el = document.getElementById('timer-display');
  if (!el) return;
  el.textContent = `${mins}:${secs}`;
  el.classList.toggle('timer-urgent', countdownMode && timerSeconds <= 300);
}
