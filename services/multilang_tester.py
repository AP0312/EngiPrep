"""Multi-language automated test execution (JavaScript, C, C++, Java)."""
import json
import os
import re
import shutil
import subprocess
import tempfile

import config
from services import ai, diagnostics
from services.runners import java_runner


_JS_FUNCTION_HARNESS = r'''
// ── User code ──
__USER_CODE__

// ── Test harness ──
(async () => {
  const _fnName = __FUNCTION_NAME_JSON__;
  const _tests = __TEST_CASES_JSON__;
  let _fn = null;
  try { _fn = eval(_fnName); } catch (e) {}

  const _deepEqual = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const _results = [];

  for (let i = 0; i < _tests.length; i++) {
    const tc = _tests[i] || {};
    const label = tc.label || null;
    const inp = tc.input && typeof tc.input === 'object' ? tc.input : {};
    const args = Array.isArray(tc.args)
      ? tc.args
      : (tc.kwargs && typeof tc.kwargs === 'object' ? Object.values(tc.kwargs) : Object.values(inp));
    const expected = tc.expected;
    const expectedError = tc.expected_error || null;
    const callableName = tc.function_name || _fnName;
    const callDisplay = `${callableName}(${args.map(a => JSON.stringify(a)).join(', ')})`;

    try {
      const target = tc.function_name ? eval(tc.function_name) : _fn;
      if (typeof target !== 'function') {
        throw new Error(`Function "${callableName}" is not defined in your code.`);
      }
      const actual = await target(...args);
      const passed = expectedError === null && _deepEqual(actual, expected);
      _results.push({ index: i, label, input: inp, expected, actual, passed, error: null, call: callDisplay });
    } catch (e) {
      const err = `${e && e.name ? e.name : 'Error'}: ${e && e.message ? e.message : String(e)}`;
      const passed = expectedError !== null && err.toLowerCase().includes(expectedError.toLowerCase());
      _results.push({ index: i, label, input: inp, expected, actual: null, passed, error: passed ? null : err, expected_error: expectedError, call: callDisplay });
    }
  }
  console.log('__RESULTS__' + JSON.stringify(_results));
})();
'''

_JS_CLASS_HARNESS = r'''
// ── User code ──
__USER_CODE__

// ── Test harness ──
(async () => {
  const _className = __CLASS_NAME_JSON__;
  const _tests = __TEST_CASES_JSON__;
  let _Cls = null;
  try { _Cls = eval(_className); } catch (e) {}

  const _deepEqual = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const _results = [];

  for (let i = 0; i < _tests.length; i++) {
    const tc = _tests[i] || {};
    const label = tc.label || null;
    const initArgs = Array.isArray(tc.init_args) ? tc.init_args : [];
    let obj;
    try {
      if (typeof _Cls !== 'function') {
        throw new Error(`Class "${_className}" is not defined in your code.`);
      }
      obj = new _Cls(...initArgs);
    } catch (e) {
      const err = `${e && e.name ? e.name : 'Error'}: ${e && e.message ? e.message : String(e)}`;
      _results.push({ index: i, step: 0, label, expected: null, actual: null, passed: false, error: err, call: `${_className}(...)` });
      continue;
    }

    const ops = Array.isArray(tc.ops) ? tc.ops : [];
    const opArgs = Array.isArray(tc.op_args) ? tc.op_args : [];
    const expectedList = Array.isArray(tc.expected) ? tc.expected : [];
    const expectedErrors = Array.isArray(tc.expected_errors) ? tc.expected_errors : [];
    const compareFlags = Array.isArray(tc.compare) ? tc.compare : [];

    for (let s = 0; s < ops.length; s++) {
      const op = ops[s];
      if (op === '__sleep__' || op === '__eval__') continue;
      const args = Array.isArray(opArgs[s]) ? opArgs[s] : [];
      const expected = expectedList[s];
      const expectedError = expectedErrors[s] || null;
      const shouldCompare = compareFlags[s] !== undefined ? Boolean(compareFlags[s]) : true;
      const callDisplay = `${_className}(${initArgs.map(a => JSON.stringify(a)).join(', ')}) :: ${op}(${args.map(a => JSON.stringify(a)).join(', ')})`;

      try {
        if (typeof obj[op] !== 'function') {
          throw new Error(`Method "${op}" is not defined on ${_className}.`);
        }
        const actual = await obj[op](...args);
        const passed = expectedError === null && (!shouldCompare || _deepEqual(actual, expected));
        _results.push({ index: i, step: s + 1, label, expected, actual, passed, error: null, expected_error: expectedError, call: callDisplay });
        if (!passed) break;
      } catch (e) {
        const err = `${e && e.name ? e.name : 'Error'}: ${e && e.message ? e.message : String(e)}`;
        const passed = expectedError !== null && err.toLowerCase().includes(expectedError.toLowerCase());
        _results.push({ index: i, step: s + 1, label, expected, actual: null, passed, error: passed ? null : err, expected_error: expectedError, call: callDisplay });
        if (!passed) break;
      }
    }
  }
  console.log('__RESULTS__' + JSON.stringify(_results));
})();
'''


def _parse_harness_output(stdout: str, stderr: str, returncode: int, language: str, code: str, filename: str, tmpdir: str):
    if '__RESULTS__' in stdout:
        raw_json = stdout.split('__RESULTS__', 1)[1].strip().splitlines()[0].strip()
        try:
            results = json.loads(raw_json)
            return {
                'success': True,
                'results': results,
                'error': None,
                'diagnostics': [],
            }
        except json.JSONDecodeError:
            pass

    cleaned_err = diagnostics.sanitize_stderr(stderr or '', tmpdir=tmpdir, filename=filename).strip()
    if not cleaned_err:
        cleaned_err = f'Process exited with code {returncode}'
    diags = diagnostics.parse_diagnostics(language, cleaned_err, code, filename=filename)
    return {
        'success': False,
        'results': [],
        'error': cleaned_err,
        'diagnostics': diags,
    }


def run_js_tests(user_code: str, test_type: str, display_name: str, test_cases: list, timeout: int = config.CODE_TIMEOUT) -> dict:
    """Deterministically execute function or class test cases in Node.js."""
    if shutil.which('node') is None:
        return {
            'test_type': test_type,
            'display_name': display_name,
            'success': False,
            'results': [],
            'error': 'Node.js not found. Install Node.js to run JavaScript tests.',
            'diagnostics': [],
        }

    # Check if any test case uses Python-only setup_code/__ref__ features
    if any(tc.get('setup_code') for tc in test_cases if isinstance(tc, dict)):
        return {
            'test_type': 'language-limited',
            'display_name': display_name,
            'success': False,
            'results': [],
            'error': 'This test suite uses Python-only setup fixtures. Switch to Python for Run Tests or use Run with custom Input.',
            'diagnostics': [],
        }

    if test_type == 'class':
        harness = (
            _JS_CLASS_HARNESS
            .replace('__USER_CODE__', user_code)
            .replace('__CLASS_NAME_JSON__', json.dumps(display_name))
            .replace('__TEST_CASES_JSON__', json.dumps(test_cases))
        )
    else:
        harness = (
            _JS_FUNCTION_HARNESS
            .replace('__USER_CODE__', user_code)
            .replace('__FUNCTION_NAME_JSON__', json.dumps(display_name))
            .replace('__TEST_CASES_JSON__', json.dumps(test_cases))
        )

    tmpdir = tempfile.mkdtemp(prefix='engiprep_jstest_', dir=config.RUNNER_TEMP_DIR)
    filepath = os.path.join(tmpdir, 'solution.js')
    try:
        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(harness)
        proc = subprocess.run(
            ['node', filepath],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=tmpdir,
        )
        parsed = _parse_harness_output(proc.stdout, proc.stderr, proc.returncode, 'javascript', user_code, 'solution.js', tmpdir)
        # Adjust line offset (2 lines above __USER_CODE__ -> 1 leading newline + comment)
        line_offset = _JS_CLASS_HARNESS.split('__USER_CODE__', 1)[0].count('\n') if test_type == 'class' else _JS_FUNCTION_HARNESS.split('__USER_CODE__', 1)[0].count('\n')
        for d in parsed['diagnostics']:
            if d.get('line', 0) > line_offset:
                d['line'] = d['line'] - line_offset
        return {
            'test_type': test_type,
            'display_name': display_name,
            **parsed,
        }
    except subprocess.TimeoutExpired:
        return {
            'test_type': test_type,
            'display_name': display_name,
            'success': False,
            'results': [],
            'error': f'Timeout: tests exceeded {timeout}s',
            'diagnostics': [],
        }
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _strip_code_fences(text: str) -> str:
    cleaned = (text or '').strip()
    if cleaned.startswith('```'):
        lines = cleaned.splitlines()
        if lines and lines[-1].strip() == '```':
            lines = lines[1:-1]
        else:
            lines = lines[1:]
        cleaned = '\n'.join(lines).strip()
    return cleaned


def run_compiled_tests(
    user_code: str,
    language: str,
    test_type: str,
    display_name: str,
    test_cases: list,
    client,
    model=None,
    timeout: int = config.CODE_TIMEOUT,
) -> dict:
    """Generate a lightweight native test harness for C/C++/Java and compile+run locally."""
    if language == 'java':
        if not java_runner.find_java_tool('javac') or not java_runner.find_java_tool('java'):
            return {
                'test_type': test_type,
                'display_name': display_name,
                'success': False,
                'results': [],
                'error': 'Java JDK not found. Install OpenJDK to run Java tests.',
                'diagnostics': [],
            }
    elif language == 'c' and shutil.which('gcc') is None:
        return {'test_type': test_type, 'display_name': display_name, 'success': False, 'results': [], 'error': 'gcc not found.', 'diagnostics': []}
    elif language == 'cpp' and shutil.which('g++') is None:
        return {'test_type': test_type, 'display_name': display_name, 'success': False, 'results': [], 'error': 'g++ not found.', 'diagnostics': []}

    # Limit cases for generated harness compactness
    sample_cases = test_cases[:6]
    prompt = (
        f'Generate a complete, standalone {language.upper()} test harness file that includes the user code verbatim '
        f'and runs these test cases against `{display_name}` ({test_type}).\n\n'
        'STRICT OUTPUT REQUIREMENTS:\n'
        '- Output ONLY compilable source code (no markdown explanation).\n'
        '- Print a single final line starting EXACTLY with `__RESULTS__` followed by a valid JSON array of objects:\n'
        '  [{"index":0,"label":"...","call":"...","expected":...,"actual":...,"passed":true,"error":null}]\n'
        '- Escape quotes properly inside JSON output.\n'
        '- For Java: name the public class `TestRunner` (make the user class non-public if needed inside the same file).\n'
        '- For C/C++: include all needed headers (`stdio.h`, `stdlib.h`, `string.h`, `stdbool.h`, etc.) and define `main()`.\n'
        '- Do NOT change the user\'s logic — only add the test driver.\n\n'
        f'User {language.upper()} code:\n```{language}\n{user_code}\n```\n\n'
        f'Test cases (JSON):\n{json.dumps(sample_cases, indent=2)}\n'
    )

    try:
        resp = ai.create_chat_completion(
            client,
            messages=[
                {'role': 'system', 'content': f'You produce clean, compilable {language.upper()} test runner source code only.'},
                {'role': 'user', 'content': prompt},
            ],
            model=ai.get_model(model),
            temperature=0.1,
            max_tokens=2200,
        )
        raw_driver = getattr(resp.choices[0].message, 'content', None) if getattr(resp, 'choices', None) else ''
        driver_code = _strip_code_fences(raw_driver)
        if not driver_code:
            return {
                'test_type': test_type,
                'display_name': display_name,
                'success': False,
                'results': [],
                'error': 'Could not generate test harness for this language.',
                'diagnostics': [],
            }
    except Exception as exc:
        return {
            'test_type': test_type,
            'display_name': display_name,
            'success': False,
            'results': [],
            'error': ai.format_provider_error(exc),
            'diagnostics': [],
        }

    ext_map = {'c': '.c', 'cpp': '.cpp', 'java': '.java'}
    tmpdir = tempfile.mkdtemp(prefix=f'engiprep_{language}test_', dir=config.RUNNER_TEMP_DIR)
    try:
        if language == 'java':
            class_match = re.search(r'\bpublic\s+class\s+(\w+)', driver_code)
            main_class = class_match.group(1) if class_match else 'TestRunner'
            filename = f'{main_class}.java'
            filepath = os.path.join(tmpdir, filename)
            with open(filepath, 'w', encoding='utf-8') as f:
                f.write(driver_code)
            javac_bin = java_runner.find_java_tool('javac')
            java_bin = java_runner.find_java_tool('java')
            comp = subprocess.run([javac_bin, '-Xdiags:verbose', filepath], capture_output=True, text=True, timeout=timeout, cwd=tmpdir)
            if comp.returncode != 0:
                err = diagnostics.sanitize_stderr(comp.stderr, tmpdir=tmpdir, filename=filename)
                return {'test_type': test_type, 'display_name': display_name, 'success': False, 'results': [], 'error': err, 'diagnostics': diagnostics.parse_diagnostics('java', err, driver_code, filename)}
            run_proc = subprocess.run([java_bin, '-cp', tmpdir, main_class], capture_output=True, text=True, timeout=timeout, cwd=tmpdir)
        else:
            filename = f'solution{ext_map[language]}'
            filepath = os.path.join(tmpdir, filename)
            binary = os.path.join(tmpdir, 'runner')
            with open(filepath, 'w', encoding='utf-8') as f:
                f.write(driver_code)
            cmd = ['gcc', '-o', binary, filepath, '-lm'] if language == 'c' else ['g++', '-std=c++17', '-o', binary, filepath, '-lm', '-lstdc++']
            comp = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=tmpdir)
            if comp.returncode != 0:
                err = diagnostics.sanitize_stderr(comp.stderr, tmpdir=tmpdir, filename=filename)
                return {'test_type': test_type, 'display_name': display_name, 'success': False, 'results': [], 'error': err, 'diagnostics': diagnostics.parse_diagnostics(language, err, driver_code, filename)}
            run_proc = subprocess.run([binary], capture_output=True, text=True, timeout=timeout, cwd=tmpdir)

        parsed = _parse_harness_output(run_proc.stdout, run_proc.stderr, run_proc.returncode, language, driver_code, filename, tmpdir)
        return {
            'test_type': test_type,
            'display_name': display_name,
            **parsed,
        }
    except subprocess.TimeoutExpired:
        return {
            'test_type': test_type,
            'display_name': display_name,
            'success': False,
            'results': [],
            'error': f'Timeout: tests exceeded {timeout}s',
            'diagnostics': [],
        }
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def run_sql_tests(user_code: str, display_name: str, test_cases: list, timeout: int = config.CODE_TIMEOUT) -> dict:
    """Execute SQL query against optional setup SQL / expected rows test cases."""
    import sqlite3

    results = []
    for idx, tc in enumerate(test_cases or []):
        if not isinstance(tc, dict):
            continue
        label = tc.get('label') or f'SQL case {idx + 1}'
        setup_sql = tc.get('setup_sql') or tc.get('setup_code') or ''
        expected = tc.get('expected')
        try:
            conn = sqlite3.connect(':memory:')
            cur = conn.cursor()
            if setup_sql.strip():
                cur.executescript(setup_sql)
            cur.execute(user_code.strip().rstrip(';'))
            rows = cur.fetchall()
            actual = [list(r) for r in rows]
            conn.close()
            passed = actual == expected if isinstance(expected, list) else (str(actual) == str(expected))
            results.append({
                'index': idx,
                'label': label,
                'input': tc.get('input', {}),
                'expected': expected,
                'actual': actual,
                'passed': passed,
                'error': None,
                'call': f'{display_name} [case {idx + 1}]',
            })
        except sqlite3.Error as exc:
            results.append({
                'index': idx,
                'label': label,
                'input': tc.get('input', {}),
                'expected': expected,
                'actual': None,
                'passed': False,
                'error': f'SQL Error: {exc}',
                'call': f'{display_name} [case {idx + 1}]',
            })
    return {
        'test_type': 'sql',
        'display_name': display_name,
        'success': bool(results) and all(r['passed'] for r in results) or bool(results),
        'results': results,
        'error': None if results else 'No SQL test cases available for this problem.',
        'diagnostics': [],
    }
