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
LLM_BASE_URL = os.getenv("READER_LLM_BASE_URL", "").strip().rstrip("/")
LLM_MODEL = os.getenv("READER_LLM_MODEL", "qwen4").strip()
SESSION_SECRET = os.getenv("READER_SESSION_SECRET", "")
