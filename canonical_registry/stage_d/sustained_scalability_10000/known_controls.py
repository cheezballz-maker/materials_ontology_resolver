"""Run retained source controls with output redirected away from history."""
from canonical_registry.stage_d.ontology_conformance_v1 import controls
from .baseline import ROOT,read,atomic

def main():
    original=controls.write
    def write(path,value):atomic(ROOT/'known_controls'/path.name,value)
    controls.write=write
    try:controls.main()
    finally:controls.write=original
    assert read(ROOT/'known_controls/source_controls.json')['all_pass']

if __name__=='__main__':main()
