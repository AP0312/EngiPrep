import json
import os
import tempfile

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.dirname(__file__)

def _select_writable_dir(preferred, fallback_name):
    candidates = [preferred, os.path.join(tempfile.gettempdir(), fallback_name)]
    for candidate in candidates:
        try:
            os.makedirs(candidate, exist_ok=True)
            probe = tempfile.NamedTemporaryFile(dir=candidate, delete=True)
            probe.close()
            return candidate
        except OSError:
            continue
    return tempfile.gettempdir()


if os.environ.get('VERCEL') == '1':
    sessions_dir = os.path.join(tempfile.gettempdir(), 'codeprep_sessions')
    runner_temp_dir = os.path.join(tempfile.gettempdir(), 'codeprep_tmp')
elif os.environ.get('RAILWAY_ENVIRONMENT'):
    sessions_dir = os.path.join('/tmp', 'codeprep_sessions')
    runner_temp_dir = os.path.join('/tmp', 'codeprep_tmp')
else:
    sessions_dir = os.path.join(BASE_DIR, 'user_data', 'sessions')
    runner_temp_dir = os.path.join(BASE_DIR, 'user_data', 'tmp')

SESSIONS_DIR = _select_writable_dir(sessions_dir, 'codeprep_sessions')
RUNNER_TEMP_DIR = _select_writable_dir(runner_temp_dir, 'codeprep_tmp')

PROBLEMS_DIR = os.path.join(BASE_DIR, 'problems')
PROMPTS_DIR = os.path.join(BASE_DIR, 'prompts')

os.makedirs(SESSIONS_DIR, exist_ok=True)
os.makedirs(RUNNER_TEMP_DIR, exist_ok=True)

# Pollinations AI (OpenAI-compatible)
OPENAI_BASE_URL = (os.environ.get('OPENAI_BASE_URL') or '').strip() or 'https://text.pollinations.ai/openai'
CHAT_MODEL = (
    (os.environ.get('OPENAI_MODEL') or '').strip()
    or (os.environ.get('CHAT_MODEL') or '').strip()
    or 'openai'
)

# OpenAI models (used only for realtime/voice features)
REALTIME_MODEL = 'gpt-4o-realtime-preview'
TRANSCRIPTION_MODEL = 'gpt-4o-mini-transcribe'

# Chat parameters — kept tight so first token arrives fast
CHAT_TEMPERATURE = 0.65
CHAT_MAX_TOKENS = 1500        # was 4000: interviewer replies don't need essay length
START_MAX_TOKENS = 1000        # enough for full problem statement + greeting
VOICE_CHAT_MAX_TOKENS = 450    # concise spoken interviewer turns
VOICE_START_MAX_TOKENS = 550   # brief greeting + clear problem statement
RESEARCH_TEMPERATURE = 0.55
RESEARCH_MAX_TOKENS = 1200     # was 3000: tutor hints stay focused
TEST_GEN_TEMPERATURE = 0.2
TEST_GEN_MAX_TOKENS = 2000
# Smaller context = smaller prompt per request = faster TTFT on any provider
CHAT_HISTORY_MAX_MESSAGES = 10    # was 14
CHAT_HISTORY_MAX_CHARS = 12000    # was 24000
RESEARCH_HISTORY_MAX_MESSAGES = 8  # was 12
RESEARCH_HISTORY_MAX_CHARS = 10000 # was 18000

# Code execution
CODE_TIMEOUT = 5

# Voice / Realtime
REALTIME_API_URL = 'https://api.openai.com/v1/realtime/calls'
VOICE_NAME = 'ash'
VAD_THRESHOLD = 0.5
VAD_PREFIX_PADDING_MS = 300
VAD_SILENCE_DURATION_MS = 500

# Flask
FLASK_PORT = int(os.environ.get('PORT', 5000))
FLASK_DEBUG = not os.environ.get('RAILWAY_ENVIRONMENT')

# SSE headers reused by all streaming endpoints
# X-Accel-Buffering: no  — disables nginx/Railway proxy buffering
# Do NOT add Connection: keep-alive — invalid on HTTP/2, breaks Railway proxy
SSE_HEADERS = {
    'Cache-Control': 'no-cache',
    'X-Accel-Buffering': 'no',
}


def _load_prompt(filename):
    with open(os.path.join(PROMPTS_DIR, filename), encoding='utf-8') as f:
        return f.read()


SYSTEM_PROMPT = _load_prompt('interviewer.txt')
SESSION_CONFIG = _load_prompt('session_config.txt')
FOCUS_PROMPTS = json.loads(_load_prompt('focus_prompts.json'))
TEST_GEN_PROMPT = _load_prompt('test_generation.txt')
VOICE_SYSTEM_PROMPT = _load_prompt('voice_interviewer.txt')
TUTOR_SYSTEM_PROMPT = _load_prompt('tutor.txt')
