from flask import Blueprint, jsonify, request

from services import ai

bp = Blueprint('settings', __name__)


@bp.route('/api/providers')
def list_providers():
    """Return the list of supported AI provider presets."""
    return jsonify(ai.PROVIDER_PRESETS)


@bp.route('/api/providers/models', methods=['POST'])
def list_models():
    """Fetch available models for the given provider Base URL (and optional API key)."""
    data = request.get_json(silent=True) or {}
    base_url = data.get('base_url')
    if base_url is None:
        base_url = request.headers.get('X-AI-Base-URL', '')
    api_key = data.get('api_key')
    if api_key is None:
        api_key = request.headers.get('X-AI-API-Key', '')

    try:
        result = ai.list_provider_models(base_url, api_key)
        return jsonify(result)
    except ValueError as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 400
    except Exception as exc:
        return jsonify({'ok': False, 'error': ai.format_provider_error(exc)}), 502


@bp.route('/api/providers/test', methods=['POST'])
def test_provider():
    """Test a provider's Base URL, API key, and model with a lightweight request."""
    data = request.get_json(silent=True) or {}
    base_url = data.get('base_url')
    if base_url is None:
        base_url = request.headers.get('X-AI-Base-URL', '')
    api_key = data.get('api_key')
    if api_key is None:
        api_key = request.headers.get('X-AI-API-Key', '')
    model = data.get('model')
    if model is None:
        model = request.headers.get('X-AI-Model', '')

    try:
        result = ai.test_provider_connection(base_url, api_key, model)
        return jsonify(result)
    except ValueError as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 400
    except Exception as exc:
        return jsonify({'ok': False, 'error': ai.format_provider_error(exc)}), 502