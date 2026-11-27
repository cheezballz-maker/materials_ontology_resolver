# Desktop setup

Use a local NTFS directory on the desktop's NVMe SSD. The commands use `D:\Materials\resolver` as an example. The path and Windows username may differ. The handover ends at validation and optional benchmarking.

## 1. Stage the files on the laptop

Use a company-approved encrypted transfer disk. In the laptop workspace root, close registry writers and stage the mandatory artifacts. Add `--include-benchmark` for only the three benchmark inputs, or `--include-recommended` for the benchmark and private historical material. The script checks every file and stops if it sees an active write handle, a SQLite sidecar, or an existing destination with different bytes.

```powershell
python -B -m migration.desktop_handover.transfer stage --destination 'E:\MaterialsTransfer'
```

The private transfer manifest records exact source and destination paths. `TRANSFER_TOTALS.json` has directory and category totals. Keep the transfer disk and the manifest inside the approved environment.

## 2. Install and clone

Install Windows x64 Python **3.14.3** and an x64 JDK with `java` and `javac` on PATH. The exact verified JDK was Oracle **17.0.12+8-LTS-286**. Use the observed versions for the isolated reproducibility check. Record and revalidate any newer organization-approved versions before a production run. [Python 3.14.3](https://www.python.org/downloads/release/python-3143/) · [Oracle JDK 17 archive](https://www.oracle.com/java/technologies/javase/jdk17-archive-downloads.html)

Install Apache Maven **3.9.16** only if rebuilding OPSIN from source. The migrated JAR contains the Windows x64 JNA and native InChI DLLs. It was built with `jna-inchi-core` **1.3.1** and returned official InChI **1.07.2** in the laptop check. [Apache Maven 3.9.16](https://maven.apache.org/docs/3.9.16/release-notes.html)

```powershell
$TransferRoot = 'E:\MaterialsTransfer'
$ProjectRoot = 'D:\Materials\resolver'
$Handover = 'migration\desktop_handover'
$State = Get-Content -LiteralPath (Join-Path $TransferRoot "$Handover\GIT_STATE.json") -Raw | ConvertFrom-Json
git clone -c core.longpaths=true --branch $State.branch $State.repository_url $ProjectRoot
Set-Location -LiteralPath $ProjectRoot
git switch --detach $State.commit_sha
if ((git rev-parse HEAD) -ne $State.commit_sha) { throw 'Wrong resolver commit' }
py -3.14 -c "import platform; assert platform.python_version() == '3.14.3'"
py -3.14 -m venv .venv
$Py = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
& $Py -m pip install 'pip==26.2.1'
& $Py -m pip install -r "$Handover\requirements-desktop.txt"
& $Py -m pip check
java -version
javac -version
```

The published source preserves the validated file bytes. Keep its Git line-ending settings.

## 3. Restore the private files and the OPSIN fork

Repeat the same optional transfer switch you used on the laptop. A benchmark comparison requires the three files identified in `BENCHMARK_CONFIGURATION.json`.

```powershell
& $Py -B -m migration.desktop_handover.transfer restore --source $TransferRoot --destination $ProjectRoot
$Opsin = Join-Path $ProjectRoot 'canonical_registry\stage_d\ontology_conformance_v1\opsin_fork'
$Bundle = Join-Path $ProjectRoot "$Handover\frozen\opsin-resolver-lanostane-v1.bundle"
git clone -c core.longpaths=true --branch resolver-lanostane-v1 $Bundle $Opsin
if ((git -C $Opsin rev-parse HEAD) -ne 'c0f166e1f30f94593ce1281b3b81613941bbf1f6') { throw 'Wrong OPSIN source revision' }
```

To check an OPSIN rebuild, run `mvn -B verify` from the restored fork. The exact tested JAR is a mandatory transfer because a rebuild can differ at byte level. To rebuild indexes in a separate disposable workspace using the pinned FULL256 archive, run the two commands below. Keep the transferred indexes for the matched benchmark.

```powershell
& $Py -B -m canonical_registry.stage_d.chebi_full.reader
& $Py -B -m canonical_registry.stage_d.inci_coverage_evidence_acquisition.chebi_candidates
```

The validator writes a local registry pointer using paths derived from this checkout if no pointer exists. The benchmark creates fresh disposable capabilities, uses the restored pinned source indexes, and writes its own desktop-local config. Historical manifests keep their original path strings and provenance. They are audit artifacts.

## 4. Run validation and the optional benchmark

```powershell
& $Py -B -X utf8 -m migration.desktop_handover.validate --recovery --output "$Handover\DESKTOP_VALIDATION.json"
& $Py -B -X utf8 -m migration.desktop_handover.benchmark --output "$Handover\DESKTOP_BENCHMARK.json"
```

Use `--include-recommended` with validation to require every recommended checksum too. Validation checks the Git commit, ontology and policy bytes, pinned dependencies, 562 starting Substances, 30,360 CosIng registrations, SQLite integrity, native InChI, the enhanced parser, local ChEBI correspondence, the E1 supervisor and the recovery cases. Run the benchmark only after restoring its three optional inputs. Compare it with the private laptop result using the same 150 inputs and a fresh disposable fixture per run. Record both measured times and decision digests.

For a portable regression subset, use the previously validated public source tests shown below. Historical suites that reference earlier frozen data may require the matching original experiment artifacts.

```powershell
$TestTemp = Join-Path $ProjectRoot "$Handover\frozen\pytest-$([guid]::NewGuid())"
& $Py -B -X utf8 -m pytest -q --basetemp $TestTemp migration/desktop_handover/test_portability.py canonical_registry/stage_d/tests/test_reliability_instrumentation.py canonical_registry/stage_d/inci_coverage_evidence_acquisition/test_correspondence.py
```

Preparation stops after validation. Stage E2 requires separate execution authorization.
