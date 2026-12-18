"""Parse compiler and runtime errors into structured IDE-style diagnostics."""
import re
from typing import List, Optional


_ANSI_RE = re.compile(r'\x1b\[[0-9;]*m')


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub('', text or '')


def sanitize_stderr(stderr: str, tmpdir: Optional[str] = None, filename: Optional[str] = None) -> str:
    """Remove ANSI codes and temporary directory prefixes from compiler/runtime output."""
    cleaned = strip_ansi(stderr or '')
    if tmpdir:
        cleaned = cleaned.replace(tmpdir.rstrip('/') + '/', '')
        cleaned = cleaned.replace(tmpdir.rstrip('\\') + '\\', '')
        cleaned = cleaned.replace(tmpdir, '')
    # Fallback regex for any stray engiprep_* temp path
    cleaned = re.sub(r'(?:[A-Za-z]:)?[^\s"\'()]*engiprep_[a-z]+_[^/\\\s"\'()]+[/\\]', '', cleaned)
    if filename:
        cleaned = cleaned.replace(f'./{filename}', filename)
    return cleaned


def _build_snippet(code: str, line_num: int, column: Optional[int] = None, end_column: Optional[int] = None):
    lines = (code or '').splitlines()
    if line_num < 1 or line_num > len(lines):
        return '', ''
    source_line = lines[line_num - 1]
    if column is None or column < 1:
        return source_line, ''
    start_idx = min(max(column - 1, 0), max(len(source_line), 0))
    width = 1
    if end_column is not None and end_column > column:
        width = max(1, end_column - column)
    pointer = ' ' * start_idx + '^' * width
    return source_line, pointer


def _make_diag(
    code: str,
    line: int,
    message: str,
    severity: str = 'error',
    column: Optional[int] = None,
    end_column: Optional[int] = None,
) -> dict:
    source_line, pointer = _build_snippet(code, line, column, end_column)
    return {
        'line': line,
        'column': column,
        'end_column': end_column,
        'severity': severity,
        'message': (message or '').strip(),
        'source_line': source_line,
        'pointer': pointer,
    }


def _dedupe(diags: List[dict]) -> List[dict]:
    seen = set()
    result = []
    for d in diags:
        key = (d.get('line'), d.get('column'), d.get('severity'), d.get('message'))
        if key in seen:
            continue
        seen.add(key)
        result.append(d)
    return result


def _parse_python(stderr: str, code: str, filename: str) -> List[dict]:
    lines = stderr.splitlines()
    if not lines:
        return []

    # Final exception line (e.g. "SyntaxError: invalid syntax" or "ZeroDivisionError: division by zero")
    exc_message = ''
    for line in reversed(lines):
        stripped = line.strip()
        if stripped:
            exc_message = stripped
            break

    # Find frames pointing to the user's file
    frame_re = re.compile(r'File\s+"([^"]+)",\s+line\s+(\d+)')
    user_frames = []
    for idx, line in enumerate(lines):
        match = frame_re.search(line)
        if not match:
            continue
        fpath = match.group(1)
        if filename in fpath or fpath.endswith('.py') and 'lib/python' not in fpath.lower() and 'site-packages' not in fpath.lower():
            user_frames.append((idx, int(match.group(2))))

    if not user_frames:
        return []

    frame_idx, line_num = user_frames[-1]
    column = None
    end_column = None

    # Look a few lines after the frame for Python caret indicators (^ or ~~~^)
    for lookahead in lines[frame_idx + 1:frame_idx + 5]:
        if '^' in lookahead:
            stripped_leading = lookahead.lstrip(' ')
            # Indentation of caret line relative to code line displayed by Python (usually 4 spaces)
            leading_offset = 0
            if frame_idx + 1 < len(lines):
                code_disp = lines[frame_idx + 1]
                code_lead = len(code_disp) - len(code_disp.lstrip(' '))
                src_lines = code.splitlines()
                if 1 <= line_num <= len(src_lines):
                    src_lead = len(src_lines[line_num - 1]) - len(src_lines[line_num - 1].lstrip(' '))
                    leading_offset = src_lead - code_lead
            first_caret = lookahead.find('^')
            last_caret = lookahead.rfind('^')
            first_tilde = lookahead.find('~')
            start_pos = first_caret
            if first_tilde != -1 and first_tilde < first_caret:
                start_pos = first_tilde
            if stripped_leading.startswith('^') or stripped_leading.startswith('~'):
                col_candidate = start_pos + leading_offset + 1
                end_candidate = last_caret + leading_offset + 2
                if col_candidate >= 1:
                    column = col_candidate
                    if end_candidate > column + 1:
                        end_column = end_candidate
            break

    return [_make_diag(code, line_num, exc_message or 'Python error', 'error', column, end_column)]


def _parse_javascript(stderr: str, code: str, filename: str) -> List[dict]:
    lines = stderr.splitlines()
    if not lines:
        return []

    escaped_file = re.escape(filename)
    # 1. Syntax / top-level error format: solution.js:LINE  (or solution.js:LINE:COL)
    header_re = re.compile(rf'(?:^|[/\\]){escaped_file}:(\d+)(?::(\d+))?\s*$')
    # 2. Stack frame format: at fn (solution.js:LINE:COL) or at solution.js:LINE:COL
    stack_re = re.compile(rf'(?:[/\\]|\(|^){escaped_file}:(\d+):(\d+)\)?')

    line_num = None
    column = None
    header_idx = None

    for idx, line in enumerate(lines):
        m = header_re.search(line.strip())
        if m:
            line_num = int(m.group(1))
            if m.group(2):
                column = int(m.group(2))
            header_idx = idx
            break

    # Look for caret column in Node syntax error block
    if header_idx is not None and column is None:
        for lookahead in lines[header_idx + 1:header_idx + 5]:
            if re.match(r'^\s*\^+\s*$', lookahead):
                column = lookahead.find('^') + 1
                break

    # Extract error message (e.g., "SyntaxError: Unexpected token '}'" or "ReferenceError: x is not defined")
    message = ''
    for line in lines:
        stripped = line.strip()
        if re.match(r'^(SyntaxError|ReferenceError|TypeError|RangeError|URIError|EvalError|AggregateError|Error):', stripped):
            message = stripped
            break

    if line_num is None:
        for line in lines:
            m = stack_re.search(line)
            if m:
                line_num = int(m.group(1))
                column = int(m.group(2))
                break

    if line_num is None:
        return []

    return [_make_diag(code, line_num, message or 'JavaScript error', 'error', column)]


def _parse_gcc_clang(stderr: str, code: str, filename: str) -> List[dict]:
    escaped_file = re.escape(filename)
    diag_re = re.compile(
        rf'^(?:.*[/\\])?{escaped_file}:(\d+)(?::(\d+))?:\s*(fatal error|error|warning|note):\s*(.+)$'
    )
    diags = []
    for line in stderr.splitlines():
        m = diag_re.match(line.strip())
        if not m:
            continue
        line_num = int(m.group(1))
        column = int(m.group(2)) if m.group(2) else None
        raw_sev = m.group(3)
        msg = m.group(4).strip()
        if raw_sev == 'note':
            severity = 'note'
        elif raw_sev == 'warning':
            severity = 'warning'
        else:
            severity = 'error'
        diags.append(_make_diag(code, line_num, msg, severity, column))
    return _dedupe(diags)


def _parse_java(stderr: str, code: str, filename: str) -> List[dict]:
    escaped_file = re.escape(filename)
    compile_re = re.compile(rf'^(?:.*[/\\])?{escaped_file}:(\d+):\s*(error|warning):\s*(.+)$')
    runtime_re = re.compile(rf'\((?:.*[/\\])?{escaped_file}:(\d+)\)')

    lines = stderr.splitlines()
    diags = []
    for idx, line in enumerate(lines):
        m = compile_re.match(line.strip())
        if m:
            line_num = int(m.group(1))
            severity = m.group(2)
            msg = m.group(3).strip()
            column = None
            for lookahead in lines[idx + 1:idx + 4]:
                if re.match(r'^\s*\^\s*$', lookahead):
                    column = lookahead.find('^') + 1
                    break
            diags.append(_make_diag(code, line_num, msg, severity, column))

    if diags:
        return _dedupe(diags)

    # Runtime exception stack trace
    exc_msg = ''
    for line in lines:
        stripped = line.strip()
        if stripped.startswith('Exception in thread') or re.match(r'^[a-zA-Z0-9_$.]+(Exception|Error)(:|$)', stripped):
            exc_msg = stripped
            break

    for line in lines:
        m = runtime_re.search(line)
        if m:
            line_num = int(m.group(1))
            return [_make_diag(code, line_num, exc_msg or 'Java runtime error', 'error')]

    return []


def parse_diagnostics(language: str, stderr: str, code: str, filename: Optional[str] = None) -> List[dict]:
    """Parse stderr for the given language into structured line/column diagnostics."""
    if not stderr or not stderr.strip():
        return []

    default_names = {
        'python': 'solution.py',
        'javascript': 'solution.js',
        'c': 'solution.c',
        'cpp': 'solution.cpp',
        'java': 'Solution.java',
    }
    target_file = filename or default_names.get(language, '')

    if language == 'python':
        return _parse_python(stderr, code, target_file)
    if language == 'javascript':
        return _parse_javascript(stderr, code, target_file)
    if language in ('c', 'cpp'):
        return _parse_gcc_clang(stderr, code, target_file)
    if language == 'java':
        return _parse_java(stderr, code, target_file)
    return []


def is_syntax_error(language: str, stderr: str) -> bool:
    """Return True if an interpreted language failed during parsing/syntax check."""
    if not stderr:
        return False
    if language == 'python':
        return bool(re.search(r'^(SyntaxError|IndentationError|TabError):', stderr, re.MULTILINE))
    if language == 'javascript':
        return bool(re.search(r'^SyntaxError:', stderr, re.MULTILINE))
    return False


def lint_python_code(code: str) -> List[dict]:
    """Lightweight AST + token linter for optional Python warning diagnostics.

    Flags:
      - trailing semicolons (;)
      - unused imports
      - unused local variables inside functions
      - bare except: clauses
    """
    import ast
    import io
    import tokenize

    if not code or not code.strip():
        return []

    diags: List[dict] = []

    # 1. Trailing semicolons (using tokenize so strings/comments are ignored)
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(code).readline))
        for idx, tok in enumerate(tokens):
            if tok.type == tokenize.OP and tok.string == ';':
                # Look ahead to next meaningful token
                nxt_idx = idx + 1
                while nxt_idx < len(tokens) and tokens[nxt_idx].type in (tokenize.NL, tokenize.COMMENT):
                    nxt_idx += 1
                if nxt_idx >= len(tokens) or tokens[nxt_idx].type in (tokenize.NEWLINE, tokenize.ENDMARKER):
                    diags.append(_make_diag(
                        code,
                        tok.start[0],
                        'Unnecessary trailing semicolon in Python (style warning)',
                        'warning',
                        tok.start[1] + 1,
                        tok.end[1] + 1,
                    ))
    except (tokenize.TokenError, IndentationError):
        pass

    # 2. AST checks
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return _dedupe(diags)

    # Track bare except:
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and node.type is None:
            diags.append(_make_diag(
                code,
                node.lineno,
                'Bare except: catches system-exiting exceptions; prefer `except Exception:`',
                'warning',
                node.col_offset + 1,
            ))

    # Track unused top-level imports
    imported = {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.asname or alias.name.split('.')[0]
                if not name.startswith('_'):
                    imported[name] = (node.lineno, node.col_offset + 1)
        elif isinstance(node, ast.ImportFrom):
            if node.module == '__future__':
                continue
            for alias in node.names:
                if alias.name == '*':
                    continue
                name = alias.asname or alias.name
                if not name.startswith('_'):
                    imported[name] = (node.lineno, node.col_offset + 1)

    loaded_names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            loaded_names.add(node.id)

    for name, (lineno, col) in imported.items():
        if name not in loaded_names:
            diags.append(_make_diag(
                code,
                lineno,
                f"Unused import '{name}'",
                'warning',
                col,
            ))

    # Track unused local variables inside functions
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        assigned = {}
        func_loaded = set()
        for child in ast.walk(node):
            if isinstance(child, ast.Name):
                if isinstance(child.ctx, ast.Load):
                    func_loaded.add(child.id)
                elif isinstance(child.ctx, ast.Store) and not child.id.startswith('_'):
                    assigned.setdefault(child.id, (child.lineno, child.col_offset + 1))
        for var_name, (lineno, col) in assigned.items():
            if var_name not in func_loaded:
                diags.append(_make_diag(
                    code,
                    lineno,
                    f"Local variable '{var_name}' is assigned but never used",
                    'warning',
                    col,
                ))

    diags.sort(key=lambda d: (d.get('line', 0), d.get('column') or 0))
    return _dedupe(diags)
