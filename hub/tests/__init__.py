"""Hub tests. Run from hub/: python3 -m unittest discover -s tests -t .

The settings below are read once, when app.config is first imported, so they
are set here, before any test module loads.
"""
import atexit
import os
import shutil
import tempfile

_TMP = tempfile.mkdtemp(prefix="hub-test-")
atexit.register(shutil.rmtree, _TMP, ignore_errors=True)

os.environ["HUB_DB_PATH"] = os.path.join(_TMP, "hub.db")
os.environ["HUB_SITE"] = "test-site"
os.environ["HUB_AREA"] = "office"
os.environ["HUB_DEFAULT_FAMILY"] = "a210"
os.environ["HUB_BOARD_HOST_TEMPLATE"] = "{shelf}-b{slot}"
os.environ["HUB_BOARD_DOMAIN"] = "example.org"
