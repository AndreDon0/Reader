from sites.pigmh import Pigmh
from database import SessionLocal
from utils.logging_config import configure_logging

configure_logging()

site = Pigmh(SessionLocal)
site.process_catalog()
