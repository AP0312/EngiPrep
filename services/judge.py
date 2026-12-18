"""
Execution dispatcher for supported languages.
Routes code execution requests to the correct language runner.
"""
import shutil
import time

import config
from services import diagnostics
from services.runners import (
    c_runner,
    cpp_runner,
    java_runner,
    javascript_runner,
    python_runner,
    sql_runner,
)

SUPPORTED_LANGUAGES = {
    'python': python_runner,
    'javascript': javascript_runner,
    'c': c_runner,
    'cpp': cpp_runner,
    'java': java_runner,
    'sql': sql_runner,
}

LANGUAGE_LABELS = {
    'python': 'Python',
    'javascript': 'JavaScript',
    'c': 'C',
    'cpp': 'C++',
    'java': 'Java',
    'sql': 'SQL',
}

LANGUAGE_BINARIES = {
    'python': [],  # Uses current sys.executable
    'javascript': ['node'],
    'c': ['gcc'],
    'cpp': ['g++'],
    'java': ['javac', 'java'],
    'sql': [],  # Uses built-in sqlite3
}


_availability_cache = {}


def check_language_availability(language: str) -> dict:
    """Check whether required local compiler/runtime binaries are installed and runnable."""
    if language in _availability_cache:
        return _availability_cache[language]

    bins = LANGUAGE_BINARIES.get(language)
    if bins is None:
        return {'available': False, 'status': f'Unsupported language: {language}'}

    if language == 'java':
        if not java_runner.find_java_tool('javac') or not java_runner.find_java_tool('java'):
            result = {
                'available': False,
                'status': 'Java JDK not installed (install OpenJDK to run Java locally).',
            }
            _availability_cache[language] = result
            return result
        result = {'available': True, 'status': 'Java local runtime ready.'}
        _availability_cache[language] = result
        return result

    missing = [b for b in bins if shutil.which(b) is None]
    if missing:
        result = {
            'available': False,
            'status': f'Missing required tool(s): {", ".join(missing)}. Install to run locally.',
        }
        _availability_cache[language] = result
        return result

    label = LANGUAGE_LABELS.get(language, language)
    result = {'available': True, 'status': f'{label} local runtime ready.'}
    _availability_cache[language] = result
    return result


def dispatch(code: str, language: str, stdin: str = '', timeout: int = config.CODE_TIMEOUT, lint: bool = False) -> dict:
    """
    Execute code in the given language.

    Returns:
        {
            'status': 'success' | 'compilation_error' | 'runtime_error' | 'timeout' | 'unsupported_language',
            'stdout': str,
            'stderr': str,
            'exit_code': int,
            'diagnostics': list[dict],
            'execution_time_ms': int,
            'execution_mode': 'local',
        }
    """
    runner = SUPPORTED_LANGUAGES.get(language)
    if not runner:
        return {
            'status': 'unsupported_language',
            'stdout': '',
            'stderr': f'Unsupported language: {language!r}. Supported: {", ".join(SUPPORTED_LANGUAGES)}',
            'exit_code': 1,
            'diagnostics': [],
            'execution_time_ms': 0,
            'execution_mode': 'local',
        }

    start = time.monotonic()
    result = runner.run(code, stdin=stdin, timeout=timeout)
    elapsed_ms = int((time.monotonic() - start) * 1000)

    stderr = result.get('stderr', '')
    filename = result.get('filename')
    tmpdir = result.get('tmpdir')
    if stderr:
        stderr = diagnostics.sanitize_stderr(stderr, tmpdir=tmpdir, filename=filename)

    parsed_diagnostics = result.get('diagnostics')
    if parsed_diagnostics is None:
        parsed_diagnostics = diagnostics.parse_diagnostics(language, stderr, code, filename=filename)

    status = result.get('status', 'runtime_error')
    if status == 'runtime_error' and diagnostics.is_syntax_error(language, stderr):
        status = 'compilation_error'

    if lint and language == 'python' and status != 'compilation_error':
        lint_diags = diagnostics.lint_python_code(code)
        if lint_diags:
            parsed_diagnostics = list(parsed_diagnostics) + lint_diags

    return {
        'status': status,
        'stdout': result.get('stdout', ''),
        'stderr': stderr,
        'exit_code': result.get('exit_code', 1),
        'diagnostics': parsed_diagnostics,
        'execution_time_ms': elapsed_ms,
        'execution_mode': 'local',
    }
