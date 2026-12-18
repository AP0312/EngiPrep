from flask import Blueprint, request, jsonify, Response, stream_with_context

import config
from services import ai, problems

bp = Blueprint('research', __name__)


@bp.route('/api/research/chat', methods=['POST'])
def research_chat():
    try:
        client = ai.get_client()
        model = ai.get_model()
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400

    data = request.json or {}
    problem_id = data.get('problem_id')
    user_message = data.get('message', '')
    history = data.get('history', [])

    if not user_message.strip():
        return jsonify({'error': 'No message provided'}), 400

    problem_data = data.get('problem_data')
    
    problem = problems.get_by_id(problem_id) if problem_id else None
    
    # If problem is not in DB but we have data (ephemeral), use the data
    if not problem and problem_data:
        problem = problem_data

    problem_context = ""
    if problem:
        problem_context = problems.build_study_context(problem)

    system_message = config.TUTOR_SYSTEM_PROMPT + problem_context

    messages = [{'role': 'system', 'content': system_message}]
    for msg in history:
        if not isinstance(msg, dict):
            continue
        role = msg.get('role', 'user')
        if role not in ('user', 'assistant'):
            continue
        content = str(msg.get('content', '') or '')
        if not content.strip():
            continue
        messages.append({'role': role, 'content': content})
    messages.append({'role': 'user', 'content': user_message})
    messages = ai.build_context_window(
        messages,
        max_messages=config.RESEARCH_HISTORY_MAX_MESSAGES,
        max_chars=config.RESEARCH_HISTORY_MAX_CHARS,
    )

    def generate():
        yield from ai.sse_stream(
            client, messages,
            temperature=config.RESEARCH_TEMPERATURE,
            max_tokens=config.RESEARCH_MAX_TOKENS,
            model=model,
        )

    return Response(
        stream_with_context(generate()),
        mimetype='text/event-stream',
        headers=config.SSE_HEADERS,
    )
