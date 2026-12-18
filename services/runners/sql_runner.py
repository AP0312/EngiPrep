import re
import sqlite3

import config
from services import diagnostics


def _split_sql_statements(code: str):
    """Split SQL into (stmt_text, start_line, start_col) respecting strings/comments."""
    statements = []
    n = len(code)
    i = 0
    line = 1
    col = 1

    buf_chars = []
    stmt_start_line = None
    stmt_start_col = None

    def flush():
        nonlocal stmt_start_line, stmt_start_col
        stmt = ''.join(buf_chars).strip()
        buf_chars.clear()
        if stmt and stmt_start_line is not None:
            statements.append((stmt, stmt_start_line, stmt_start_col))
        stmt_start_line = None
        stmt_start_col = None

    in_single = False
    in_double = False
    in_line_comment = False
    in_block_comment = False

    while i < n:
        ch = code[i]
        nxt = code[i + 1] if i + 1 < n else ''

        if in_line_comment:
            if ch == '\n':
                in_line_comment = False
                line += 1
                col = 1
            else:
                col += 1
            i += 1
            continue

        if in_block_comment:
            if ch == '*' and nxt == '/':
                in_block_comment = False
                col += 2
                i += 2
                continue
            if ch == '\n':
                line += 1
                col = 1
            else:
                col += 1
            i += 1
            continue

        if not in_single and not in_double:
            if ch == '-' and nxt == '-':
                in_line_comment = True
                col += 2
                i += 2
                continue
            if ch == '/' and nxt == '*':
                in_block_comment = True
                col += 2
                i += 2
                continue
            if ch == ';':
                flush()
                col += 1
                i += 1
                continue

        if ch == "'" and not in_double:
            if in_single and nxt == "'":
                buf_chars.append("''")
                col += 2
                i += 2
                continue
            in_single = not in_single
        elif ch == '"' and not in_single:
            if in_double and nxt == '"':
                buf_chars.append('""')
                col += 2
                i += 2
                continue
            in_double = not in_double

        if stmt_start_line is None and not ch.isspace():
            stmt_start_line = line
            stmt_start_col = col

        if stmt_start_line is not None:
            buf_chars.append(ch)

        if ch == '\n':
            line += 1
            col = 1
        else:
            col += 1
        i += 1

    flush()
    return statements


def _locate_sql_error(code: str, stmt: str, start_line: int, start_col: int, error_msg: str):
    """Find the most accurate 1-based line and column for a SQLite error."""
    near_match = re.search(r'near\s+"([^"]+)"', error_msg)
    if near_match:
        token = near_match.group(1)
        pos = stmt.find(token)
        if pos != -1:
            prefix = stmt[:pos]
            newlines = prefix.count('\n')
            err_line = start_line + newlines
            if newlines == 0:
                err_col = start_col + len(prefix)
            else:
                err_col = len(prefix.rsplit('\n', 1)[1]) + 1
            return err_line, err_col
    return start_line, start_col


def run(code: str, stdin: str = '', timeout: int = config.CODE_TIMEOUT) -> dict:
    """Execute SQL against an in-memory SQLite database with line/column error reporting."""
    output_lines = []
    errors = []
    diags = []

    try:
        conn = sqlite3.connect(':memory:')
        cursor = conn.cursor()

        statements = _split_sql_statements(code)
        for stmt, start_line, start_col in statements:
            try:
                cursor.execute(stmt)
                if cursor.description:
                    cols = [d[0] for d in cursor.description]
                    output_lines.append(' | '.join(cols))
                    output_lines.append('-' * (sum(len(c) for c in cols) + 3 * (len(cols) - 1)))
                    for row in cursor.fetchall():
                        output_lines.append(' | '.join(str(v) if v is not None else 'NULL' for v in row))
            except sqlite3.Error as exc:
                msg = str(exc)
                err_line, err_col = _locate_sql_error(code, stmt, start_line, start_col, msg)
                errors.append(f'query.sql:{err_line}:{err_col}: error: {msg}')
                diags.append(diagnostics._make_diag(code, err_line, msg, 'error', err_col))

        conn.commit()
        conn.close()
    except Exception as exc:
        return {
            'status': 'runtime_error',
            'stdout': '\n'.join(output_lines),
            'stderr': str(exc),
            'exit_code': 1,
            'diagnostics': diags,
            'filename': 'query.sql',
        }

    if errors:
        return {
            'status': 'compilation_error' if any('syntax error' in e.lower() for e in errors) else 'runtime_error',
            'stdout': '\n'.join(output_lines),
            'stderr': '\n'.join(errors),
            'exit_code': 1,
            'diagnostics': diags,
            'filename': 'query.sql',
        }

    return {
        'status': 'success',
        'stdout': '\n'.join(output_lines),
        'stderr': '',
        'exit_code': 0,
        'diagnostics': [],
        'filename': 'query.sql',
    }
