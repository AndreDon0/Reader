import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.engine import URL

load_dotenv()
DATABASE_IP = os.getenv("DATABASE_IP", "127.0.0.1")
DATABASE_PORT = int(os.getenv("DATABASE_PORT", "60209"))
DATABASE_PASSWORD = os.getenv("DATABASE_PASSWORD") or os.getenv("POSTGRES_PASSWORD")
VPN_SUBSCRIPTION_URL = os.getenv("VPN_SUBSCRIPTION_URL", "")

DATABASE_URL = URL.create(
    drivername="postgresql+psycopg",
    username="reader",
    password=DATABASE_PASSWORD,
    host=DATABASE_IP,
    port=DATABASE_PORT,
    database=os.getenv("DATABASE_NAME", "reader"),
)

FILES_PATH = Path(os.getenv("READER_FILES_PATH", "/srv/storage/reader/files"))
COVERS_PATH = Path(os.getenv("READER_COVERS_PATH", FILES_PATH.parent / "covers"))
SESSION_SECRET = os.getenv("READER_SESSION_SECRET", "")

LLM_BASE_URL = os.getenv("READER_LLM_BASE_URL", "").strip().rstrip("/")
LLM_MODEL = os.getenv("READER_LLM_MODEL", "qwen4").strip()

# Model tuning. Timeouts are in seconds. Only malformed results get a corrective retry.
LLM_TIMEOUT = (4, 100)  # Connect, read
LLM_CONCURRENCY = 2
LLM_QUEUE_TIMEOUT = 3
LLM_RETRIES = 1
LLM_RETRY_AFTER = 15
LLM_TEMPERATURE = 0.0
LLM_ENABLE_THINKING = False
LLM_MAX_TOKENS = {"word": 2400, "sentence": 1800, "ask": 850, "easy": 3072, "ruby": 7000}

# Public text limits shared by the reader and request validation, in Unicode code points.
STUDY_LIMITS = {"context": 350, "selection": 120, "batch_blocks": 10, "batch_chars": 1100}
