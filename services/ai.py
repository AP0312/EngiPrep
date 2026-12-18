import json
import os
import re
import time
from urllib.parse import urlparse

import requests as http_requests
from flask import request as flask_request
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    NotFoundError,
    OpenAI,
    PermissionDeniedError,
    RateLimitError,
)

import config

# Default client singleton (uses .env / config defaults).
_default_client = None
_client_cache = {}
_VALID_ROLES = {'system', 'user', 'assistant'}
_REQUEST_TIMEOUT_SECONDS = 60.0
_CLIENT_MAX_RETRIES = 1

# Provider presets for the frontend
PROVIDER_PRESETS = [
    {
        'id': 'pollinations',
        'name': 'Pollinations AI',
        'base_url': 'https://text.pollinations.ai/openai',
        'default_model': 'openai',
        'requires_key': False,
        'description': 'Pollinations AI — free, no API key needed. OpenAI-compatible.',
        'models': ['openai', 'openai-large', 'mistral', 'llama'],
    },
    {
        'id': 'openrouter',
        'name': 'OpenRouter',
        'base_url': 'https://openrouter.ai/api/v1',
        'default_model': 'anthropic/claude-sonnet-4-20250514',
        'requires_key': True,
        'description': 'Access 100+ models with one API key. Get a key at openrouter.ai',
        'models': [
            'anthropic/claude-opus-5-5',
            'anthropic/claude-sonnet-5-5',
            'anthropic/claude-sonnet-4-20250514',
            'openai/gpt-4o',
            'openai/gpt-4o-mini',
            'google/gemini-2.0-flash-001',
            'meta-llama/llama-3.1-70b-instruct',
            'mistralai/mistral-large-latest',
        ],
    },
    {
        'id': 'openai',
        'name': 'OpenAI',
        'base_url': 'https://api.openai.com/v1',
        'default_model': 'gpt-4o',
        'requires_key': True,
        'description': 'Official OpenAI API. Get a key at platform.openai.com',
        'models': ['gpt-4o', 'gpt-4o-mini', 'gpt-4-turbo', 'gpt-3.5-turbo'],
    },
    {
        'id': 'anthropic',
        'name': 'Anthropic (Claude)',
        'base_url': 'https://api.anthropic.com/v1/',
        'default_model': 'claude-sonnet-5-5',
        'requires_key': True,
        'description': 'Official Claude API via OpenAI-compatible endpoint. Get a key at console.anthropic.com',
        'models': [
            'claude-sonnet-5-5',
            'claude-opus-5-5',
            'claude-haiku-5-5',
            'claude-sonnet-4-6',
            'claude-opus-4-6',
            'claude-opus-4-5-20251101',
            'claude-haiku-4-5-20251001',
        ],
        'note': 'Uses Anthropic OpenAI-compatible API (/v1/). Parameters unsupported by a model (such as temperature on Opus 5.5) are automatically omitted.',
    },
    {
        'id': 'nvidia',
        'name': 'NVIDIA NIM',
        'base_url': 'https://integrate.api.nvidia.com/v1',
        'default_model': 'meta/llama-3.1-405b-instruct',
        'requires_key': True,
        'description': 'NVIDIA AI Foundation models. Get a key at build.nvidia.com',
        'models': [
            'meta/llama-3.1-405b-instruct',
            'meta/llama-3.1-70b-instruct',
            'mistralai/mistral-large-latest',
        ],
    },
    {
        'id': 'groq',
        'name': 'Groq',
        'base_url': 'https://api.groq.com/openai/v1',
        'default_model': 'llama-3.1-70b-versatile',
        'requires_key': True,
        'description': 'Ultra-fast inference. Get a key at console.groq.com',
        'models': ['llama-3.1-70b-versatile', 'llama-3.1-8b-instant', 'mixtral-8x7b-32768'],
    },
    {
        'id': 'together',
        'name': 'Together AI',
        'base_url': 'https://api.together.xyz/v1',
        'default_model': 'meta-llama/Meta-Llama-3.1-70B-Instruct-Turbo',
        'requires_key': True,
        'description': 'Open-source models at scale. Get a key at together.ai',
        'models': [
            'meta-llama/Meta-Llama-3.1-70B-Instruct-Turbo',
            'mistralai/Mixtral-8x7B-Instruct-v0.1',
        ],
    },
    {
        'id': 'custom',
        'name': 'Custom Provider',
        'base_url': '',
        'default_model': '',
        'requires_key': True,
        'description': 'Any OpenAI-compatible API endpoint (Ollama, LM Studio, vLLM, etc.)',
        'models': [],
    },
]


def normalize_base_url(base_url):
    """Strip whitespace and trailing slashes for consistent comparisons/caching."""
    return (base_url or '').strip().rstrip('/')


def validate_base_url(base_url):
    """Validate that base_url is an http(s) URL and return its normalized form."""
    cleaned = (base_url or '').strip()
    if not cleaned:
        raise ValueError('Base URL is required. Open AI Provider Settings to configure it.')
    parsed = urlparse(cleaned)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ValueError(
            f'Invalid Base URL "{cleaned}". Must start with http:// or https://.'
        )
    return cleaned


def is_keyless_base_url(base_url):
    """Return True for endpoints that do not require a real API key."""
    normalized = normalize_base_url(base_url).lower()
    if not normalized:
        return True
    if normalized == 'https://text.pollinations.ai/openai':
        return True
    parsed = urlparse(normalized)
    hostname = (parsed.hostname or '').lower()
    return hostname in ('localhost', '127.0.0.1', '0.0.0.0', '::1')


def _get_env_api_key():
    return (os.environ.get('OPENAI_API_KEY') or '').strip()


def has_configured_key(header_key='', header_base_url=''):
    """Return True if the active provider has a key or does not require one."""
    header_key = (header_key or '').strip()
    header_base_url = (header_base_url or '').strip()
    effective_base_url = header_base_url or config.OPENAI_BASE_URL

    if is_keyless_base_url(effective_base_url):
        return True
    if header_key:
        return True
    env_key = _get_env_api_key()
    if env_key and normalize_base_url(effective_base_url).lower() == normalize_base_url(config.OPENAI_BASE_URL).lower():
        return True
    return False


def _resolve_api_key(api_key, base_url):
    """Resolve the API key for base_url without sending dummy keys to paid APIs."""
    key = (api_key or '').strip()
    if key:
        return key

    env_key = _get_env_api_key()
    same_as_default = (
        normalize_base_url(base_url).lower()
        == normalize_base_url(config.OPENAI_BASE_URL).lower()
    )
    if env_key and same_as_default:
        return env_key

    if is_keyless_base_url(base_url):
        return 'pollinations'

    host = urlparse(base_url).netloc or base_url
    raise ValueError(
        f'API key is required for {host}. Open AI Provider Settings and enter your API key.'
    )


def _get_cached_client(api_key, base_url):
    """Return a cached OpenAI-compatible client for a provider configuration."""
    normalized_url = normalize_base_url(base_url)
    cache_key = (normalized_url, api_key)
    client = _client_cache.get(cache_key)
    if client is None:
        client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=_REQUEST_TIMEOUT_SECONDS,
            max_retries=_CLIENT_MAX_RETRIES,
        )
        _client_cache[cache_key] = client
    return client


def _get_default_client():
    """Return a cached default client using .env / config settings."""
    global _default_client
    base_url = validate_base_url(config.OPENAI_BASE_URL)
    api_key = _resolve_api_key(_get_env_api_key(), base_url)
    if _default_client is None:
        _default_client = _get_cached_client(api_key, base_url)
    return _default_client


def get_client(base_url=None, api_key=None):
    """Return an OpenAI-compatible client.

    Precedence:
      1. Explicit base_url/api_key arguments
      2. Incoming Flask request headers (X-AI-Base-URL, X-AI-API-Key)
      3. Server .env / config defaults
    """
    header_base_url = ''
    header_api_key = ''
    try:
        header_base_url = flask_request.headers.get('X-AI-Base-URL', '').strip()
        header_api_key = flask_request.headers.get('X-AI-API-Key', '').strip()
    except RuntimeError:
        pass

    effective_base_url = (base_url if base_url is not None else header_base_url).strip()
    effective_api_key = (api_key if api_key is not None else header_api_key).strip()

    if not effective_base_url and not effective_api_key:
        return _get_default_client()

    target_url = validate_base_url(effective_base_url or config.OPENAI_BASE_URL)
    target_key = _resolve_api_key(effective_api_key, target_url)
    return _get_cached_client(target_key, target_url)


def get_model(model=None):
    """Return the model name to use."""
    if model and str(model).strip():
        return str(model).strip()
    try:
        header_model = flask_request.headers.get('X-AI-Model', '').strip()
        if header_model:
            return header_model
    except RuntimeError:
        pass
    return config.CHAT_MODEL


def sanitize_messages(messages):
    """Normalize roles and drop empty non-system messages for strict providers."""
    cleaned = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get('role', 'user')).strip().lower()
        if role not in _VALID_ROLES:
            role = 'user'
        content = msg.get('content', '')
        content = '' if content is None else str(content)
        if role != 'system' and not content.strip():
            continue
        cleaned.append({'role': role, 'content': content})
    return cleaned


def build_context_window(messages, max_messages=None, max_chars=None):
    """Keep the system prompt plus the newest messages within a soft size budget."""
    messages = sanitize_messages(messages)
    if not messages:
        return []

    first = messages[0]
    has_system = first.get('role') == 'system'
    tail = messages[1:] if has_system else messages

    if not tail:
        return messages[:]

    kept = []
    total_chars = 0
    for message in reversed(tail):
        content = str(message.get('content', ''))
        next_count = len(kept) + 1
        next_chars = total_chars + len(content)
        if kept:
            if max_messages is not None and next_count > max_messages:
                break
            if max_chars is not None and next_chars > max_chars:
                break
        kept.append(message)
        total_chars = next_chars

    kept.reverse()
    return ([first] if has_system else []) + kept


def _is_temperature_error(exc):
    msg = str(exc).lower()
    return 'temperature' in msg and (
        'deprecated' in msg
        or 'unsupported' in msg
        or 'not supported' in msg
        or 'does not support' in msg
        or 'invalid' in msg
        or 'only the default' in msg
    )


def _is_max_tokens_error(exc):
    msg = str(exc).lower()
    return 'max_tokens' in msg and 'max_completion_tokens' in msg


def _is_response_format_error(exc):
    msg = str(exc).lower()
    return (
        'response_format' in msg
        or 'json_object' in msg
        or 'json_schema' in msg
        or 'structured output' in msg
    )


def _create_completion_compat(client, kwargs):
    """Call chat.completions.create with targeted fallbacks for provider quirks.

    Only retries on parameter-compatibility errors (temperature, max_tokens,
    response_format). Auth, rate-limit, model-not-found, and network errors
    are raised immediately.
    """
    current = dict(kwargs)
    for _ in range(3):
        try:
            return client.chat.completions.create(**current)
        except Exception as exc:
            if not isinstance(exc, (BadRequestError, APIStatusError)):
                raise
            status_code = getattr(exc, 'status_code', None)
            if status_code not in (400, 422):
                raise

            if 'temperature' in current and _is_temperature_error(exc):
                current.pop('temperature', None)
                continue
            if 'max_tokens' in current and _is_max_tokens_error(exc):
                current['max_completion_tokens'] = current.pop('max_tokens')
                continue
            if 'response_format' in current and _is_response_format_error(exc):
                current.pop('response_format', None)
                continue
            raise

    return client.chat.completions.create(**current)


def format_provider_error(exc):
    """Return a concise, actionable error message for AI provider failures."""
    if isinstance(exc, ValueError):
        return str(exc)
    if isinstance(exc, AuthenticationError):
        return f'Authentication failed (401): Check your API key in AI Provider Settings. ({exc})'
    if isinstance(exc, PermissionDeniedError):
        return f'Access denied (403): Your API key does not have permission for this model. ({exc})'
    if isinstance(exc, NotFoundError):
        return f'Endpoint or model not found (404): Check Base URL and Model name in AI Provider Settings. ({exc})'
    if isinstance(exc, RateLimitError):
        return f'Rate limit or quota exceeded (429): Please wait and retry or check provider billing. ({exc})'
    if isinstance(exc, APITimeoutError):
        return f'Request timed out after {int(_REQUEST_TIMEOUT_SECONDS)}s. Check your network or provider status.'
    if isinstance(exc, APIConnectionError):
        return f'Could not connect to AI provider. Check the Base URL and your network connection. ({exc})'
    return str(exc) or type(exc).__name__


def extract_json_object(raw_text):
    """Extract and parse a JSON object from model output, tolerating fences/noise."""
    text = (raw_text or '').strip().replace('\ufeff', '')
    if not text:
        raise ValueError('Model returned an empty response')

    candidates = [text]
    if text.startswith('```'):
        fenced = text.split('\n', 1)[1] if '\n' in text else text[3:]
        if fenced.endswith('```'):
            fenced = fenced[:-3]
        candidates.append(fenced.strip())

    start = text.find('{')
    end = text.rfind('}')
    if start != -1 and end != -1 and end > start:
        candidates.append(text[start:end + 1])

    decoder = json.JSONDecoder()
    last_error = None
    for candidate in candidates:
        cleaned = candidate.strip()
        for attempt in (cleaned, re.sub(r',(\s*[}\]])', r'\1', cleaned)):
            try:
                parsed = json.loads(attempt)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError as exc:
                last_error = exc
                try:
                    parsed, _ = decoder.raw_decode(attempt)
                    if isinstance(parsed, dict):
                        return parsed
                except json.JSONDecodeError:
                    continue

    raise ValueError(str(last_error) if last_error else 'Model did not return valid JSON')


def stream_chat(client, messages, temperature=None, max_tokens=None, model=None):
    """Yield text chunks from a streaming chat completion."""
    kwargs = {
        'model': get_model(model),
        'messages': sanitize_messages(messages),
        'stream': True,
        'temperature': temperature if temperature is not None else config.CHAT_TEMPERATURE,
        'max_tokens': max_tokens if max_tokens is not None else config.CHAT_MAX_TOKENS,
    }
    stream = _create_completion_compat(client, kwargs)

    for chunk in stream:
        if not getattr(chunk, 'choices', None):
            continue
        delta = chunk.choices[0].delta
        if delta and delta.content:
            yield delta.content


def sse_stream(client, messages, temperature=None, max_tokens=None, model=None):
    """Full SSE generator that yields data lines and a done sentinel."""
    try:
        full_text = ''
        for text in stream_chat(client, messages, temperature, max_tokens, model):
            full_text += text
            yield f"data: {json.dumps({'content': text})}\n\n"
        if not full_text.strip():
            yield f"data: {json.dumps({'error': 'AI provider returned an empty response. Please try again or check your model settings.'})}\n\n"
            return
        yield f"data: {json.dumps({'done': True})}\n\n"
    except Exception as e:
        yield f"data: {json.dumps({'error': format_provider_error(e)})}\n\n"


def create_chat_completion(
    client,
    messages,
    temperature=None,
    max_tokens=None,
    model=None,
    response_format=None,
):
    """Create a chat completion with targeted fallbacks for provider compatibility."""
    kwargs = {
        'model': get_model(model),
        'messages': sanitize_messages(messages),
        'temperature': temperature if temperature is not None else config.CHAT_TEMPERATURE,
        'max_tokens': max_tokens if max_tokens is not None else config.CHAT_MAX_TOKENS,
    }
    if response_format is not None:
        kwargs['response_format'] = response_format

    return _create_completion_compat(client, kwargs)


def test_provider_connection(base_url, api_key, model):
    """Send a tiny probe completion to verify provider credentials and model."""
    target_model = (model or '').strip()
    if not target_model:
        raise ValueError('Model name is required.')

    client = get_client(base_url=base_url, api_key=api_key)
    start = time.monotonic()
    response = create_chat_completion(
        client,
        messages=[{'role': 'user', 'content': 'Reply with exactly: OK'}],
        model=target_model,
        temperature=0,
        max_tokens=32,
    )
    latency_ms = int((time.monotonic() - start) * 1000)
    reply = ''
    if getattr(response, 'choices', None):
        message = response.choices[0].message
        reply = (getattr(message, 'content', None) or '').strip()
    return {
        'ok': True,
        'model': target_model,
        'reply': reply or '(empty)',
        'latency_ms': latency_ms,
    }


def _find_preset_by_base_url(base_url):
    normalized = normalize_base_url(base_url).lower()
    if not normalized:
        return None
    for preset in PROVIDER_PRESETS:
        if preset.get('base_url') and normalize_base_url(preset['base_url']).lower() == normalized:
            return preset
    return None


def _extract_model_ids(payload):
    items = []
    if isinstance(payload, dict):
        if isinstance(payload.get('data'), list):
            items = payload['data']
        elif isinstance(payload.get('models'), list):
            items = payload['models']
    elif isinstance(payload, list):
        items = payload

    seen = set()
    models = []
    for item in items:
        model_id = ''
        if isinstance(item, str):
            model_id = item.strip()
        elif isinstance(item, dict):
            model_id = str(item.get('id') or item.get('name') or '').strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        models.append(model_id)
    return models


def list_provider_models(base_url, api_key=''):
    """Discover available model IDs for an OpenAI-compatible provider base URL."""
    target_url = validate_base_url(base_url)
    normalized = normalize_base_url(target_url)
    preset = _find_preset_by_base_url(normalized)
    host = (urlparse(normalized).hostname or '').lower()
    key = (api_key or '').strip()

    if not key:
        env_key = _get_env_api_key()
        if env_key and normalized.lower() == normalize_base_url(config.OPENAI_BASE_URL).lower():
            key = env_key

    # If the provider requires a key and none was supplied, return preset defaults immediately
    if not key and not is_keyless_base_url(normalized):
        if preset and preset.get('models'):
            return {
                'ok': True,
                'models': list(preset['models']),
                'default_model': preset.get('default_model') or preset['models'][0],
                'source': 'preset',
                'message': f'Enter your API key to load live models from {host} (showing defaults).',
            }
        raise ValueError(
            f'Enter your API key for {host} to auto-load available models.'
        )

    models_url = f'{normalized}/models'
    headers = {'Accept': 'application/json'}
    if host == 'api.anthropic.com':
        headers['x-api-key'] = key
        headers['anthropic-version'] = '2023-06-01'
    elif key:
        headers['Authorization'] = f'Bearer {key}'

    try:
        resp = http_requests.get(models_url, headers=headers, timeout=15)
    except http_requests.RequestException as exc:
        if preset and preset.get('models'):
            return {
                'ok': True,
                'models': list(preset['models']),
                'default_model': preset.get('default_model') or preset['models'][0],
                'source': 'preset',
                'message': f'Could not reach {host}/models (showing defaults).',
            }
        raise ValueError(f'Could not reach {models_url}: {exc}')

    if resp.status_code == 200:
        try:
            payload = resp.json()
        except ValueError:
            payload = None
        models = _extract_model_ids(payload)
        if models:
            default_model = (
                preset.get('default_model')
                if preset and preset.get('default_model') in models
                else models[0]
            )
            return {
                'ok': True,
                'models': models,
                'default_model': default_model,
                'source': 'live',
                'message': f'{len(models)} model{"s" if len(models) != 1 else ""} loaded from {host}.',
            }

    if resp.status_code in (401, 403):
        raise ValueError(
            f'Authentication failed ({resp.status_code}) while fetching models from {host}. Check your API key.'
        )

    # Some OpenAI-compatible servers return 404/405 for /models; fall back to presets if known
    if preset and preset.get('models'):
        return {
            'ok': True,
            'models': list(preset['models']),
            'default_model': preset.get('default_model') or preset['models'][0],
            'source': 'preset',
            'message': f'Live model list unavailable (HTTP {resp.status_code}); showing default models.',
        }

    raise ValueError(
        f'Could not fetch models from {models_url} (HTTP {resp.status_code}). Enter the model name manually.'
    )


def generate_test_cases(client, messages, model=None):
    """Ask the model to produce structured test cases from the interview conversation."""
    system_content = (
        config.TEST_GEN_PROMPT
        + "\n\nIMPORTANT: You MUST respond with valid JSON only. "
        "No markdown, no code fences, no extra text."
    )

    try:
        conversation = [m for m in sanitize_messages(messages) if m['role'] != 'system']
        conversation.append({
            'role': 'user',
            'content': 'Generate the JSON test cases for the coding problem discussed above.',
        })
        response = create_chat_completion(
            client,
            messages=[
                {'role': 'system', 'content': system_content},
                *conversation,
            ],
            model=get_model(model),
            temperature=config.TEST_GEN_TEMPERATURE,
            max_tokens=config.TEST_GEN_MAX_TOKENS,
            response_format={'type': 'json_object'},
        )
        if not getattr(response, 'choices', None):
            return None, []
        raw = getattr(response.choices[0].message, 'content', None) or ''
        result = extract_json_object(raw)
        fn = result.get('function_name')
        cases = result.get('test_cases', [])
        if not fn or not isinstance(cases, list) or not cases:
            return None, []
        return fn, cases
    except Exception:
        return None, []
