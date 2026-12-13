from sites.kaixinman import Kaixinman
from database import SessionLocal
from utils.logging_config import configure_logging

configure_logging()

site = Kaixinman(SessionLocal)
site.process_catalog()