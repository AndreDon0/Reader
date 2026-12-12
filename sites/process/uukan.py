from sites.uukan import Uukan
from database import SessionLocal
from utils.logging_config import configure_logging

configure_logging()

site = Uukan(SessionLocal)
site.process_catalog()
