const languageRuntimeMeta = new Map();
let activeTranslationRequestId = 0;
let activeErrorLineHandles = [];
let activeErrorTextMarks = [];
let activeDiagnostics = [];

const LANGUAGE_CONFIG = {
  python: {
    mode: 'python',
    label: 'Python',
    extension: '.py',
    placeholder: '# Write your solution here...\n\n',
    indentUnit: 4,
    tabSize: 4,
    indentWithTabs: false,
    extraKeys: { 'Tab': (cm) => cm.replaceSelection('    ', 'end') },
  },
  javascript: {
    mode: 'javascript',
    label: 'JavaScript',
    extension: '.js',
    placeholder: '// Write your solution here\n\n',
    indentUnit: 2,
    tabSize: 2,
    indentWithTabs: false,
    extraKeys: {},
  },
  java: {
    mode: 'text/x-java',
    label: 'Java',
    extension: '.java',
    placeholder: 'public class Solution {\n    public static void main(String[] args) {\n        // Write your solution here\n    }\n}\n',
    indentUnit: 4,
    tabSize: 4,
    indentWithTabs: false,
    extraKeys: {},
  },
  c: {
    mode: 'text/x-csrc',
    label: 'C',
    extension: '.c',
    placeholder: '#include <stdio.h>\n\nint main() {\n    // Write your solution here\n    return 0;\n}\n',
    indentUnit: 4,
    tabSize: 4,
    indentWithTabs: false,
    extraKeys: {},
  },
  cpp: {
    mode: 'text/x-c++src',
    label: 'C++',
    extension: '.cpp',
    placeholder: '#include <iostream>\nusing namespace std;\n\nint main() {\n    // Write your solution here\n    return 0;\n}\n',
    indentUnit: 4,
    tabSize: 4,
    indentWithTabs: false,
    extraKeys: {},
  },
  sql: {
    mode: 'text/x-sql',
    label: 'SQL',
    extension: '.sql',
    placeholder: '-- Write your SQL query here\nSELECT * FROM table_name;\n',
    indentUnit: 2,
    tabSize: 2,
    indentWithTabs: false,
    extraKeys: {},
  },
};

function getTranslationLoadingText(label) {
  return `// Translating to ${label}...`;
}

async function hydrateLanguageAvailability() {
  const langSelect = document.getElementById('lang-select');
  if (!langSelect) return;

  try {
    const res = await fetch('/api/languages');
    const languages = await res.json();
    const languageMap = new Map(languages.map(lang => [lang.id, lang]));
    languageRuntimeMeta.clear();
    languages.forEach(lang => languageRuntimeMeta.set(lang.id, lang));

    Array.from(langSelect.options).forEach(option => {
      const meta = languageMap.get(option.value);
      if (!meta) return;

      option.disabled = meta.available === false && !meta.supports_simulation;
      option.textContent = meta.available
        ? `${meta.label} · Local`
        : meta.supports_simulation
          ? `${meta.label} · AI Sim`
          : `${meta.label} · Install`;
      option.title = meta.status || '';
    });

    if (langSelect.options[langSelect.selectedIndex]?.disabled) {
      langSelect.value = 'python';
      currentLanguage = 'python';
    }
    updateRunButtonsForLanguage();
  } catch (e) { }
}

function updateRunButtonsForLanguage() {
  const runBtn = document.getElementById('run-btn');
  const runTestsBtn = document.getElementById('run-tests-btn');
  const meta = languageRuntimeMeta.get(currentLanguage);
  if (runBtn && meta) {
    runBtn.title = meta.status || '';
  }
  if (runTestsBtn) {
    const supportedTestLangs = new Set(['python', 'javascript', 'c', 'cpp', 'java']);
    const canRunTests = supportedTestLangs.has(currentLanguage);
    runTestsBtn.disabled = !canRunTests;
    runTestsBtn.title = canRunTests
      ? `Run automated interview tests (${LANGUAGE_CONFIG[currentLanguage]?.label || currentLanguage})`
      : 'Automated interview tests are not available for SQL (use Run instead)';
  }
}

function initEditor() {
  const langConfig = LANGUAGE_CONFIG[currentLanguage] || LANGUAGE_CONFIG.python;
  const runShortcut = {
    'Ctrl-Enter': () => runCode(),
    'Cmd-Enter': () => runCode(),
  };

  editor = CodeMirror.fromTextArea(document.getElementById('code-editor'), {
    mode: langConfig.mode,
    theme: 'default',
    lineNumbers: true,
    gutters: ['CodeMirror-linenumbers', 'cm-diag-gutter'],
    autoCloseBrackets: true,
    matchBrackets: true,
    indentUnit: langConfig.indentUnit,
    tabSize: langConfig.tabSize,
    indentWithTabs: langConfig.indentWithTabs,
    lineWrapping: true,
    placeholder: langConfig.placeholder,
    extraKeys: { ...runShortcut, ...(langConfig.extraKeys || {}) },
  });

  editor.on('change', () => {
    if (activeErrorLineHandles.length || activeErrorTextMarks.length) {
      clearEditorDiagnostics();
    }
    if (!currentSessionId) return;
    clearTimeout(codeSaveTimeout);
    codeSaveTimeout = setTimeout(() => {
      fetch(`/api/sessions/${currentSessionId}/code`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: editor.getValue(), language: currentLanguage }),
      });
    }, 2000);
  });

  // Initialize language selector
  const langSelect = document.getElementById('lang-select');
  if (langSelect) {
    langSelect.value = currentLanguage;
  }
  hydrateLanguageAvailability();
  updateRunButtonsForLanguage();
}

function clearEditorDiagnostics() {
  activeDiagnostics = [];
  if (!editor) return;
  activeErrorLineHandles.forEach(handle => {
    editor.removeLineClass(handle, 'background', 'cm-error-line');
    editor.removeLineClass(handle, 'background', 'cm-warning-line');
    editor.setGutterMarker(handle, 'cm-diag-gutter', null);
  });
  activeErrorLineHandles = [];
  activeErrorTextMarks.forEach(mark => {
    try { mark.clear(); } catch (e) {}
  });
  activeErrorTextMarks = [];
}

function makeDiagnosticGutterMarker(diag) {
  const marker = document.createElement('span');
  const isWarning = diag.severity === 'warning';
  marker.className = isWarning ? 'cm-diag-marker cm-diag-warning' : 'cm-diag-marker cm-diag-error';
  marker.textContent = isWarning ? '▲' : '●';
  const loc = diag.column ? `Line ${diag.line}, Col ${diag.column}` : `Line ${diag.line}`;
  marker.title = `${loc}: ${diag.message}`;
  marker.onclick = () => jumpToDiagnostic(diag.line, diag.column || 1);
  return marker;
}

function applyEditorDiagnostics(diagnostics) {
  clearEditorDiagnostics();
  if (!editor || !Array.isArray(diagnostics) || diagnostics.length === 0) return;

  activeDiagnostics = diagnostics;
  const lineCount = editor.lineCount();
  const severityByLine = new Map();

  for (const diag of diagnostics) {
    if (diag.severity === 'note') continue;
    const lineIdx = (diag.line || 1) - 1;
    if (lineIdx < 0 || lineIdx >= lineCount) continue;

    const existing = severityByLine.get(lineIdx);
    const shouldReplace = !existing || (existing.severity === 'warning' && diag.severity === 'error');
    if (shouldReplace) {
      severityByLine.set(lineIdx, diag);
    }

    // Add wavy underline on the exact offending column/range
    const lineText = editor.getLine(lineIdx) || '';
    if (diag.column && diag.column >= 1 && lineText.length > 0) {
      const startCh = Math.min(diag.column - 1, Math.max(lineText.length - 1, 0));
      let endCh = diag.end_column ? Math.min(diag.end_column - 1, lineText.length) : startCh;
      if (endCh <= startCh) {
        // Underline through end of current token (or at least 1 char)
        const rest = lineText.slice(startCh);
        const tokenMatch = rest.match(/^\S+/);
        endCh = tokenMatch ? startCh + tokenMatch[0].length : Math.min(startCh + 1, lineText.length);
      }
      const cls = diag.severity === 'warning' ? 'cm-warning-squiggle' : 'cm-error-squiggle';
      const mark = editor.markText(
        { line: lineIdx, ch: startCh },
        { line: lineIdx, ch: endCh },
        { className: cls, title: diag.message }
      );
      activeErrorTextMarks.push(mark);
    }
  }

  for (const [lineIdx, diag] of severityByLine.entries()) {
    const cls = diag.severity === 'warning' ? 'cm-warning-line' : 'cm-error-line';
    const handle = editor.addLineClass(lineIdx, 'background', cls);
    editor.setGutterMarker(lineIdx, 'cm-diag-gutter', makeDiagnosticGutterMarker(diag));
    activeErrorLineHandles.push(handle);
  }
}

function jumpToDiagnostic(line, column = 1) {
  if (!editor) return;
  const lineIdx = Math.max(0, Math.min((line || 1) - 1, editor.lineCount() - 1));
  const ch = Math.max(0, (column || 1) - 1);
  editor.focus();
  editor.setCursor({ line: lineIdx, ch });
  editor.scrollIntoView({ line: lineIdx, ch }, 120);
}

function formatRunStatusBadge(status, diagnostics, elapsedMs) {
  const errCount = (diagnostics || []).filter(d => d.severity === 'error').length;
  const warnCount = (diagnostics || []).filter(d => d.severity === 'warning').length;
  const metaParts = [];
  if (typeof elapsedMs === 'number') metaParts.push(`${elapsedMs}ms`);
  if (errCount > 0) metaParts.push(`${errCount} error${errCount !== 1 ? 's' : ''}`);
  if (warnCount > 0) metaParts.push(`${warnCount} warning${warnCount !== 1 ? 's' : ''}`);
  const meta = metaParts.length ? `<span class="output-status-meta">${escapeHtml(metaParts.join(' · '))}</span>` : '';

  const labels = {
    success: ['output-status-ok', warnCount > 0 ? 'Passed with warnings' : 'Success'],
    compilation_error: ['output-status-err', 'Compile / Syntax Error'],
    runtime_error: ['output-status-err', 'Runtime Error'],
    timeout: ['output-status-err', 'Time Limit Exceeded'],
    unsupported_language: ['output-status-err', 'Unsupported Language'],
  };
  const [cls, text] = labels[status] || ['output-status-err', status || 'Error'];
  return `<div class="output-status-bar ${cls}"><span class="output-status-label">${escapeHtml(text)}</span>${meta}</div>`;
}

function buildDiagnosticsHtml(diagnostics) {
  if (!Array.isArray(diagnostics) || diagnostics.length === 0) return '';
  return `<div class="diagnostics-list">${diagnostics.map(d => {
    const sev = d.severity === 'warning' ? 'warning' : (d.severity === 'note' ? 'note' : 'error');
    const loc = d.column ? `Line ${d.line}, Col ${d.column}` : `Line ${d.line}`;
    const snippetHtml = d.source_line
      ? `<div class="diag-snippet"><span class="diag-snippet-line">${escapeHtml(d.source_line)}</span>${d.pointer ? `\n<span class="diag-snippet-pointer">${escapeHtml(d.pointer)}</span>` : ''}</div>`
      : '';
    return `
      <div class="diag-item diag-${sev}" onclick="jumpToDiagnostic(${Number(d.line) || 1}, ${Number(d.column) || 1})" title="Click to jump to line ${Number(d.line) || 1}">
        <div class="diag-header">
          <span class="diag-badge diag-badge-${sev}">${sev.toUpperCase()}</span>
          <span class="diag-location">${escapeHtml(loc)}</span>
          <span class="diag-message">${escapeHtml(d.message)}</span>
        </div>
        ${snippetHtml}
      </div>`;
  }).join('')}</div>`;
}

function switchLanguage(lang) {
  if (!LANGUAGE_CONFIG[lang]) return;
  clearEditorDiagnostics();
  activeTranslationRequestId += 1;
  const oldCode = editor ? editor.getValue() : '';
  const oldLang = currentLanguage;
  currentLanguage = lang;
  const langConfig = LANGUAGE_CONFIG[lang];

  // Update CodeMirror mode and settings
  editor.setOption('mode', langConfig.mode);
  editor.setOption('indentUnit', langConfig.indentUnit);
  editor.setOption('tabSize', langConfig.tabSize);
  editor.setOption('indentWithTabs', langConfig.indentWithTabs);

  // Update the language label display
  const langLabel = document.getElementById('editor-lang-label');
  if (langLabel) langLabel.textContent = langConfig.label;

  // Check if the editor has starter code or is empty/placeholder
  const oldPlaceholder = LANGUAGE_CONFIG[oldLang]?.placeholder || '';
  const isStarterOrEmpty = !oldCode.trim()
    || oldCode.trim() === oldPlaceholder.trim()
    || oldCode.trim() === '# Write your solution here'
    || oldCode.trim() === originalStarterCode.trim()
    || (translatedCodeCache[oldLang] && oldCode.trim() === translatedCodeCache[oldLang].trim());

  if (isStarterOrEmpty && originalStarterCode && originalStarterCode.trim()) {
    // Try to translate the starter code to the new language
    if (translatedCodeCache[lang]) {
      // Use cached translation
      editor.setValue(translatedCodeCache[lang]);
      editor.refresh();
    } else {
      // Show loading indicator and call translate API
      const loadingText = getTranslationLoadingText(langConfig.label);
      editor.setValue(loadingText);
      editor.refresh();

      const problemTitle = document.getElementById('top-bar-title')?.textContent || '';
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(), 15000);
      const translationRequestId = activeTranslationRequestId;

      fetch('/api/translate-code', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: controller.signal,
        body: JSON.stringify({
          code: originalStarterCode,
          from_language: 'python',
          to_language: lang,
          problem_title: problemTitle,
        }),
      })
        .then(r => r.json())
        .then(data => {
          if (translationRequestId !== activeTranslationRequestId || currentLanguage !== lang) {
            return;
          }
          if (data.translated_code) {
            translatedCodeCache[lang] = data.translated_code;
            // Only update if user hasn't typed something else
            const current = editor.getValue();
            if (current === loadingText) {
              editor.setValue(data.translated_code);
            }
          } else {
            editor.setValue(langConfig.placeholder);
          }
          editor.refresh();
        })
        .catch(() => {
          if (translationRequestId !== activeTranslationRequestId || currentLanguage !== lang) {
            return;
          }
          if (editor.getValue() === loadingText) {
            editor.setValue(langConfig.placeholder);
          }
          editor.refresh();
        })
        .finally(() => {
          clearTimeout(timeoutId);
        });
    }
  } else if (!oldCode.trim() || oldCode.trim() === oldPlaceholder.trim()) {
    editor.setValue(langConfig.placeholder);
    editor.refresh();
  } else {
    editor.refresh();
  }

  updateRunButtonsForLanguage();
}

function clearEditor() {
  const langConfig = LANGUAGE_CONFIG[currentLanguage] || LANGUAGE_CONFIG.python;
  if (confirm('Clear the editor?')) {
    clearEditorDiagnostics();
    editor.setValue(langConfig.placeholder);
  }
}

function switchOutputTab(el) {
  document.querySelectorAll('.output-tab').forEach(t => t.classList.remove('selected'));
  el.classList.add('selected');
  const tab = el.dataset.tab;
  document.querySelectorAll('.output-content').forEach(c => c.classList.remove('active'));
  document.getElementById(`${tab}-content`).classList.add('active');
}

function toggleOutputPanel() {
  const body = document.getElementById('output-body');
  const panel = document.getElementById('output-panel');
  outputPanelCollapsed = !outputPanelCollapsed;
  if (outputPanelCollapsed) {
    panel.style.height = '';
    body.style.display = 'none';
  } else {
    panel.style.height = outputPanelHeight + 'px';
    body.style.display = '';
  }
  setTimeout(() => editor.refresh(), 50);
}

function resetOutputPanel() {
  clearEditorDiagnostics();
  document.getElementById('output-pre').innerHTML = '<span class="output-placeholder">Run your code to see output here.</span>';
  document.getElementById('tests-placeholder').style.display = '';
  document.getElementById('tests-results-container').innerHTML = '';
  document.querySelectorAll('.output-tab').forEach(t => t.classList.remove('selected'));
  document.querySelector('.output-tab[data-tab="output"]').classList.add('selected');
  document.querySelectorAll('.output-content').forEach(c => c.classList.remove('active'));
  document.getElementById('output-content').classList.add('active');
  outputPanelCollapsed = true;
  document.getElementById('output-body').style.display = 'none';
  document.getElementById('output-panel').style.height = '';
}

function clearOutput() {
  const activeTab = document.querySelector('.output-tab.selected')?.dataset.tab;
  if (activeTab === 'output') {
    document.getElementById('output-pre').innerHTML = '<span class="output-placeholder">Run your code to see output here.</span>';
  } else if (activeTab === 'input') {
    const stdinEl = document.getElementById('custom-stdin');
    if (stdinEl) stdinEl.value = '';
  } else {
    document.getElementById('tests-placeholder').style.display = '';
    document.getElementById('tests-results-container').innerHTML = '';
  }
}

function showOutputPanel() {
  if (outputPanelCollapsed) {
    outputPanelCollapsed = false;
    document.getElementById('output-body').style.display = '';
    document.getElementById('output-panel').style.height = outputPanelHeight + 'px';
    setTimeout(() => editor.refresh(), 50);
  }
}

function selectOutputTab(tab) {
  document.querySelectorAll('.output-tab').forEach(t => {
    t.classList.toggle('selected', t.dataset.tab === tab);
  });
  document.querySelectorAll('.output-content').forEach(c => c.classList.remove('active'));
  document.getElementById(`${tab}-content`).classList.add('active');
}

async function runCode() {
  const code = editor.getValue().trim();
  const langConfig = LANGUAGE_CONFIG[currentLanguage] || LANGUAGE_CONFIG.python;
  if (!code || code === langConfig.placeholder.trim()) {
    alert('Write some code first.');
    return;
  }

  showOutputPanel();
  selectOutputTab('output');

  const pre = document.getElementById('output-pre');
  clearEditorDiagnostics();
  pre.innerHTML = '<span class="output-running">Compiling &amp; running...</span>';
  document.getElementById('run-btn').disabled = true;

  try {
    const stdin = document.getElementById('custom-stdin')?.value || '';
    const res = await fetch('/api/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code, language: currentLanguage, stdin }),
    });
    const data = await res.json();

    if (!res.ok && data.error) {
      pre.innerHTML = `<span class="output-stderr">${escapeHtml(data.error)}</span>`;
      return;
    }

    const diags = Array.isArray(data.diagnostics) ? data.diagnostics : [];
    applyEditorDiagnostics(diags);

    let html = formatRunStatusBadge(data.status, diags, data.execution_time_ms);
    if (diags.length > 0) {
      html += buildDiagnosticsHtml(diags);
    }
    if (data.warning) {
      html += `<div class="output-stderr">${escapeHtml(data.warning)}</div>`;
    }
    if (data.stdout) {
      html += `<div class="output-section-label">Output</div><div class="output-stdout">${escapeHtml(data.stdout)}</div>`;
    }
    if (data.stderr) {
      html += `<div class="output-section-label">${data.status === 'success' ? 'Compiler Warnings' : 'Details'}</div><span class="output-stderr">${escapeHtml(data.stderr)}</span>`;
    }
    if (!data.stdout && !data.stderr && diags.length === 0) {
      html += '<span class="output-placeholder">(no output)</span>';
    }
    if (data.exit_code === 0) {
      html += '\n<span class="output-exit-ok">Process exited with code 0</span>';
    } else {
      html += `\n<span class="output-exit-err">Process exited with code ${data.exit_code}</span>`;
    }
    pre.innerHTML = html;

    // Auto-scroll editor to the first error line if compilation/runtime failed
    const firstErr = diags.find(d => d.severity === 'error');
    if (firstErr) {
      const lineIdx = Math.max(0, Math.min((firstErr.line || 1) - 1, editor.lineCount() - 1));
      editor.scrollIntoView({ line: lineIdx, ch: Math.max(0, (firstErr.column || 1) - 1) }, 80);
    }
  } catch (e) {
    pre.innerHTML = `<span class="output-stderr">Connection error: ${escapeHtml(e.message)}</span>`;
  } finally {
    document.getElementById('run-btn').disabled = false;
  }
}

async function runTests() {
  if (!currentSessionId) {
    alert('Start an interview first so tests can be generated from the problem.');
    return;
  }

  const code = editor.getValue().trim();
  const langConfig = LANGUAGE_CONFIG[currentLanguage] || LANGUAGE_CONFIG.python;
  if (!code || code === langConfig.placeholder.trim()) {
    alert('Write some code first.');
    return;
  }

  showOutputPanel();
  selectOutputTab('tests');

  const container = document.getElementById('tests-results-container');
  const placeholder = document.getElementById('tests-placeholder');
  placeholder.style.display = 'none';
  container.innerHTML = '<div class="tests-running">Running tests...</div>';
  document.getElementById('run-tests-btn').disabled = true;

  try {
    const res = await fetch(`/api/sessions/${currentSessionId}/run-tests`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code, language: currentLanguage }),
    });
    const data = await res.json();

    if (data.error && (!data.results || data.results.length === 0)) {
      if (Array.isArray(data.diagnostics) && data.diagnostics.length > 0) {
        applyEditorDiagnostics(data.diagnostics);
      }
      container.innerHTML = `<div class="tests-error">${escapeHtml(data.error)}</div>`;
      return;
    }

    if (Array.isArray(data.diagnostics)) {
      applyEditorDiagnostics(data.diagnostics);
    }
    container.innerHTML = renderEditorTestResults(data);
  } catch (e) {
    container.innerHTML = `<div class="tests-error">Connection error: ${escapeHtml(e.message)}</div>`;
  } finally {
    document.getElementById('run-tests-btn').disabled = false;
  }
}

function renderEditorTestResults(testData) {
  const built = buildTestResultsHtml(testData);
  if (built.errorHtml) {
    return `<div class="editor-test-panel">${built.errorHtml}</div>`;
  }
  return `
    <div class="editor-test-panel">
      ${built.summaryHtml}
      <div class="test-cases-list">${built.rowsHtml}</div>
    </div>`;
}
