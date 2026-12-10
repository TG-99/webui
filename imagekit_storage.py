import os
import requests
from config import Config

IMAGEKIT_UPLOAD_URL = 'https://upload.imagekit.io/api/v1/files/upload'
IMAGEKIT_FILES_API_URL = 'https://api.imagekit.io/v1/files'


def is_imagekit_configured():
    return bool(Config.IMAGEKIT_PRIVATE_KEY)


def upload_to_imagekit(file_bytes, filename, subfolder='projects'):
    """
    Upload raw image bytes to ImageKit.io using the Private Key Upload API.
    Returns {'url': ..., 'file_id': ...} or raises RuntimeError on failure.
    """
    if not Config.IMAGEKIT_PRIVATE_KEY:
        raise RuntimeError('IMAGEKIT_PRIVATE_KEY is not configured')
    if Config.IMAGEKIT_PRIVATE_KEY.startswith('public_'):
        raise RuntimeError('IMAGEKIT_PRIVATE_KEY is set to a public_ key; use your private_ key from ImageKit Developer Options')

    base_folder = '/' + (Config.IMAGEKIT_FOLDER or 'mcel').strip('/')
    target_folder = f"{base_folder}/{subfolder.strip('/')}" if subfolder else base_folder

    resp = requests.post(
        IMAGEKIT_UPLOAD_URL,
        auth=(Config.IMAGEKIT_PRIVATE_KEY, ''),
        files={'file': (filename, file_bytes)},
        data={
            'fileName': filename,
            'folder': target_folder,
            'useUniqueFileName': 'true',
        },
        timeout=30,
    )
    if resp.status_code not in (200, 201):
        raise RuntimeError(f"ImageKit upload failed ({resp.status_code}): {resp.text}")

    data = resp.json()
    return {
        'url': data['url'],
        'file_id': data['fileId'],
    }


def delete_from_imagekit(file_id):
    """Delete a file from ImageKit.io by fileId. Returns True if deleted or already gone."""
    if not Config.IMAGEKIT_PRIVATE_KEY or not file_id:
        return False

    resp = requests.delete(
        f"{IMAGEKIT_FILES_API_URL}/{file_id}",
        auth=(Config.IMAGEKIT_PRIVATE_KEY, ''),
        timeout=15,
    )
    return resp.status_code in (200, 204, 404)
