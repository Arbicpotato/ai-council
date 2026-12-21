"""Machine-local Amp selection. Never infer a workspace from a project file."""

import os
from pathlib import Path
import re


HOME = Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.local' / 'share') / 'AI-Council'
ORIGIN_FILE = HOME / 'workspace.txt'


def validate_origin(value: str) -> str:
    url = value.strip().lower().removesuffix('/')
    if not re.fullmatch(r'https://(?:ampcode\.com|[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.ampcode\.app)', url):
        raise ValueError('Enter https://ampcode.com or https://<workspace>.ampcode.app without a path or credentials.')
    return url


def current_origin() -> str:
    try:
        return validate_origin(ORIGIN_FILE.read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        return ''


AMP_URL = current_origin()
RUNS_DIR = HOME / (AMP_URL.removeprefix('https://') or 'offline') / 'runs'


if __name__ == '__main__' and AMP_URL:
    print(AMP_URL)
