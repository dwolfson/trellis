"""scripts/backfill_annotation_subjects.py: RE's annotations from before odpi/egeria #9500 get their qualifiedName as
annotationSubject, so Egeria's adoption rule no longer merges a new finding over one of them.

The only fake is Data Discovery: a store of elements that pages a prefix search, merges an update the way Egeria's
builder has (a number left out of the body becomes 0), and, when told, refuses annotationSubject as an Egeria
without #9500 does in strict mode.
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import sys

import pytest

_spec = importlib.util.spec_from_file_location(
    "backfill_annotation_subjects",
    pathlib.Path(__file__).parent.parent / "scripts" / "backfill_annotation_subjects.py",
)
bf = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = bf      # @dataclass looks its module up
_spec.loader.exec_module(bf)

REPO_QN = "Annotation::egeria_git::2026-11-02T10:00:00+00:00::cve_scan::pkg-a"
DB_QN = "Annotation::PostgreSQL::sales::2026-11-03T09:00:00::3"
FS_QN = "Annotation::FileSystem::trial_reuse::class_match::2026-12-08T03:14:26::data_class_match::f.csv › email"
NATIVE_QN = "Annotation::ResourceMeasureAnnotation::contacts.csv::4d204baa-7a83-4067-98f9-e3ecdf534e7a"


class FakeDiscovery:
    def __init__(self, elements: dict[str, dict], *, takes_subject: bool = True):
        self.elements = elements           # guid -> {"type": ..., "properties": {...}}
        self.takes_subject = takes_subject
        self.updates: list[tuple[str, dict]] = []

    def _raw(self, guid):
        el = self.elements[guid]
        return {"elementHeader": {"guid": guid, "type": {"typeName": el["type"]}}, "properties": dict(el["properties"])}

    def find_annotations(self, search_string, starts_with, ignore_case, start_from, page_size, output_format,
                         graph_query_depth):
        hits = [self._raw(g) for g in sorted(self.elements)
                if self.elements[g]["properties"]["qualifiedName"].startswith(search_string)]
        page = hits[start_from:start_from + page_size]
        return page if page or start_from else "No elements found"

    def get_annotation_by_guid(self, guid, output_format, graph_query_depth):
        return self._raw(guid)

    def update_annotation(self, guid, body):
        self.updates.append((guid, body))
        props = body["properties"]
        if not self.takes_subject and bf.ANNOTATION_SUBJECT_KEY in props:
            raise RuntimeError("OPEN-METADATA-400-028 unrecognized property names")
        held = self.elements[guid]["properties"]
        for k, v in list(held.items()):
            if isinstance(v, int) and not isinstance(v, bool) and k not in props:
                held[k] = 0                # the builder writes every number; one not sent becomes 0
        held.update({k: v for k, v in props.items() if k != "class"})


def _el(type_name: str, qn: str, **props) -> dict:
    return {"type": type_name, "properties": {"qualifiedName": qn, "confidence": 70, "sampleSize": 40, **props}}


def _egeria(**kw) -> FakeDiscovery:
    return FakeDiscovery({
        "g-repo": _el("ClassificationAnnotation", REPO_QN),
        "g-db": _el("ResourceMeasureAnnotation", DB_QN),
        "g-fs": _el("DataClassAnnotation", FS_QN),
        "g-native": _el("ResourceMeasureAnnotation", NATIVE_QN),
        "g-done": _el("DataClassAnnotation", FS_QN + "2", annotationSubject=FS_QN + "2"),
    }, **kw)


class FakeRegistry:
    def __init__(self, private: dict | None = None, broken: bool = False):
        self.private, self.broken = private or {}, broken

    def private_owner_for_entity(self, entity_type, slug):
        if self.broken:
            raise RuntimeError("registry down")
        return self.private.get((entity_type, slug), "")


def _run(egeria, registry=None, *, apply=True, tmp_path, limit=None):
    lines: list[str] = []
    log = tmp_path / "log.jsonl"
    rc = bf.run(egeria, registry or FakeRegistry(), apply=apply, log_path=log, out=lines.append, page_size=2,
                limit=limit)
    entries = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    return rc, "\n".join(lines), entries


# ── which names are RE's ─────────────────────────────────────────────────────

@pytest.mark.parametrize("qn, entities", [
    (REPO_QN, [("repo", "egeria_git"), ("open_data", "egeria_git")]),
    (DB_QN, [("database", "sales")]),
    (FS_QN, [("filesystem", "trial_reuse")]),
    ("Annotation::FileSystem::trial_reuse::2026-12-08T03:14:26::0", [("filesystem", "trial_reuse")]),
    (NATIVE_QN, []),
    ("Annotation::x::not-a-time::0", []),
    ("SurveyReport::x::2026-12-08T03:14:26", []),
])
def test_only_names_of_res_shape_are_res(qn, entities):
    assert bf.re_entities(qn) == entities


# ── the dry run ──────────────────────────────────────────────────────────────

def test_the_dry_run_writes_nothing_and_plans_the_three_without_a_subject(tmp_path):
    egeria = _egeria()
    rc, text, entries = _run(egeria, apply=False, tmp_path=tmp_path)
    assert rc == 0 and egeria.updates == []
    planned = sorted(e["guid"] for e in entries if e["outcome"] == "planned")
    assert planned == ["g-db", "g-fs", "g-repo"]
    assert "g-native" not in text and "g-native" not in json.dumps(entries)
    assert any(e["guid"] == "g-done" and e["outcome"] == bf.HAS_SUBJECT for e in entries)


# ── the write ────────────────────────────────────────────────────────────────

def test_apply_stamps_each_with_its_own_name_and_keeps_its_numbers(tmp_path):
    egeria = _egeria()
    rc, text, _ = _run(egeria, tmp_path=tmp_path)
    assert rc == 0, text
    for guid, qn in (("g-repo", REPO_QN), ("g-db", DB_QN), ("g-fs", FS_QN)):
        held = egeria.elements[guid]["properties"]
        assert held[bf.ANNOTATION_SUBJECT_KEY] == bf.subject_from_qualified_name(qn)
        assert " @ " in held[bf.ANNOTATION_SUBJECT_KEY]
        assert held["confidence"] == 70 and held["sampleSize"] == 40
    assert bf.ANNOTATION_SUBJECT_KEY not in egeria.elements["g-native"]["properties"]
    assert egeria.elements["g-done"]["properties"][bf.ANNOTATION_SUBJECT_KEY] == FS_QN + "2"
    assert {g for g, _ in egeria.updates} == {"g-repo", "g-db", "g-fs"}
    sent = dict(egeria.updates)["g-fs"]
    assert sent["mergeUpdate"] is True and sent["properties"]["class"] == "DataClassAnnotationProperties"
    assert "written (read back and verified): 3" in text


def test_a_rerun_writes_nothing(tmp_path):
    egeria = _egeria()
    _run(egeria, tmp_path=tmp_path)
    egeria.updates.clear()
    rc, _, _ = _run(egeria, tmp_path=tmp_path)
    assert rc == 0 and egeria.updates == []


def test_limit_writes_only_the_first_n(tmp_path):
    egeria = _egeria()
    _run(egeria, tmp_path=tmp_path, limit=1)
    assert len(egeria.updates) == 1


def test_a_resource_in_a_private_investigation_is_reported_not_written(tmp_path):
    egeria = _egeria()
    _, text, _ = _run(egeria, FakeRegistry(private={("database", "sales"): "peter"}), tmp_path=tmp_path)
    assert "g-db" not in {g for g, _ in egeria.updates}
    assert bf.PRIVATE_OWNER in text


def test_a_private_owner_that_cannot_be_read_counts_as_private(tmp_path):
    egeria = _egeria()
    _run(egeria, FakeRegistry(broken=True), tmp_path=tmp_path)
    assert egeria.updates == []


def test_a_read_back_without_the_subject_is_a_failure(tmp_path):
    egeria = _egeria()
    egeria.update_annotation = lambda guid, body: egeria.updates.append((guid, body))  # takes it, keeps nothing
    rc, text, entries = _run(egeria, tmp_path=tmp_path)
    assert rc == 1 and "FAILED" in text
    assert sum(e.get("outcome") == "failed" for e in entries) == 3


def test_an_egeria_without_9500_stops_the_batch_at_the_first_refusal(tmp_path):
    egeria = _egeria(takes_subject=False)
    rc, text, _ = _run(egeria, tmp_path=tmp_path)
    assert rc == 1 and "STOPPED" in text
    assert len(egeria.updates) == 1


# ── Egeria's own annotations a new RE finding could adopt ───────────────────────────────────────────────────────

def test_the_dry_run_counts_egerias_own_annotations_at_risk_and_never_writes_them(tmp_path):
    egeria = _egeria()
    native = "Annotation::ResourceMeasureAnnotation::lab::9f1c"
    egeria.elements["g-at-risk"] = _el("ResourceMeasureAnnotation", native, annotationType="Capture File Counts")
    egeria.elements["g-own-subject"] = _el("ResourceMeasureAnnotation", native + "b", annotationType="Capture File Counts",
                                           annotationSubject="/data/lab")       # a #9500 survey sets one: safe
    egeria.elements["g-other-name"] = _el("ResourceMeasureAnnotation", native + "c", annotationType="Seal Verification")
    rc, text, entries = _run(egeria, tmp_path=tmp_path)
    assert rc == 0, text
    at_risk = [e for e in entries if e["outcome"] == "egeria_native_at_risk"]
    assert [e["guid"] for e in at_risk] == ["g-at-risk"]
    assert "egeria_native_at_risk (Egeria's own, no subject, a name RE also publishes; never written): 1" in text
    assert "ResourceMeasureAnnotation  'Capture File Counts'" in text
    assert {g for g, _ in egeria.updates} == {"g-repo", "g-db", "g-fs"}, "Egeria's own are never written"


def test_every_shared_name_is_one_re_publishes():
    """SHARED_WITH_EGERIA is written by hand: each name must still be in RE's source, as a quoted string."""
    import pathlib

    src = "\n".join(p.read_text() for p in pathlib.Path(bf.__file__).parents[1].joinpath("resource_explorer").rglob("*.py"))
    for name in bf.SHARED_WITH_EGERIA:
        assert f'"{name}"' in src, name
