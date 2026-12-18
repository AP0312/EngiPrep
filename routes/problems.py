from flask import Blueprint, request, jsonify
from services import problems
from services import problem_generator

bp = Blueprint('problems', __name__)


@bp.route('/api/problems')
def list_problems():
    all_problems = problems.load_all()
    category = request.args.get('category')
    if category:
        all_problems = [p for p in all_problems if p['category'] == category]
    return jsonify([problems.serialize_for_list(p) for p in all_problems])


@bp.route('/api/problems/<int:problem_id>')
def get_problem(problem_id):
    problem = problems.get_by_id(problem_id)
    if not problem:
        return jsonify({'error': 'Problem not found'}), 404
    return jsonify(problems.serialize_full(problem))


@bp.route('/api/problems/generate', methods=['POST'])
def generate_problem():
    """Generate new AI-powered practice problems (ephemeral - frontend only, not saved to DB).

    Request body (all optional):
        category: str - Problem category
        difficulty: str - 'Easy', 'Medium', or 'Hard'
        topic: str - Specific topic hint
        count: int - Number of problems to generate (1-5, default 1)
    """
    data = request.get_json(silent=True) or {}
    category = data.get('category')
    difficulty = data.get('difficulty')
    topic = data.get('topic')
    count = data.get('count', 1)

    if difficulty and difficulty not in ('Easy', 'Medium', 'Hard'):
        return jsonify({'error': 'difficulty must be Easy, Medium, or Hard'}), 400
    if count and not isinstance(count, int):
        return jsonify({'error': 'count must be an integer'}), 400
    count = max(1, min(int(count), 5))

    generated = []
    errors = []
    batch_titles = []  # Track titles within this batch to avoid duplicates
    for _ in range(count):
        result = problem_generator.generate_problem_ephemeral(
            category=category, difficulty=difficulty, topic=topic,
            extra_titles=batch_titles,
        )
        if result and result.get('error'):
            errors.append(result['error'])
        else:
            serialized = problems.serialize_full(result)
            serialized['_ephemeral'] = True
            generated.append(serialized)
            # Add this title to the batch so the next call avoids it
            if result.get('title'):
                batch_titles.append(result['title'])

    return jsonify({
        'generated': generated,
        'errors': errors,
        'ephemeral': True,
        'message': f'Generated {len(generated)} problem(s) (frontend-only, not saved to DB)',
    })


@bp.route('/api/problems/import', methods=['POST'])
def import_problem():
    """Convert pasted LeetCode / custom interview prompt text into a structured problem."""
    data = request.get_json(silent=True) or {}
    raw_text = (data.get('text') or '').strip()
    if len(raw_text) < 20:
        return jsonify({'error': 'Please paste a full problem description (at least 20 characters).'}), 400

    result = problem_generator.import_custom_problem(raw_text)
    if result and result.get('error'):
        return jsonify({'error': result['error']}), 502

    serialized = problems.serialize_full(result)
    serialized['_ephemeral'] = True
    serialized['function_name'] = result.get('function_name', '')
    serialized['test_cases'] = result.get('test_cases', [])
    return jsonify({'problem': serialized})


@bp.route('/api/problems/categories')
def list_categories():
    """Return available categories and topics for problem generation."""
    return jsonify({
        'categories': list(problem_generator.TOPIC_POOLS.keys()),
        'topics': problem_generator.TOPIC_POOLS,
        'difficulties': problem_generator.DIFFICULTIES,
    })
