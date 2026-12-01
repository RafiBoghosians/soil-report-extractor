"""Test traces go to a temporary folder, not next to real runs in .cache/traces."""
import os
import tempfile

os.environ["SOILX_TRACES"] = tempfile.mkdtemp(prefix="soilx-test-traces-")
