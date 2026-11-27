"""Necessary constitution filtering, with explicit fallback for uncertain records."""
from contextlib import closing
from dataclasses import asdict
import sqlite3
from comparison_session import qualify_candidate
from registry_candidate_retriever import connectivity
from derived_index import DerivedIndex


ANCESTRY = {"CANDIDATE_INDEPENDENCE_UNESTABLISHED", "CANDIDATE_DERIVED_FROM_INCOMING_SOURCE"}


def safe_candidate(entry):
    if entry["issues"] or not entry["descriptor"]:
        return False
    result = qualify_candidate(entry["candidate"], {"source_lineage_roots": [], "source_identity_references": []})
    return not result["identity_evidence_conflicted"] and not (set(result["obligations"]) - ANCESTRY)


class ConstitutionIndex:
    def __init__(self, registry):
        self.registry = registry
        self.groups = {}
        self.fallback = set()
        self.safe = set()
        self.store = None
        self.cache_statistics = {"hits": 0, "misses": 0}
        # Cache failure affects performance only, never chemical completeness.
        try:
            cache = DerivedIndex() if getattr(registry, "use_derived_cache", True) else None
        except Exception:
            # SQLite corruption and inaccessible storage use uncached derivation.
            cache = None
        try:
            for sid, entry in registry.entries.items():
                facts = {"candidate": asdict(entry["candidate"]), "issues": entry["issues"]}
                facts["candidate"]["provenance"].pop("registry_snapshot_sha256", None)
                try:
                    derive = lambda: {"safe": safe_candidate(entry),
                                      "key": connectivity(entry["descriptor"]["smiles"]) if entry["descriptor"] else None}
                    value = cache.get("constitution", facts, derive) if cache else derive()
                    if value["safe"] and value["key"] is not None:
                        self.safe.add(sid)
                        self.groups.setdefault(value["key"], set()).add(sid)
                    else:
                        self.fallback.add(sid)
                except Exception:
                    self.fallback.add(sid)
            if cache:
                self.cache_statistics = {"hits": cache.hits, "misses": cache.misses}
                roster = [(cache.version, registry.sha256, sid, signature)
                          for signature, ids in self.groups.items() for sid in sorted(ids)]
                roster.extend((cache.version, registry.sha256, sid, None) for sid in sorted(self.fallback))
                current=cache.db.execute("SELECT engine,snapshot,substance_id,signature FROM chemical_candidate_key WHERE engine=? AND snapshot=? ORDER BY substance_id",
                                         (cache.version,registry.sha256)).fetchall()
                if current!=sorted(roster,key=lambda row:row[2]):
                    cache.db.execute("DELETE FROM chemical_candidate_key WHERE engine=? AND snapshot=?",
                                     (cache.version, registry.sha256))
                    cache.db.executemany("INSERT INTO chemical_candidate_key VALUES(?,?,?,?)", roster)
                # These rosters are advisory. Keep two recent inventories per
                # engine rather than an unbounded N-by-snapshot history. An
                # older reader still owns its live partition and safely falls
                # back to it when its sidecar roster is absent or disagrees.
                cache.db.execute("""DELETE FROM chemical_candidate_key WHERE engine=? AND snapshot NOT IN
                    (SELECT snapshot FROM chemical_candidate_key WHERE engine=?
                     GROUP BY snapshot ORDER BY max(rowid) DESC LIMIT 2)""",(cache.version,cache.version))
                self.store = (cache.path, cache.version)
        except Exception:
            self.groups = {}
            self.safe = set()
            self.fallback = set(registry.entries)
            self.store = None
        finally:
            if cache:
                try:
                    cache.close()
                except Exception:
                    pass

    def candidates(self, source):
        self.registry.assert_unchanged()
        if (source["state"] != "SUFFICIENTLY_SPECIFIED_SOURCE_IDENTITY" or not source["binding_valid"]
                or source["obligations"] or source["source_conflicts"] or not source["graph_view"]):
            return set(self.registry.entries), set(), "SOURCE_REQUIRES_EXHAUSTIVE_FALLBACK"
        try:
            key = connectivity(source["graph_view"])
            assertions = [c.dimension_assertions["constitution"] for c in source["claims"]
                          if "constitution" in c.dimension_assertions]
            # An exact source constitution assertion must itself carry the key.
            # Other dimensions can only narrow this candidate universe.
            if not assertions or any(
                    a["state"] != "EXACT" or not a["structures"] or
                    any(connectivity(graph) != key for graph in a["structures"]) for a in assertions):
                return set(self.registry.entries), set(), "CONSTITUTION_SCOPE_REQUIRES_EXHAUSTIVE_FALLBACK"
            retained = self.groups.get(key, set()) | self.fallback
            if self.store:
                path, version = self.store
                try:
                    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
                        rows = db.execute("""SELECT substance_id FROM chemical_candidate_key
                            WHERE engine=? AND snapshot=? AND signature=?
                            UNION SELECT substance_id FROM chemical_candidate_key
                            WHERE engine=? AND snapshot=? AND signature IS NULL""",
                            (version, self.registry.sha256, key, version, self.registry.sha256)).fetchall()
                    selected = {row[0] for row in rows}
                    # A sidecar inventory is advisory unless it agrees with
                    # the partition derived from this exact live snapshot.
                    if selected == retained:
                        retained = selected
                except (OSError, sqlite3.Error):
                    pass
            excluded = self.safe - retained
            return retained, excluded, "VALIDATED_CONSTITUTION_NECESSARY_CONDITION"
        except Exception:
            return set(self.registry.entries), set(), "SIGNATURE_REQUIRES_EXHAUSTIVE_FALLBACK"
