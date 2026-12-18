import json
import os
from datetime import datetime

from flask import Blueprint, request, jsonify, Response, stream_with_context

import config
from services import ai, problems, sessions, code_runner, multilang_tester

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


_ROUND_MODE_PROMPTS = {
    'dsa': 'Round Type: Data Structures & Algorithms (DSA). Focus on algorithmic correctness, optimal time/space complexity, and edge cases.',
    'system_design': (
        'Round Type: System Design. Do NOT focus on tiny code syntax — instead guide a realistic architecture interview: '
        'functional & non-functional requirements, scale estimates, high-level architecture, data modeling, APIs, bottlenecks, '
        'caching/sharding, failure modes, and tradeoffs.'
    ),
    'lld': (
        'Round Type: Low-Level Design (LLD / Object-Oriented Design). Focus on clean class design, responsibilities, '
        'interfaces, extensibility, design patterns, SOLID principles, and core method signatures.'
    ),
    'behavioral': (
        'Round Type: Behavioral Interview (STAR). Ask one realistic behavioral engineering question at a time '
        '(conflict, ownership, ambiguity, failure, impact). Probe specifically for Situation, Task, Action, and measurable Result.'
    ),
}


@bp.route('/api/sessions', methods=['POST'])
def create():
    data = request.json or {}
    focus = data.get('focus', 'general')
    mode = data.get('mode', 'text')
    round_type = data.get('round_type', 'dsa')
    if round_type not in _ROUND_MODE_PROMPTS:
        round_type = 'dsa'
    timed_minutes = int(data.get('timed_minutes') or 0)
    voice_lang = data.get('voice_lang', 'en')
    if voice_lang not in ('en', 'hinglish', 'hi'):
        voice_lang = 'en'
    problem_id = data.get('problem_id')
    focus_instruction = config.FOCUS_PROMPTS.get(focus, config.FOCUS_PROMPTS['general'])

    problem_block = ""
    problem_title = None
    if problem_id and round_type in ('dsa', 'lld'):
        problem = problems.get_by_id(problem_id)
        if problem:
            problem_title = problem['title']
            problem_block = problems.build_problem_block(problem)
    elif round_type == 'dsa':
        problem_block = (
            f"\n\nProblem selection guidance: {focus_instruction}"
            f"\nGenerate a novel, original problem in this category. Do not reuse well-known interview questions."
        )
    else:
        problem_title = {
            'system_design': 'System Design Round',
            'lld': 'Low-Level Design Round',
            'behavioral': 'Behavioral (STAR) Round',
        }.get(round_type)

    round_instruction = "\n\n" + _ROUND_MODE_PROMPTS[round_type]
    if timed_minutes > 0:
        round_instruction += f"\nThis is a timed {timed_minutes}-minute pressure round — keep pacing crisp."

    voice_lang_note = ''
    if mode == 'voice' and voice_lang == 'hinglish':
        voice_lang_note = '\n\nLANGUAGE: Conduct the interview in natural Hinglish (mix of easy Hindi + English tech terms, written in Latin/Roman script so TTS reads clearly).'
    elif mode == 'voice' and voice_lang == 'hi':
        voice_lang_note = '\n\nLANGUAGE: Conduct the interview in natural, polite Hindi (keep technical terms in English where standard).'

    base_prompt = config.VOICE_SYSTEM_PROMPT if mode == 'voice' else config.SYSTEM_PROMPT
    system_message = base_prompt + round_instruction + voice_lang_note + "\n\n" + config.SESSION_CONFIG + problem_block
    session = sessions.create(focus, mode, problem_id, problem_title, system_message)
    session['language'] = data.get('language', 'python')
    session['round_type'] = round_type
    session['timed_minutes'] = timed_minutes
    session['voice_lang'] = voice_lang
    sessions.save(session)
    return jsonify({'id': session['id'], 'round_type': round_type, 'timed_minutes': timed_minutes, 'voice_lang': voice_lang})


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
        'hints_used_count': len(session.get('hints_used', {})) if isinstance(session.get('hints_used'), dict) else 0,
        'scorecard': session.get('scorecard'),
        'round_type': session.get('round_type', 'dsa'),
        'timed_minutes': session.get('timed_minutes', 0),
        'voice_lang': session.get('voice_lang', 'en'),
    })


def _apply_voice_lang_instruction(context_messages, session):
    if session.get('mode') != 'voice' or not context_messages:
        return context_messages
    vlang = session.get('voice_lang', 'en')
    instructions = {
        'hinglish': 'IMPORTANT: Reply in natural Hinglish (easy Hindi mixed with English tech terms, written in Roman/Latin script only, no markdown).',
        'hi': 'IMPORTANT: Reply in natural, polite Hindi (keep technical terms in English where standard, no markdown).',
        'en': 'IMPORTANT: Reply in natural spoken English (no markdown).',
    }
    note = instructions.get(vlang)
    if not note:
        return context_messages
    msgs = [dict(m) for m in context_messages]
    if msgs[0].get('role') == 'system':
        msgs[0]['content'] = msgs[0]['content'] + '\n\n' + note
    else:
        msgs.insert(0, {'role': 'system', 'content': note})
    return msgs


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
    if data.get('voice_lang') in ('en', 'hinglish', 'hi'):
        session['voice_lang'] = data['voice_lang']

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
            context_messages = _apply_voice_lang_instruction(context_messages, session)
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
            context_messages = _apply_voice_lang_instruction(context_messages, session)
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


_HINT_LEVEL_PROMPTS = {
    1: (
        'Give HINT LEVEL 1 (Gentle Nudge) only. '
        'In 2-3 concise sentences, point the candidate toward the right way to think about the problem '
        'or an overlooked edge case. Do NOT name the specific optimal data structure, algorithm, or write any code.'
    ),
    2: (
        'Give HINT LEVEL 2 (Pattern & Data Structure) only. '
        'In 3-4 concise sentences, name the key data structure or algorithmic pattern that fits well here '
        'and briefly explain why it improves complexity. Do NOT write code or give the full solution.'
    ),
    3: (
        'Give HINT LEVEL 3 (Step-by-Step Outline) only. '
        'Provide a concise 4-6 bullet pseudocode outline of the algorithm and main edge cases to handle. '
        'Do NOT provide complete copy-pasteable implementation code.'
    ),
}


@bp.route('/api/sessions/<session_id>/hint', methods=['POST'])
def get_hint(session_id):
    """Generate a progressive hint (level 1, 2, or 3) for the active interview session."""
    session = sessions.load(session_id)
    if not session:
        return jsonify({'error': 'Session not found'}), 404

    data = request.get_json(silent=True) or {}
    try:
        level = int(data.get('level', 1))
    except (TypeError, ValueError):
        return jsonify({'error': 'Hint level must be 1, 2, or 3'}), 400
    if level not in (1, 2, 3):
        return jsonify({'error': 'Hint level must be 1, 2, or 3'}), 400

    user_code = (data.get('code') or session.get('code') or '').strip()
    language = data.get('language') or session.get('language', 'python')

    try:
        client = ai.get_client()
        model = ai.get_model()
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400

    problem = problems.get_by_id(session.get('problem_id'))
    problem_context = problems.build_study_context(problem) if problem else ''

    # Include recent conversation context without mutating interview history
    convo_summary = []
    for msg in session.get('messages', [])[-8:]:
        if msg.get('role') in ('user', 'assistant') and str(msg.get('content', '')).strip():
            convo_summary.append(f"{msg['role'].upper()}: {str(msg['content'])[:600]}")

    user_prompt = _HINT_LEVEL_PROMPTS[level]
    if problem_context:
        user_prompt += f"\n\nProblem context:\n{problem_context}"
    if convo_summary:
        user_prompt += "\n\nRecent interview transcript:\n" + "\n".join(convo_summary)
    if user_code:
        user_prompt += f"\n\nCandidate's current {language} code:\n```{language}\n{user_code[:2000]}\n```"

    try:
        resp = ai.create_chat_completion(
            client,
            messages=[
                {'role': 'system', 'content': 'You are a calibrated coding interview coach providing progressive hints without spoiling the full solution.'},
                {'role': 'user', 'content': user_prompt},
            ],
            model=model,
            temperature=0.4,
            max_tokens=450,
        )
        hint_text = ''
        if getattr(resp, 'choices', None):
            hint_text = (getattr(resp.choices[0].message, 'content', None) or '').strip()
        if not hint_text:
            return jsonify({'error': 'AI provider returned an empty hint.'}), 502

        hints_used = session.get('hints_used', {})
        if not isinstance(hints_used, dict):
            hints_used = {}
        hints_used[str(level)] = hint_text
        session['hints_used'] = hints_used
        sessions.save(session)

        return jsonify({
            'level': level,
            'hint': hint_text,
            'hints_used_count': len(hints_used),
        })
    except Exception as exc:
        return jsonify({'error': ai.format_provider_error(exc)}), 502


_VALID_VERDICTS = ('Strong Hire', 'Hire', 'Lean Hire', 'Mixed', 'Lean No Hire', 'No Hire')


@bp.route('/api/sessions/<session_id>/evaluate', methods=['POST'])
def evaluate_session(session_id):
    """Generate a structured visual interview scorecard from the session transcript and code."""
    session = sessions.load(session_id)
    if not session:
        return jsonify({'error': 'Session not found'}), 404

    data = request.get_json(silent=True) or {}
    if isinstance(data.get('code'), str) and data['code'].strip():
        session['code'] = data['code']
    if data.get('language'):
        session['language'] = data['language']

    # Return cached scorecard unless force_refresh requested
    if session.get('scorecard') and not data.get('force_refresh'):
        return jsonify({'scorecard': session['scorecard'], 'cached': True})

    try:
        client = ai.get_client()
        model = ai.get_model()
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400

    visible_msgs = [m for m in session.get('messages', []) if m.get('role') in ('user', 'assistant')]
    hints_count = len(session.get('hints_used', {})) if isinstance(session.get('hints_used'), dict) else 0
    if not visible_msgs and not (session.get('code') or '').strip():
        return jsonify({'error': 'Not enough interview activity to generate a scorecard yet.'}), 400

    transcript = '\n'.join(
        f"{m['role'].upper()}: {str(m.get('content', ''))[:1000]}"
        for m in visible_msgs[-20:]
    )
    code_block = (session.get('code') or '').strip()
    language = session.get('language', 'python')
    problem_title = session.get('problem_title') or 'Coding Interview'

    prompt = (
        f'Evaluate this mock coding interview for "{problem_title}". '
        f'Hints used: {hints_count}/3.\n\n'
        'Return ONLY a valid JSON object matching this exact schema:\n'
        '{\n'
        '  "verdict": "Strong Hire" | "Hire" | "Lean Hire" | "Mixed" | "Lean No Hire" | "No Hire",\n'
        '  "overall_score": 1.0 to 5.0,\n'
        '  "summary": "2-sentence calibrated debrief summary",\n'
        '  "time_complexity": "e.g. O(n) or N/A",\n'
        '  "space_complexity": "e.g. O(1) or N/A",\n'
        '  "dimensions": {\n'
        '    "communication": {"score": 1-5, "comment": "one concise sentence"},\n'
        '    "problem_solving": {"score": 1-5, "comment": "one concise sentence"},\n'
        '    "code_quality": {"score": 1-5, "comment": "one concise sentence"},\n'
        '    "edge_cases": {"score": 1-5, "comment": "one concise sentence"},\n'
        '    "complexity": {"score": 1-5, "comment": "one concise sentence"}\n'
        '  },\n'
        '  "strengths": ["concise strength 1", "concise strength 2"],\n'
        '  "improvements": ["concise improvement 1", "concise improvement 2"]\n'
        '}\n\n'
        f'Transcript:\n{transcript or "(no chat messages)"}\n\n'
        f'Final {language} code:\n```{language}\n{code_block[:3000] or "(no code submitted)"}\n```'
    )

    try:
        resp = ai.create_chat_completion(
            client,
            messages=[
                {'role': 'system', 'content': 'You are a calibrated senior engineering hiring committee reviewer. Respond with valid JSON only.'},
                {'role': 'user', 'content': prompt},
            ],
            model=model,
            temperature=0.2,
            max_tokens=1000,
            response_format={'type': 'json_object'},
        )
        raw = getattr(resp.choices[0].message, 'content', None) if getattr(resp, 'choices', None) else ''
        parsed = ai.extract_json_object(raw)

        verdict = parsed.get('verdict', 'Mixed')
        if verdict not in _VALID_VERDICTS:
            verdict = 'Mixed'

        dims_in = parsed.get('dimensions') if isinstance(parsed.get('dimensions'), dict) else {}
        dims_out = {}
        scores = []
        for key in ('communication', 'problem_solving', 'code_quality', 'edge_cases', 'complexity'):
            entry = dims_in.get(key) if isinstance(dims_in.get(key), dict) else {}
            try:
                sc = max(1, min(5, int(round(float(entry.get('score', 3))))))
            except (TypeError, ValueError):
                sc = 3
            scores.append(sc)
            dims_out[key] = {
                'score': sc,
                'comment': str(entry.get('comment', '')).strip() or 'No specific comment.',
            }

        overall_raw = parsed.get('overall_score')
        try:
            overall_score = round(max(1.0, min(5.0, float(overall_raw))), 1)
        except (TypeError, ValueError):
            overall_score = round(sum(scores) / len(scores), 1)

        scorecard = {
            'verdict': verdict,
            'overall_score': overall_score,
            'summary': str(parsed.get('summary', '')).strip(),
            'time_complexity': str(parsed.get('time_complexity', 'N/A')).strip() or 'N/A',
            'space_complexity': str(parsed.get('space_complexity', 'N/A')).strip() or 'N/A',
            'dimensions': dims_out,
            'strengths': [str(s).strip() for s in (parsed.get('strengths') or []) if str(s).strip()][:4],
            'improvements': [str(s).strip() for s in (parsed.get('improvements') or []) if str(s).strip()][:4],
            'hints_used': hints_count,
            'problem_title': problem_title,
            'evaluated_at': datetime.now().isoformat(),
        }

        session['scorecard'] = scorecard
        session['rating'] = verdict
        session['status'] = 'completed'
        if not session.get('ended_at'):
            session['ended_at'] = datetime.now().isoformat()
        sessions.save(session)
        return jsonify({'scorecard': scorecard, 'cached': False})
    except Exception as exc:
        return jsonify({'error': ai.format_provider_error(exc)}), 502


@bp.route('/api/sessions/<session_id>/analyze-complexity', methods=['POST'])
def analyze_complexity(session_id):
    """Analyze time & space complexity and main bottleneck of submitted code."""
    session = sessions.load(session_id)
    if not session:
        return jsonify({'error': 'Session not found'}), 404
    data = request.get_json(silent=True) or {}
    code = (data.get('code') or session.get('code') or '').strip()
    language = data.get('language') or session.get('language', 'python')
    if not code:
        return jsonify({'error': 'No code provided'}), 400

    try:
        client = ai.get_client()
        model = ai.get_model()
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400

    prompt = (
        f'Analyze this {language} code and return ONLY valid JSON:\n'
        '{"time": "O(...)", "space": "O(...)", "bottleneck": "one crisp sentence naming the main cost or confirming optimality"}\n\n'
        f'```{language}\n{code[:3000]}\n```'
    )
    try:
        resp = ai.create_chat_completion(
            client,
            messages=[
                {'role': 'system', 'content': 'You are a concise algorithm complexity analyzer. Return JSON only.'},
                {'role': 'user', 'content': prompt},
            ],
            model=model,
            temperature=0.1,
            max_tokens=200,
            response_format={'type': 'json_object'},
        )
        raw = getattr(resp.choices[0].message, 'content', None) if getattr(resp, 'choices', None) else ''
        parsed = ai.extract_json_object(raw)
        return jsonify({
            'time': str(parsed.get('time', 'N/A')).strip() or 'N/A',
            'space': str(parsed.get('space', 'N/A')).strip() or 'N/A',
            'bottleneck': str(parsed.get('bottleneck', '')).strip(),
        })
    except Exception as exc:
        return jsonify({'error': ai.format_provider_error(exc)}), 502


@bp.route('/api/sessions/<session_id>/dry-run', methods=['POST'])
def dry_run_trace(session_id):
    """Generate a step-by-step dry-run trace table and optional Mermaid flowchart."""
    session = sessions.load(session_id)
    if not session:
        return jsonify({'error': 'Session not found'}), 404
    data = request.get_json(silent=True) or {}
    code = (data.get('code') or session.get('code') or '').strip()
    language = data.get('language') or session.get('language', 'python')
    sample_input = (data.get('sample_input') or '').strip()

    try:
        client = ai.get_client()
        model = ai.get_model()
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400

    problem = problems.get_by_id(session.get('problem_id'))
    problem_ctx = problems.build_study_context(problem) if problem else ''

    prompt = (
        'Create a clear whiteboard dry-run trace for this coding problem/solution. '
        'Output ONLY valid JSON:\n'
        '{\n'
        '  "title": "Short trace title",\n'
        '  "sample_input": "input traced",\n'
        '  "steps": [{"step": 1, "state": "key variables/state", "action": "what happens"}],\n'
        '  "output": "final output",\n'
        '  "mermaid": "flowchart TD\\n  A[Start] --> B[End]"\n'
        '}\n\n'
        + (f'Problem:\n{problem_ctx[:1500]}\n\n' if problem_ctx else '')
        + (f'Sample Input: {sample_input}\n\n' if sample_input else '')
        + (f'Code ({language}):\n```{language}\n{code[:2500]}\n```' if code else 'No code yet — trace the recommended approach on a tiny example.')
    )
    try:
        resp = ai.create_chat_completion(
            client,
            messages=[
                {'role': 'system', 'content': 'You produce crisp whiteboard dry-run traces and simple valid Mermaid flowcharts in JSON only.'},
                {'role': 'user', 'content': prompt},
            ],
            model=model,
            temperature=0.25,
            max_tokens=900,
            response_format={'type': 'json_object'},
        )
        raw = getattr(resp.choices[0].message, 'content', None) if getattr(resp, 'choices', None) else ''
        parsed = ai.extract_json_object(raw)
        steps = parsed.get('steps') if isinstance(parsed.get('steps'), list) else []
        return jsonify({
            'title': str(parsed.get('title', 'Dry-Run Trace')).strip(),
            'sample_input': str(parsed.get('sample_input', sample_input)).strip(),
            'steps': steps[:12],
            'output': str(parsed.get('output', '')).strip(),
            'mermaid': str(parsed.get('mermaid', '')).strip(),
        })
    except Exception as exc:
        return jsonify({'error': ai.format_provider_error(exc)}), 502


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


def _resolve_test_spec(session, client, allow_ai_generation=True, model=None):
    problem = problems.get_by_id(session.get('problem_id'))
    if problem and problem.get('test_cases'):
        test_type = problem.get('test_type', 'function')
        display_name = problem.get('class_name') if test_type == 'class' else problem.get('function_name')
        if display_name:
            return test_type, display_name, problem.get('test_cases')

    fn_name, test_cases = _get_cached_generated_tests(session)
    if fn_name and test_cases:
        return 'function', fn_name, test_cases

    if not allow_ai_generation:
        return None, None, []

    context_messages = ai.build_context_window(
        session['messages'],
        max_messages=config.CHAT_HISTORY_MAX_MESSAGES,
        max_chars=config.CHAT_HISTORY_MAX_CHARS,
    )
    fn_name, test_cases = ai.generate_test_cases(client, context_messages, model=model)
    if not fn_name or not test_cases:
        return None, None, []

    _store_generated_tests(session, fn_name, test_cases)
    return 'function', fn_name, test_cases


def _run_tests_for_session(session, user_code, client, language='python', allow_ai_generation=True, model=None):
    if language == 'sql':
        test_type, display_name, test_cases = _resolve_test_spec(
            session, client, allow_ai_generation=allow_ai_generation, model=model
        )
        if not test_cases:
            return {
                'test_type': 'sql',
                'display_name': 'SQL',
                'success': False,
                'results': [],
                'error': 'No SQL test cases available yet. Use Run with your CREATE/INSERT/SELECT statements.',
            }
        return multilang_tester.run_sql_tests(user_code, display_name or 'query', test_cases)

    if language in ('javascript', 'c', 'cpp', 'java'):
        test_type, display_name, test_cases = _resolve_test_spec(
            session, client, allow_ai_generation=allow_ai_generation, model=model
        )
        if not display_name or not test_cases:
            return None
        if language == 'javascript':
            return multilang_tester.run_js_tests(user_code, test_type, display_name, test_cases)
        return multilang_tester.run_compiled_tests(
            user_code, language, test_type, display_name, test_cases, client, model=model
        )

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


@bp.route('/api/analytics', methods=['GET'])
def get_analytics():
    """Compute streak, average interview time, weak-topic heatmap, and spaced-repetition retry queue."""
    from collections import defaultdict
    from datetime import timedelta

    all_sessions_meta = sessions.list_all()
    all_problems = problems.load_all()
    problem_by_id = {str(p['id']): p for p in all_problems if 'id' in p}

    total_sessions = len(all_sessions_meta)
    total_duration_min = 0.0
    timed_count = 0
    active_days = set()

    cat_stats = defaultdict(lambda: {'attempts': 0, 'passes': 0, 'score_sum': 0.0, 'scored': 0})
    problem_latest = {}

    pass_ratings = {'strong hire', 'hire', 'lean hire'}
    weak_ratings = {'mixed', 'lean no hire', 'no hire'}

    now = datetime.now()

    for meta in all_sessions_meta:
        full = sessions.load(meta['id'])
        if not full:
            continue
        started_str = full.get('started_at')
        ended_str = full.get('ended_at')
        started_dt = None
        if started_str:
            try:
                started_dt = datetime.fromisoformat(started_str)
                active_days.add(started_dt.date())
            except ValueError:
                pass
        if started_dt and ended_str:
            try:
                ended_dt = datetime.fromisoformat(ended_str)
                mins = (ended_dt - started_dt).total_seconds() / 60.0
                if 0.2 <= mins <= 180:
                    total_duration_min += mins
                    timed_count += 1
            except ValueError:
                pass

        pid = full.get('problem_id')
        prob = problem_by_id.get(str(pid)) if pid is not None else None
        cat = (prob.get('category') if prob else full.get('focus')) or 'general'
        rating = (full.get('rating') or '').strip()
        sc = full.get('scorecard') if isinstance(full.get('scorecard'), dict) else None

        cat_stats[cat]['attempts'] += 1
        if rating.lower() in pass_ratings:
            cat_stats[cat]['passes'] += 1
        if sc and isinstance(sc.get('overall_score'), (int, float)):
            cat_stats[cat]['score_sum'] += float(sc['overall_score'])
            cat_stats[cat]['scored'] += 1

        if pid is not None and str(pid) not in problem_latest:
            problem_latest[str(pid)] = {
                'problem_id': pid,
                'title': (prob.get('title') if prob else full.get('problem_title')) or f'Problem {pid}',
                'category': cat,
                'rating': rating or 'Attempted',
                'last_dt': started_dt,
            }

    # Streak calculation (consecutive days ending today or yesterday)
    streak = 0
    if active_days:
        cursor = now.date()
        if cursor not in active_days and (cursor - timedelta(days=1)) in active_days:
            cursor = cursor - timedelta(days=1)
        while cursor in active_days:
            streak += 1
            cursor = cursor - timedelta(days=1)

    heatmap = []
    for cat, st in cat_stats.items():
        avg_score = round(st['score_sum'] / st['scored'], 1) if st['scored'] else None
        pass_rate = round((st['passes'] / st['attempts']) * 100) if st['attempts'] else 0
        heatmap.append({
            'category': cat,
            'attempts': st['attempts'],
            'pass_rate': pass_rate,
            'avg_score': avg_score,
        })
    heatmap.sort(key=lambda x: (x['pass_rate'], -x['attempts']))

    # Spaced repetition queue: weak/unrated -> 3 days; lean hire -> 7 days; strong/hire -> 14 days
    retry_queue = []
    for info in problem_latest.values():
        last_dt = info['last_dt']
        if not last_dt:
            continue
        r_low = info['rating'].lower()
        if r_low in weak_ratings or r_low == 'attempted':
            interval_days = 3
        elif r_low == 'lean hire':
            interval_days = 7
        else:
            interval_days = 14
        due_dt = last_dt + timedelta(days=interval_days)
        days_until = (due_dt.date() - now.date()).days
        retry_queue.append({
            'problem_id': info['problem_id'],
            'title': info['title'],
            'category': info['category'],
            'rating': info['rating'],
            'interval_days': interval_days,
            'days_until_due': days_until,
            'is_due': days_until <= 0,
        })
    retry_queue.sort(key=lambda x: (not x['is_due'], x['days_until_due']))

    return jsonify({
        'total_sessions': total_sessions,
        'streak_days': streak,
        'avg_duration_min': round(total_duration_min / timed_count, 1) if timed_count else 0,
        'heatmap': heatmap,
        'retry_queue': retry_queue[:12],
    })
