import json
import os
from datetime import datetime

from flask import Blueprint, request, jsonify, Response, stream_with_context

import config
from services import ai, problems, sessions, code_runner

bp = Blueprint('sessions', __name__)


@bp.route('/api/check-key')
def check_key():
    # Check if the active provider either needs no key or has one configured
    header_key = request.headers.get('X-AI-API-Key', '').strip()
    header_base_url = request.headers.get('X-AI-Base-URL', '').strip()
    has_key = ai.has_configured_key(header_key=header_key, header_base_url=header_base_url)
    return jsonify({'has_key': has_key})


@bp.route('/api/sessions', methods=['GET'])
def list_all():
    return jsonify(sessions.list_all())


@bp.route('/api/sessions', methods=['POST'])
def create():
    data = request.json or {}
    focus = data.get('focus', 'general')
    mode = data.get('mode', 'text')
    problem_id = data.get('problem_id')
    focus_instruction = config.FOCUS_PROMPTS.get(focus, config.FOCUS_PROMPTS['general'])

    problem_block = ""
    problem_title = None
    if problem_id:
        problem = problems.get_by_id(problem_id)
        if problem:
            problem_title = problem['title']
            problem_block = problems.build_problem_block(problem)
    else:
        problem_block = (
            f"\n\nProblem selection guidance: {focus_instruction}"
            f"\nGenerate a novel, original problem in this category. Do not reuse well-known interview questions."
        )

    base_prompt = config.VOICE_SYSTEM_PROMPT if mode == 'voice' else config.SYSTEM_PROMPT
    system_message = base_prompt + "\n\n" + config.SESSION_CONFIG + problem_block
    session = sessions.create(focus, mode, problem_id, problem_title, system_message)
    session['language'] = data.get('language', 'python')
    sessions.save(session)
    return jsonify({'id': session['id']})


@bp.route('/api/sessions/<session_id>')
def get(session_id):
    session = sessions.load(session_id)
    if not session:
        return jsonify({'error': 'Session not found'}), 404
    visible = [m for m in session['messages'] if m['role'] != 'system']
    return jsonify({
        'id': session['id'],
        'focus': session.get('focus', 'general'),
        'problem_id': session.get('problem_id'),
        'problem_title': session.get('problem_title'),
        'started_at': session['started_at'],
        'status': session.get('status', 'active'),
        'messages': visible,
        'rating': session.get('rating'),
        'code': session.get('code', ''),
        'language': session.get('language', 'python'),
    })


@bp.route('/api/sessions/<session_id>/chat', methods=['POST'])
def chat(session_id):
    try:
        client = ai.get_client()
        model = ai.get_model()
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400

    session = sessions.load(session_id)
    if not session:
        return jsonify({'error': 'Session not found'}), 404

    data = request.json or {}
    user_message = data.get('message', '')
    code = data.get('code', '')
    language = data.get('language', session.get('language', 'python'))
    session['language'] = language

    if code.strip():
        session['code'] = code

    content = user_message
    if code.strip():
        content += f"\n\n[CODE]\n```{language}\n{code}\n```"

    test_results_data = None

    if code.strip():
        test_results_data = _run_tests_for_session(
            session,
            code,
            client,
            language,
            allow_ai_generation=False,
        )
        if test_results_data:
            test_context = code_runner.format_results_for_context(
                {
                    'success': test_results_data['success'],
                    'results': test_results_data['results'],
                    'error': test_results_data['error'],
                },
                test_results_data['display_name'],
            )
            content += f"\n\n{test_context}"

    session['messages'].append({'role': 'user', 'content': content})
    sessions.save(session)

    def generate():
        try:
            if test_results_data is not None:
                yield f"data: {json.dumps({'test_results': test_results_data})}\n\n"

            full_response = ''
            context_messages = ai.build_context_window(
                session['messages'],
                max_messages=config.CHAT_HISTORY_MAX_MESSAGES,
                max_chars=config.CHAT_HISTORY_MAX_CHARS,
            )
            max_tokens = (
                config.VOICE_CHAT_MAX_TOKENS
                if session.get('mode') == 'voice'
                else config.CHAT_MAX_TOKENS
            )
            for text in ai.stream_chat(client, context_messages, max_tokens=max_tokens, model=model):
                full_response += text
                yield f"data: {json.dumps({'content': text})}\n\n"

            if not full_response.strip():
                yield f"data: {json.dumps({'error': 'AI provider returned an empty response. Please try again or check your model settings.'})}\n\n"
                return

            session['messages'].append({'role': 'assistant', 'content': full_response})

            lower = full_response.lower()
            if any(term in lower for term in ['interview outcome', 'strong hire', 'no hire', 'lean hire']):
                rating_checks = [
                    ('strong hire', 'Strong Hire'),
                    ('lean no hire', 'No Hire'),
                    ('no hire', 'No Hire'),
                    ('lean hire', 'Lean Hire'),
                    ('mixed', 'Mixed'),
                    ('hire', 'Hire'),
                ]
                for key, label in rating_checks:
                    if key in lower:
                        session['rating'] = label
                        break

            sessions.save(session)
            yield f"data: {json.dumps({'done': True})}\n\n"

        except Exception as e:
            yield f"data: {json.dumps({'error': ai.format_provider_error(e)})}\n\n"

    return Response(
        stream_with_context(generate()),
        mimetype='text/event-stream',
        headers=config.SSE_HEADERS,
    )


@bp.route('/api/sessions/<session_id>/start', methods=['POST'])
def start_interview(session_id):
    try:
        client = ai.get_client()
        model = ai.get_model()
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400

    session = sessions.load(session_id)
    if not session:
        return jsonify({'error': 'Session not found'}), 404

    intro = "Hi, I'm ready for the interview. Let's get started."
    session['messages'].append({'role': 'user', 'content': intro})

    def generate():
        try:
            full_response = ''
            context_messages = ai.build_context_window(
                session['messages'],
                max_messages=config.CHAT_HISTORY_MAX_MESSAGES,
                max_chars=config.CHAT_HISTORY_MAX_CHARS,
            )
            max_tokens = (
                config.VOICE_START_MAX_TOKENS
                if session.get('mode') == 'voice'
                else config.START_MAX_TOKENS
            )
            for text in ai.stream_chat(client, context_messages, max_tokens=max_tokens, model=model):
                full_response += text
                yield f"data: {json.dumps({'content': text})}\n\n"

            if not full_response.strip():
                yield f"data: {json.dumps({'error': 'AI provider returned an empty response. Please try again or check your model settings.'})}\n\n"
                return

            session['messages'].append({'role': 'assistant', 'content': full_response})
            sessions.save(session)
            yield f"data: {json.dumps({'done': True})}\n\n"

        except Exception as e:
            yield f"data: {json.dumps({'error': ai.format_provider_error(e)})}\n\n"

    return Response(
        stream_with_context(generate()),
        mimetype='text/event-stream',
        headers=config.SSE_HEADERS,
    )


@bp.route('/api/sessions/<session_id>/run-tests', methods=['POST'])
def run_tests(session_id):
    session = sessions.load(session_id)
    if not session:
        return jsonify({'error': 'Session not found'}), 404

    data = request.json or {}
    user_code = data.get('code', '')
    language = data.get('language', session.get('language', 'python'))
    if not user_code.strip():
        return jsonify({'error': 'No code provided'}), 400

    session['code'] = user_code
    session['language'] = language
    sessions.save(session)

    try:
        client = ai.get_client()
        model = ai.get_model()
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    test_results = _run_tests_for_session(
        session,
        user_code,
        client,
        language,
        allow_ai_generation=True,
        model=model,
    )
    if not test_results:
        return jsonify({'error': 'Could not auto-generate test cases. Make sure the interviewer has presented a problem first.'}), 400

    return jsonify(test_results)


@bp.route('/api/sessions/<session_id>/code', methods=['PUT'])
def save_code(session_id):
    session = sessions.load(session_id)
    if not session:
        return jsonify({'error': 'Session not found'}), 404
    data = request.json or {}
    session['code'] = data.get('code', '')
    if data.get('language'):
        session['language'] = data['language']
    sessions.save(session)
    return jsonify({'success': True})


@bp.route('/api/sessions/<session_id>/end', methods=['POST'])
def end_session(session_id):
    session = sessions.load(session_id)
    if not session:
        return jsonify({'error': 'Session not found'}), 404
    session['status'] = 'completed'
    session['ended_at'] = datetime.now().isoformat()
    sessions.save(session)
    return jsonify({'success': True})


@bp.route('/api/sessions/<session_id>', methods=['DELETE'])
def delete_session(session_id):
    sessions.delete(session_id)
    return jsonify({'success': True})


@bp.route('/api/sessions/<session_id>/transcript', methods=['POST'])
def save_transcript(session_id):
    session = sessions.load(session_id)
    if not session:
        return jsonify({'error': 'Session not found'}), 404

    data = request.json
    messages = data.get('messages', [])
    for msg in messages:
        session['messages'].append({
            'role': msg.get('role', 'user'),
            'content': msg.get('content', ''),
        })
    session['mode'] = 'voice'
    sessions.save(session)
    return jsonify({'success': True})


def _run_pre_canned_tests(user_code, problem):
    test_cases = problem.get('test_cases') or []
    if not test_cases:
        return None

    test_type = problem.get('test_type', 'function')
    if test_type == 'class':
        class_name = problem.get('class_name')
        if not class_name:
            return None
        run_result = code_runner.run_class(user_code, class_name, test_cases)
        return {
            'test_type': 'class',
            'display_name': class_name,
            'success': run_result['success'],
            'results': run_result['results'],
            'error': run_result['error'],
        }

    function_name = problem.get('function_name')
    if not function_name:
        return None

    run_result = code_runner.run(user_code, function_name, test_cases)
    return {
        'test_type': 'function',
        'display_name': function_name,
        'success': run_result['success'],
        'results': run_result['results'],
        'error': run_result['error'],
    }


def _get_cached_generated_tests(session):
    cached = session.get('generated_test_spec') or {}
    function_name = cached.get('function_name')
    test_cases = cached.get('test_cases')
    if not function_name or not isinstance(test_cases, list) or not test_cases:
        return None, []
    return function_name, test_cases


def _store_generated_tests(session, function_name, test_cases):
    session['generated_test_spec'] = {
        'function_name': function_name,
        'test_cases': test_cases,
        'generated_at': datetime.now().isoformat(),
    }
    sessions.save(session)


def _run_tests_for_session(session, user_code, client, language='python', allow_ai_generation=True, model=None):
    if language != 'python':
        return {
            'test_type': 'language-limited',
            'display_name': language,
            'success': False,
            'results': [],
            'error': (
                f'Automated interview test execution currently supports Python only. '
                f'Use Run for {language}, or switch back to Python for generated and pre-canned interview tests.'
            ),
        }

    problem = problems.get_by_id(session.get('problem_id'))
    if problem:
        pre_canned = _run_pre_canned_tests(user_code, problem)
        if pre_canned is not None:
            return pre_canned

    fn_name, test_cases = _get_cached_generated_tests(session)
    if fn_name and test_cases:
        run_result = code_runner.run(user_code, fn_name, test_cases)
        return {
            'test_type': 'function',
            'display_name': fn_name,
            'success': run_result['success'],
            'results': run_result['results'],
            'error': run_result['error'],
        }

    if not allow_ai_generation:
        return None

    context_messages = ai.build_context_window(
        session['messages'],
        max_messages=config.CHAT_HISTORY_MAX_MESSAGES,
        max_chars=config.CHAT_HISTORY_MAX_CHARS,
    )
    fn_name, test_cases = ai.generate_test_cases(client, context_messages, model=model)
    if not fn_name or not test_cases:
        return None

    _store_generated_tests(session, fn_name, test_cases)
    run_result = code_runner.run(user_code, fn_name, test_cases)
    return {
        'test_type': 'function',
        'display_name': fn_name,
        'success': run_result['success'],
        'results': run_result['results'],
        'error': run_result['error'],
    }
