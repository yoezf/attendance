# config.py — Baca konfigurasi dari file .env
import os
from dotenv import load_dotenv

load_dotenv()  # Baca file .env otomatis

DB_HOST     = os.environ["DB_HOST"]
DB_PORT     = os.environ.get("DB_PORT", "5432")
DB_NAME     = os.environ["DB_NAME"]
DB_USER     = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]

DATABASE_URL = f"postgresql://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{DB_NAME}"

SECRET_KEY   = os.environ.get("SECRET_KEY", "sfobewufewub1313")