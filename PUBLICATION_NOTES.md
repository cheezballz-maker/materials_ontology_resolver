# Publication contents

This repository contains the resolver source, tests, contracts, reports, operational association schemas and bundled OPSIN source. Third-party OPSIN licensing remains in its source directories. No project-wide license is assigned by this publication.

API keys, local environment files, registry/candidate databases, source workbooks, provider response caches, generated evaluation outputs and build binaries stay outside Git. Reports describe the original local experiments; some contain historical absolute paths and refer to local assets that are not distributed here. Frozen integrity manifests refer to that original workspace, rather than this source-only checkout. Full historical replay needs those original assets and paths; it is not claimed to work from a fresh checkout alone.

The published resolver contains the Stage D and Stage E1 source, the operational safety tests and the desktop validation and benchmark tools. Stage E1 preserved the existing admission and matching policy. Data and binaries must be restored from the private handover inventory. [Stage E1 report](canonical_registry/STAGE_E1_FINAL_OPERATIONAL_HARDENING_REPORT.md) · [Desktop setup](migration/desktop_handover/DESKTOP_SETUP.md)

The validated Materials Ontology v0.8.0 byte copy and molecular identity framework are in `ontology/`. Setup creates desktop-local paths and disposable permissions for validation. The private OPSIN fork bundle preserves the exact source commit alongside the transferred JAR. The upstream repository is independent of this publication.
