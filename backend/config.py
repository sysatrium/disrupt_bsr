import os

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql+psycopg://meeting:meeting@localhost:5432/meeting")
MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")
COOKIE_NAME = "meeting_workspace"
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() == "true"
SESSION_DAYS = 30
MAX_PROJECTS = int(os.environ.get("MAX_PROJECTS", "12"))
MAX_DOCUMENTS_PER_PROJECT = int(os.environ.get("MAX_DOCUMENTS_PER_PROJECT", "20"))
MAX_UPLOAD_BYTES = 32 * 1024
MAX_DOCUMENT_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_DOCUMENT_TEXT_BYTES = 128 * 1024
MAX_LINES = 400
HOURLY_SESSIONS = int(os.environ.get("HOURLY_SESSIONS", "240"))
HOURLY_ANALYSES = int(os.environ.get("HOURLY_ANALYSES", "120"))
HOURLY_ANALYSES_PER_SESSION = int(os.environ.get("HOURLY_ANALYSES_PER_SESSION", "16"))
MAX_ATTEMPTS = 3
