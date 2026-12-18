// ── AI PROVIDER SETTINGS ──

const DEFAULT_PROVIDER = {
    id: 'pollinations',
    name: 'Pollinations AI',
    base_url: 'https://text.pollinations.ai/openai',
    model: 'openai',
    api_key: '',
    requires_key: false,
};

let providerPresets = [];
let draftApiKeys = {};
let modelFetchTimer = null;
let activeModelFetchId = 0;

function sanitizeHeaderValue(value) {
    // HTTP header values must contain only ISO-8859-1 printable chars (avoid fetch TypeError)
    return String(value ?? '')
        .trim()
        .replace(/[^\x20-\x7E]/g, '');
}

function isLocalBaseUrl(baseUrl) {
    try {
        const parsed = new URL(baseUrl);
        return ['localhost', '127.0.0.1', '0.0.0.0', '::1'].includes(parsed.hostname.toLowerCase());
    } catch {
        return false;
    }
}

function isValidHttpUrl(baseUrl) {
    try {
        const parsed = new URL(baseUrl);
        return (parsed.protocol === 'http:' || parsed.protocol === 'https:') && Boolean(parsed.host);
    } catch {
        return false;
    }
}

function loadProviderSettings() {
    try {
        const saved = localStorage.getItem('ai_provider');
        if (saved) {
            const parsed = JSON.parse(saved);
            if (!parsed || typeof parsed !== 'object') {
                return { ...DEFAULT_PROVIDER };
            }
            // Migrate from old broken Pollinations URL
            if (parsed.base_url === 'https://gen.pollinations.ai/v1') {
                parsed.base_url = 'https://text.pollinations.ai/openai';
                if (parsed.model === 'claude-large') parsed.model = 'openai';
                localStorage.setItem('ai_provider', JSON.stringify(parsed));
            }
            const merged = { ...DEFAULT_PROVIDER, ...parsed };
            merged.base_url = sanitizeHeaderValue(merged.base_url);
            merged.api_key = sanitizeHeaderValue(merged.api_key);
            merged.model = sanitizeHeaderValue(merged.model);
            if (!merged.base_url) merged.base_url = DEFAULT_PROVIDER.base_url;
            if (!merged.model) merged.model = DEFAULT_PROVIDER.model;
            return merged;
        }
    } catch (e) { }
    return { ...DEFAULT_PROVIDER };
}

function saveProviderSettings(settings) {
    localStorage.setItem('ai_provider', JSON.stringify(settings));
    if (settings.id) {
        draftApiKeys[settings.id] = settings.api_key || '';
    }
    updateProviderBadge();
}

function getProviderHeaders() {
    const s = loadProviderSettings();
    const headers = {};
    if (s.base_url) headers['X-AI-Base-URL'] = s.base_url;
    if (s.api_key) headers['X-AI-API-Key'] = s.api_key;
    if (s.model) headers['X-AI-Model'] = s.model;
    return headers;
}

function updateProviderBadge() {
    const s = loadProviderSettings();
    const badge = document.getElementById('provider-badge');
    if (badge) {
        badge.textContent = s.name || s.id || 'Pollinations AI';
        badge.title = `${s.base_url} — ${s.model}`;
    }
}

function showSettingsModalStatus(message, type = 'info') {
    const el = document.getElementById('settings-modal-status');
    if (!el) return;
    const palette = {
        info: { color: 'var(--text-muted)', bg: 'rgba(148, 163, 184, 0.12)' },
        success: { color: '#22c55e', bg: 'rgba(34, 197, 94, 0.12)' },
        error: { color: '#ef4444', bg: 'rgba(239, 68, 68, 0.12)' },
    }[type] || { color: 'var(--text-muted)', bg: 'rgba(148, 163, 184, 0.12)' };

    el.textContent = message;
    el.style.color = palette.color;
    el.style.background = palette.bg;
    el.style.display = 'block';
}

function clearSettingsModalStatus() {
    const el = document.getElementById('settings-modal-status');
    if (el) {
        el.textContent = '';
        el.style.display = 'none';
    }
}

function updateProviderNoteAndKeyLabel(preset, baseUrl) {
    const noteEl = document.getElementById('settings-provider-note');
    if (noteEl) {
        if (preset && preset.note) {
            noteEl.textContent = preset.note;
            noteEl.style.display = 'block';
        } else {
            noteEl.textContent = '';
            noteEl.style.display = 'none';
        }
    }

    const keyLabel = document.getElementById('settings-key-label');
    const keyInput = document.getElementById('settings-api-key');
    const requiresKey = preset ? preset.requires_key : !isLocalBaseUrl(baseUrl || '');
    if (keyLabel) {
        keyLabel.textContent = requiresKey
            ? 'API Key (Required)'
            : 'API Key (Optional for free / local providers)';
    }
    if (keyInput) {
        keyInput.placeholder = requiresKey
            ? 'sk-... or your provider key'
            : 'Optional — leave blank if not needed';
    }
}

function setModelsStatus(message, type = 'info') {
    const el = document.getElementById('settings-models-status');
    if (!el) return;
    if (!message) {
        el.textContent = '';
        el.style.display = 'none';
        return;
    }
    el.textContent = message;
    el.style.color = type === 'error'
        ? '#ef4444'
        : type === 'success'
            ? '#22c55e'
            : 'var(--text-muted)';
    el.style.display = 'block';
}

function populateModelsList(models, selectedModel = '') {
    const modelsList = document.getElementById('models-list');
    if (modelsList) {
        modelsList.innerHTML = '';
        (models || []).forEach(m => {
            const opt = document.createElement('option');
            opt.value = m;
            modelsList.appendChild(opt);
        });
    }

    const select = document.getElementById('settings-model-select');
    if (select) {
        select.innerHTML = '';
        if (models && models.length > 0) {
            models.forEach(m => {
                const opt = document.createElement('option');
                opt.value = m;
                opt.textContent = m;
                select.appendChild(opt);
            });
            const customOpt = document.createElement('option');
            customOpt.value = '__custom__';
            customOpt.textContent = 'Custom model (type below)...';
            select.appendChild(customOpt);

            select.value = models.includes(selectedModel) ? selectedModel : models[0];
            select.style.display = 'block';
        } else {
            select.style.display = 'none';
        }
    }
}

function scheduleModelFetch(delay = 550) {
    clearTimeout(modelFetchTimer);
    modelFetchTimer = setTimeout(() => {
        fetchProviderModels(false);
    }, delay);
}

async function fetchProviderModels(manual = false) {
    const baseUrlInput = document.getElementById('settings-base-url');
    const apiKeyInput = document.getElementById('settings-api-key');
    const modelInput = document.getElementById('settings-model');
    const fetchBtn = document.getElementById('settings-fetch-models-btn');
    if (!baseUrlInput || !modelInput) return;

    const baseUrl = sanitizeHeaderValue(baseUrlInput.value);
    const apiKey = sanitizeHeaderValue(apiKeyInput ? apiKeyInput.value : '');

    if (!baseUrl || !isValidHttpUrl(baseUrl)) {
        if (manual) {
            setModelsStatus('Enter a valid Base URL (http:// or https://) first.', 'error');
        }
        return;
    }

    const fetchId = ++activeModelFetchId;
    if (fetchBtn) {
        fetchBtn.disabled = true;
        fetchBtn.textContent = 'Loading...';
    }
    setModelsStatus('Fetching models from provider...', 'info');

    try {
        const res = await fetch('/api/providers/models', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ base_url: baseUrl, api_key: apiKey }),
        });
        const data = await res.json().catch(() => ({}));
        if (fetchId !== activeModelFetchId) return;

        if (!res.ok || !data.ok) {
            setModelsStatus(data.error || `Could not load models (HTTP ${res.status}).`, 'error');
            return;
        }

        const models = Array.isArray(data.models) ? data.models : [];
        const currentModel = sanitizeHeaderValue(modelInput.value);
        const chosenModel = (currentModel && models.includes(currentModel))
            ? currentModel
            : (data.default_model || models[0] || '');

        populateModelsList(models, chosenModel);
        if (chosenModel && (!currentModel || !models.includes(currentModel))) {
            modelInput.value = chosenModel;
        }
        setModelsStatus(
            data.message || `${models.length} model(s) loaded.`,
            data.source === 'live' ? 'success' : 'info'
        );
    } catch (e) {
        if (fetchId !== activeModelFetchId) return;
        setModelsStatus(`Failed to load models: ${e.message}`, 'error');
    } finally {
        if (fetchId === activeModelFetchId && fetchBtn) {
            fetchBtn.disabled = false;
            fetchBtn.textContent = '↻ Fetch Models';
        }
    }
}

async function openSettingsModal() {
    const modal = document.getElementById('settings-modal');
    if (!modal) return;
    modal.style.display = 'flex';
    clearSettingsModalStatus();

    const content = modal.querySelector('.settings-modal-body');
    if (content) content.scrollTop = 0;

    // Seed draft key map with currently saved key
    const current = loadProviderSettings();
    if (current.id) {
        draftApiKeys[current.id] = current.api_key || '';
    }

    // Load presets if not cached
    if (providerPresets.length === 0) {
        try {
            const res = await fetch('/api/providers');
            if (res.ok) {
                providerPresets = await res.json();
            }
        } catch (e) {
            providerPresets = [];
        }
    }

    renderProviderCards();
    highlightActiveProvider();
    scheduleModelFetch(150);
}

function closeSettingsModal() {
    const modal = document.getElementById('settings-modal');
    if (modal) modal.style.display = 'none';
}

function renderProviderCards() {
    const container = document.getElementById('provider-cards');
    if (!container) return;

    container.innerHTML = providerPresets.map(p => `
    <div class="provider-card" data-provider-id="${escapeHtml(p.id)}" onclick="selectProvider('${escapeHtml(p.id)}')">
      <div class="provider-card-header">
        <span class="provider-card-name">${escapeHtml(p.name)}</span>
        ${!p.requires_key ? '<span class="provider-free-badge">FREE</span>' : ''}
      </div>
      <div class="provider-card-desc">${escapeHtml(p.description)}</div>
    </div>
  `).join('');
}

function highlightActiveProvider() {
    const current = loadProviderSettings();
    document.querySelectorAll('.provider-card').forEach(card => {
        card.classList.toggle('active', card.dataset.providerId === current.id);
    });

    // Fill form fields
    const preset = providerPresets.find(p => p.id === current.id);
    document.getElementById('settings-base-url').value = current.base_url || '';
    document.getElementById('settings-api-key').value = current.api_key || '';
    document.getElementById('settings-model').value = current.model || '';
    populateModelsList(preset ? preset.models : [], current.model || '');
    updateProviderNoteAndKeyLabel(preset, current.base_url);
}

function selectProvider(providerId) {
    const preset = providerPresets.find(p => p.id === providerId);
    if (!preset) return;

    // Remember whatever key the user had typed for the previously selected card
    const activeCard = document.querySelector('.provider-card.active');
    const prevId = activeCard ? activeCard.dataset.providerId : null;
    const keyInput = document.getElementById('settings-api-key');
    if (prevId && keyInput) {
        draftApiKeys[prevId] = keyInput.value;
    }

    const current = loadProviderSettings();
    const restoredKey = Object.prototype.hasOwnProperty.call(draftApiKeys, providerId)
        ? draftApiKeys[providerId]
        : (current.id === providerId ? (current.api_key || '') : '');

    document.getElementById('settings-base-url').value = preset.base_url || '';
    if (keyInput) keyInput.value = restoredKey;
    document.getElementById('settings-model').value = preset.default_model || '';
    populateModelsList(preset.models || [], preset.default_model || '');
    updateProviderNoteAndKeyLabel(preset, preset.base_url);
    clearSettingsModalStatus();
    setModelsStatus('');

    document.querySelectorAll('.provider-card').forEach(card => {
        card.classList.toggle('active', card.dataset.providerId === providerId);
    });

    if (preset.base_url) {
        scheduleModelFetch(100);
    }
}

function readSettingsForm() {
    const activeCard = document.querySelector('.provider-card.active');
    const current = loadProviderSettings();
    const providerId = activeCard ? activeCard.dataset.providerId : (current.id || 'custom');
    const preset = providerPresets.find(p => p.id === providerId);

    const baseUrl = sanitizeHeaderValue(document.getElementById('settings-base-url').value);
    const apiKey = sanitizeHeaderValue(document.getElementById('settings-api-key').value);
    const model = sanitizeHeaderValue(document.getElementById('settings-model').value);

    const requiresKey = preset
        ? preset.requires_key
        : !isLocalBaseUrl(baseUrl);

    return {
        providerId,
        preset,
        baseUrl,
        apiKey,
        model,
        requiresKey,
    };
}

function validateSettingsForm(form, { allowMissingKey = false } = {}) {
    if (!form.baseUrl) {
        return 'Please enter a Base URL.';
    }
    if (!isValidHttpUrl(form.baseUrl)) {
        return 'Base URL must start with http:// or https://.';
    }
    if (!form.model) {
        return 'Please select or enter a model name.';
    }
    if (!allowMissingKey && form.requiresKey && !isLocalBaseUrl(form.baseUrl) && !form.apiKey) {
        return `Please enter an API key for ${form.preset ? form.preset.name : 'this provider'}.`;
    }
    return null;
}

async function testProviderSettings() {
    const btn = document.getElementById('settings-test-btn');
    const form = readSettingsForm();
    const validationError = validateSettingsForm(form);
    if (validationError) {
        showSettingsModalStatus(`❌ ${validationError}`, 'error');
        return;
    }

    if (btn) {
        btn.disabled = true;
        btn.textContent = 'Testing...';
    }
    showSettingsModalStatus(`Testing ${form.model} at ${form.baseUrl}...`, 'info');

    try {
        const res = await fetch('/api/providers/test', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                base_url: form.baseUrl,
                api_key: form.apiKey,
                model: form.model,
            }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) {
            showSettingsModalStatus(`❌ ${data.error || `Connection failed (HTTP ${res.status})`}`, 'error');
            return;
        }
        showSettingsModalStatus(
            `✅ Connected to ${data.model} in ${data.latency_ms}ms (reply: "${data.reply}")`,
            'success'
        );
    } catch (e) {
        showSettingsModalStatus(`❌ Connection error: ${e.message}`, 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.textContent = 'Test Connection';
        }
    }
}

function saveSettings() {
    const form = readSettingsForm();
    const validationError = validateSettingsForm(form);
    if (validationError) {
        showSettingsModalStatus(`❌ ${validationError}`, 'error');
        return;
    }

    // Reflect sanitized values in inputs so user sees any stripped whitespace/chars
    document.getElementById('settings-base-url').value = form.baseUrl;
    document.getElementById('settings-api-key').value = form.apiKey;
    document.getElementById('settings-model').value = form.model;

    const settings = {
        id: form.providerId,
        name: form.preset ? form.preset.name : 'Custom Provider',
        base_url: form.baseUrl,
        api_key: form.apiKey,
        model: form.model,
        requires_key: form.requiresKey,
    };

    saveProviderSettings(settings);
    closeSettingsModal();

    // Show confirmation
    const status = document.getElementById('settings-status');
    if (status) {
        status.textContent = `✅ Saved! Using ${settings.name} with ${settings.model}`;
        status.style.display = 'block';
        setTimeout(() => { status.style.display = 'none'; }, 3000);
    }
}

// ── Global fetch interceptor: auto-inject provider headers on all same-origin /api/ calls ──
(function () {
    const originalFetch = window.fetch;

    function isSameOriginApiUrl(url) {
        try {
            const urlStr = typeof url === 'string'
                ? url
                : (url instanceof Request ? url.url : String(url));
            const parsed = new URL(urlStr, window.location.origin);
            return parsed.origin === window.location.origin && parsed.pathname.startsWith('/api/');
        } catch {
            return false;
        }
    }

    window.fetch = function (url, options) {
        options = options || {};
        if (isSameOriginApiUrl(url)) {
            const providerHeaders = getProviderHeaders();
            if (Object.keys(providerHeaders).length > 0) {
                if (options.headers instanceof Headers) {
                    for (const [k, v] of Object.entries(providerHeaders)) {
                        if (!options.headers.has(k)) options.headers.set(k, v);
                    }
                } else {
                    const existing = options.headers || {};
                    options.headers = { ...providerHeaders, ...existing };
                }
            }
        }
        return originalFetch.call(this, url, options);
    };
})();

// Initialize on load
document.addEventListener('DOMContentLoaded', () => {
    updateProviderBadge();
    const baseUrlInput = document.getElementById('settings-base-url');
    const apiKeyInput = document.getElementById('settings-api-key');
    const modelInput = document.getElementById('settings-model');
    const modelSelect = document.getElementById('settings-model-select');

    if (baseUrlInput) {
        baseUrlInput.addEventListener('input', () => {
            const activeCard = document.querySelector('.provider-card.active');
            const providerId = activeCard ? activeCard.dataset.providerId : null;
            const preset = providerPresets.find(p => p.id === providerId);
            if (!preset || preset.id === 'custom') {
                updateProviderNoteAndKeyLabel(null, baseUrlInput.value.trim());
            }
            scheduleModelFetch(600);
        });
        baseUrlInput.addEventListener('blur', () => {
            if (isValidHttpUrl(sanitizeHeaderValue(baseUrlInput.value))) {
                scheduleModelFetch(50);
            }
        });
    }

    if (apiKeyInput) {
        apiKeyInput.addEventListener('input', () => {
            const activeCard = document.querySelector('.provider-card.active');
            const providerId = activeCard ? activeCard.dataset.providerId : null;
            if (providerId) {
                draftApiKeys[providerId] = apiKeyInput.value;
            }
            if (baseUrlInput && isValidHttpUrl(sanitizeHeaderValue(baseUrlInput.value))) {
                scheduleModelFetch(700);
            }
        });
    }

    if (modelSelect && modelInput) {
        modelSelect.addEventListener('change', () => {
            if (modelSelect.value === '__custom__') {
                modelInput.focus();
                modelInput.select();
                return;
            }
            modelInput.value = modelSelect.value;
        });
        modelInput.addEventListener('input', () => {
            const val = modelInput.value.trim();
            const hasOption = Array.from(modelSelect.options).some(o => o.value === val);
            modelSelect.value = hasOption ? val : '__custom__';
        });
    }
});
