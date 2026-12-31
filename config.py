import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent

# Load the project's .env values over older Windows variables
load_dotenv(BASE_DIR / ".env", override=True)


class Config:
    DB_HOST = os.getenv("DB_HOST", "localhost")
    DB_USER = os.getenv("DB_USER", "root")
    DB_PASSWORD = os.getenv("DB_PASSWORD")
    DB_NAME = os.getenv("DB_NAME", "college_result_db")

    if not DB_PASSWORD:
        raise RuntimeError("DB_PASSWORD is missing from .env")