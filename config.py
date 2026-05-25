import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
OUTPUT_DIR = os.path.join(BASE_DIR, "output")
TASK_DIR = os.path.join(BASE_DIR, "tasks")

TS_SEGMENT_DURATION = 10

ALLOWED_EXTENSIONS = {".mp4", ".avi", ".mov", ".mkv", ".webm", ".flv", ".wmv", ".m4v", ".ts", ".mpg", ".mpeg"}

MAX_FILE_SIZE = 2 * 1024 * 1024 * 1024

UPLOAD_TIMEOUT = 3600
REQUEST_TIMEOUT = 3600

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(OUTPUT_DIR, exist_ok=True)
os.makedirs(TASK_DIR, exist_ok=True)
