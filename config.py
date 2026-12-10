import os

BASE_DIR = os.path.abspath(os.path.dirname(__file__))


def _load_dotenv(env_path):
    """Load key=value pairs from .env if not already set in os.environ."""
    if not os.path.exists(env_path):
        return
    with open(env_path, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            k, v = line.split('=', 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


_load_dotenv(os.path.join(BASE_DIR, '.env'))


class Config:
    BASE_DIR = BASE_DIR
    SECRET_KEY = os.environ.get('SECRET_KEY', 'mohammad-construction-super-secure-secret-key-2025')
    HOST = os.environ.get('HOST', '0.0.0.0')
    PORT = int(os.environ.get('PORT', 8000) or 8000)
    DEBUG = os.environ.get('FLASK_DEBUG', 'false').lower() in ('1', 'true', 'yes')
    MAX_CONTENT_LENGTH = 32 * 1024 * 1024  # 32 MB max upload
    ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'webp', 'gif', 'jfif', 'avif', 'bmp', 'svg', 'tiff', 'heic'}
    MONGODB_URI = os.environ.get('MONGODB_URI', '')
    MONGODB_DB_NAME = os.environ.get('MONGODB_DB_NAME', 'mcel_backup')
    IMAGEKIT_PRIVATE_KEY = os.environ.get('IMAGEKIT_PRIVATE_KEY', '')
    IMAGEKIT_FOLDER = os.environ.get('IMAGEKIT_FOLDER', '/mcel')
