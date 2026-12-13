"""Keep pytest temporary files in the configured test workspace."""
from pathlib import Path
import os
import tempfile
import uuid


def pytest_configure(config):
    """Keep this project's tests and caches in its ignored artifact directory."""
    root = Path(__file__).resolve().parents[1] / 'artifacts' / 'pytest-temp'
    root.mkdir(parents=True, exist_ok=True)
    os.environ['TEMP'] = str(root)
    os.environ['TMP'] = str(root)
    tempfile.tempdir = None
    if not config.option.basetemp:
        config.option.basetemp = str(root / uuid.uuid4().hex)
