import os
import shutil
import subprocess
import tempfile

import config


def _binary_path(tmpdir: str) -> str:
    return os.path.join(tmpdir, 'solution')


def run(code: str, stdin: str = '', timeout: int = config.CODE_TIMEOUT) -> dict:
    tmpdir = tempfile.mkdtemp(prefix='engiprep_cpp_', dir=config.RUNNER_TEMP_DIR)
    filepath = os.path.join(tmpdir, 'solution.cpp')
    binary = _binary_path(tmpdir)
    try:
        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(code)

        # Compile with C++17 and helpful IDE-style warnings
        compile_result = subprocess.run(
            ['g++', '-std=c++17', '-Wall', '-Wextra', '-fdiagnostics-color=never', '-o', binary, filepath, '-lm', '-lstdc++'],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=tmpdir,
        )
        if compile_result.returncode != 0:
            return {
                'status': 'compilation_error',
                'stdout': compile_result.stdout,
                'stderr': compile_result.stderr,
                'exit_code': compile_result.returncode,
                'filename': 'solution.cpp',
                'tmpdir': tmpdir,
            }

        # Run
        result = subprocess.run(
            [binary],
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=tmpdir,
        )
        combined_stderr = ''
        if compile_result.stderr.strip():
            combined_stderr += compile_result.stderr.rstrip() + '\n'
        if result.stderr:
            combined_stderr += result.stderr
        status = 'success' if result.returncode == 0 else 'runtime_error'
        return {
            'status': status,
            'stdout': result.stdout,
            'stderr': combined_stderr,
            'exit_code': result.returncode,
            'filename': 'solution.cpp',
            'tmpdir': tmpdir,
        }
    except subprocess.TimeoutExpired:
        return {
            'status': 'timeout',
            'stdout': '',
            'stderr': f'Timeout: exceeded {timeout}s',
            'exit_code': 124,
        }
    except FileNotFoundError:
        return {
            'status': 'compilation_error',
            'stdout': '',
            'stderr': 'g++ not found. Make sure g++ is installed.',
            'exit_code': 1,
        }
    except Exception as exc:
        return {
            'status': 'runtime_error',
            'stdout': '',
            'stderr': str(exc),
            'exit_code': 1,
        }
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
