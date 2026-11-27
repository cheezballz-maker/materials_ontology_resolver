# Bounded OPSIN lanostane build

Official upstream: https://github.com/dan2097/opsin, commit `6c5b0cede13c1425968ede5f6867bba4449c3e93` (3.0-SNAPSHOT). All 165 Java/XML source files match the original installation after line-ending normalization. This establishes source correspondence, not binary reproducibility of the original JAR. Full hashes and local fork commit are in `build_manifest.json`.

The adjacent `opsin_fork` is a Git repository with original history, licence, tests and one isolated extension commit. `data/original_upstream.zip` preserves the upstream source; `data/original-opsin.jar` preserves the active pre-change binary. The original `opsin-master` installation is untouched.

From `opsin_fork`, with Java and Maven installed:

```powershell
mvn -B verify
```

This runs all upstream modules and the new parent-vocabulary tests. Two pre-existing disabled upstream tests remain skipped; no expected upstream result was edited. The sole vocabulary addition is the retained `lanost` parent in `naturalProducts.xml`. No Java parser/construction logic changed. Its IUPAC-numbered 5α scaffold, methyl positions and stereochemistry were checked against the official lanostane diagram and independent PubChem CID 9548665. Substitution/unsaturation use existing OPSIN machinery.

Run resolver-side graph, unfamiliar-derivative, negative and saved-name comparisons from the workspace root:

```powershell
python -B -X utf8 -m canonical_registry.stage_d.ontology_conformance_v1.parser_validation
```

The explicit runtime default is the immutable-named `opsin-3.0-resolver-lanostane-v1.jar` alongside this file. Bridge receipts include the artifact name, SHA256 and upstream version. The patch and build manifest make the extension version explicit even though upstream's embedded version remains 3.0-SNAPSHOT. Do not replace this artifact without repeating validation and updating provenance.
