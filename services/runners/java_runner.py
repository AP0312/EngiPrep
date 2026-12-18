import os
import re
import shutil
import subprocess
import tempfile
from glob import glob

import config


def find_java_tool(tool_name: str):
    """Locate a working javac/java executable across PATH, JAVA_HOME, and Homebrew."""
    candidates = []
    from_path = shutil.which(tool_name)
    if from_path:
        candidates.append(from_path)

    java_home = os.environ.get('JAVA_HOME', '').strip()
    if java_home:
        candidates.append(os.path.join(java_home, 'bin', tool_name))

    # Common macOS Homebrew & JDK locations (useful when brew didn't symlink into /usr/bin)
    candidates.extend([
        f'/opt/homebrew/opt/openjdk/bin/{tool_name}',
        f'/usr/local/opt/openjdk/bin/{tool_name}',
        *sorted(glob(f'/opt/homebrew/opt/openjdk@*/bin/{tool_name}'), reverse=True),
        *sorted(glob(f'/usr/local/opt/openjdk@*/bin/{tool_name}'), reverse=True),
        *sorted(glob(f'/Library/Java/JavaVirtualMachines/*/Contents/Home/bin/{tool_name}'), reverse=True),
    ])

    seen = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        if not os.path.isfile(candidate) or not os.access(candidate, os.X_OK):
            continue
        # Verify it actually works (macOS /usr/bin/javac is a stub that exits non-zero when no JDK exists)
        try:
            probe = subprocess.run(
                [candidate, '-version'],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if probe.returncode == 0:
                return candidate
        except Exception:
            continue
    return None


def _strip_comments_and_strings(code: str) -> str:
    pattern = re.compile(
        r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',
    )
    return pattern.sub(' ', code)


def _extract_class_name(code: str) -> str:
    cleaned = _strip_comments_and_strings(code)
    match = re.search(r'\bpublic\s+class\s+(\w+)', cleaned)
    if match:
        return match.group(1)
    # Fallback: first class declaration when main() is inside a non-public class
    match = re.search(r'\bclass\s+(\w+)', cleaned)
    return match.group(1) if match else 'Solution'


def run(code: str, stdin: str = '', timeout: int = config.CODE_TIMEOUT) -> dict:
    javac_bin = find_java_tool('javac')
    java_bin = find_java_tool('java')
    if not javac_bin or not java_bin:
        return {
            'status': 'compilation_error',
            'stdout': '',
            'stderr': 'Java JDK not found. Install OpenJDK (macOS: brew install openjdk, Ubuntu/Debian: sudo apt install default-jdk, Windows: scoop install openjdk).',
            'exit_code': 1,
            'filename': 'Solution.java',
        }

    tmpdir = tempfile.mkdtemp(prefix='engiprep_java_', dir=config.RUNNER_TEMP_DIR)
    class_name = _extract_class_name(code)
    filename = class_name + '.java'
    filepath = os.path.join(tmpdir, filename)
    try:
        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(code)

        # Compile with verbose diagnostics
        compile_result = subprocess.run(
            [javac_bin, '-Xdiags:verbose', filepath],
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
                'filename': filename,
                'tmpdir': tmpdir,
            }

        # Run
        result = subprocess.run(
            [java_bin, '-cp', tmpdir, class_name],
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
            'filename': filename,
            'tmpdir': tmpdir,
        }
    except subprocess.TimeoutExpired:
        return {
            'status': 'timeout',
            'stdout': '',
            'stderr': f'Timeout: exceeded {timeout}s',
            'exit_code': 124,
            'filename': filename,
            'tmpdir': tmpdir,
        }
    except FileNotFoundError:
        return {
            'status': 'compilation_error',
            'stdout': '',
            'stderr': 'javac/java not found. Make sure OpenJDK is installed.',
            'exit_code': 1,
            'filename': filename,
            'tmpdir': tmpdir,
        }
    except Exception as exc:
        return {
            'status': 'runtime_error',
            'stdout': '',
            'stderr': str(exc),
            'exit_code': 1,
            'filename': filename,
            'tmpdir': tmpdir,
        }
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
