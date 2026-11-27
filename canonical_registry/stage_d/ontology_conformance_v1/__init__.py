"""Isolated ontology conformance, nomenclature and matched chemical validation."""
from pathlib import Path
import runpy

ROOT = Path(__file__).resolve().parents[2]
# Use the existing application's dependency bootstrap, without opening registries.
runpy.run_path(str(ROOT/'canonical_substance_creation/bootstrap.py'))
