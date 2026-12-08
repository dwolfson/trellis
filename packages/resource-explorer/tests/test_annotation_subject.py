"""Every annotation RE publishes carries an annotationSubject, so Egeria #9500's reuse never merges two findings.

odpi/egeria #9500 (b66fa79c) reuses an annotation that describes the same element with the same type, annotationType
and annotationSubject, merging the new properties over it and deleting other matches (AnnotationHandler.java,
`annotationMatches` lines 838-858, `addAnnotationToReport` lines 540-675). RE sent no subject, so on a test platform
four data-class matches (two columns in each of two files) were held as two annotations, and a second survey wrote
into the first survey's annotations instead of having its own. `EgeriaReuse` below is that matching rule, so these
tests show what Egeria holds, not only what RE sends.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from resource_explorer import egeria_outbox
from resource_explorer.surveyors.annotation_props import (
    ANNOTATION_SUBJECT_KEY,
    SUBJECT_PER_REPORT,
    SUBJECT_RULES,
    build_annotation_body,
    build_annotation_props,
    create_annotation_in_egeria,
    ensure_annotation_subject,
    publish_annotations,
)
from resource_explorer.surveyors.survey_report import (
    AnnotationType,
    DataClassAnnotation,
    ResourceMeasureAnnotation,
    annotation_qualified_name,
)


class EgeriaReuse:
    """A Data Discovery fake that keeps annotations the way Egeria #9500 does: one per (described element, type,
    annotationType, annotationSubject), later creates merged into it. Subject-less adoption is left out: RE's own
    annotations always carry a subject after this change."""

    def __init__(self, *, takes_subject: bool = True):
        self.held: dict[tuple, dict] = {}
        self.calls: list[dict] = []
        self.takes_subject = takes_subject

    def create_annotation(self, body, described_element_guid=None):
        self.calls.append(body)
        props = dict(body["properties"])
        if not self.takes_subject and ANNOTATION_SUBJECT_KEY in props:
            raise RuntimeError("OPEN-METADATA-400-028 The properties for DataClassAnnotationProperties contain "
                               "unrecognized property names")
        key = (described_element_guid or body.get("parentGUID"), props["class"], props.get("annotationType"),
               props.get(ANNOTATION_SUBJECT_KEY))
        if key in self.held:
            self.held[key]["properties"].update(props)
            return self.held[key]["guid"]
        guid = f"g{len(self.held) + 1}"
        self.held[key] = {"guid": guid, "properties": props}
        return guid


def _column_match(file: str, column: str) -> DataClassAnnotation:
    return DataClassAnnotation(summary=f"{file} {column}: Email Address", analysis_step="data_class_match",
                               check_name="data_class", item_key=f"{file} › {column}",
                               candidate_data_class_names=["Email Address"])


def _publish(egeria: EgeriaReuse, prefix: str, annotations: list) -> list:
    return publish_annotations(egeria, lambda qn: "", annotations, "report-1", prefix)


# ── the rule table ──────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("atype", list(AnnotationType), ids=lambda t: t.name)
def test_every_annotation_type_has_a_subject_rule(atype):
    """A new AnnotationType fails here until someone decides whether its findings may be merged."""
    assert atype in SUBJECT_RULES, f"{atype.name} has no annotation subject rule in SUBJECT_RULES"


def test_every_rule_keeps_findings_per_survey():
    assert set(SUBJECT_RULES.values()) == {SUBJECT_PER_REPORT}


def test_the_subject_is_the_annotations_own_qualified_name():
    ann = _column_match("trial-contacts.csv", "email")
    qn = annotation_qualified_name("RE::fs::trial::2026-12-08T03:14:26", 0, ann)
    assert build_annotation_props(ann, qn)[ANNOTATION_SUBJECT_KEY] == qn


def test_two_columns_of_one_file_get_different_subjects():
    a, b = _column_match("f.csv", "email"), _column_match("f.csv", "backup_email")
    prefix = "RE::fs::trial::run1"
    sa = build_annotation_props(a, annotation_qualified_name(prefix, 0, a))[ANNOTATION_SUBJECT_KEY]
    sb = build_annotation_props(b, annotation_qualified_name(prefix, 1, b))[ANNOTATION_SUBJECT_KEY]
    assert sa != sb


def test_the_same_finding_in_two_surveys_gets_different_subjects():
    ann = _column_match("f.csv", "email")
    s1 = build_annotation_props(ann, annotation_qualified_name("RE::fs::trial::run1", 0, ann))[ANNOTATION_SUBJECT_KEY]
    s2 = build_annotation_props(ann, annotation_qualified_name("RE::fs::trial::run2", 0, ann))[ANNOTATION_SUBJECT_KEY]
    assert s1 != s2


# ── what Egeria #9500 holds ─────────────────────────────────────────────────────────────────────────────────────

def test_four_column_matches_are_four_annotations_in_egeria():
    """The test platform's case: email and backup_email in each of two files. Without a subject Egeria held 2."""
    egeria = EgeriaReuse()
    anns = [_column_match(f, c) for f in ("contacts.csv", "suppliers.csv") for c in ("email", "backup_email")]
    guids = _publish(egeria, "RE::fs::trial::run1", anns)
    assert len(egeria.held) == 4
    assert len(set(guids)) == 4 and None not in guids
    summaries = sorted(h["properties"]["summary"] for h in egeria.held.values())
    assert summaries == sorted(a.summary for a in anns)  # no finding overwritten by another


def test_without_a_subject_the_same_four_would_be_two():
    """The fake is the rule: with the subject taken out, it merges as the test platform did."""
    egeria = EgeriaReuse()
    anns = [_column_match(f, c) for f in ("contacts.csv", "suppliers.csv") for c in ("email", "backup_email")]
    for i, ann in enumerate(anns):
        body = build_annotation_body(ann, annotation_qualified_name("RE::fs::trial::run1", i, ann), "report-1")
        body["properties"].pop(ANNOTATION_SUBJECT_KEY)
        body["parentGUID"] = f"file-{i // 2}"  # each file is the element its two columns' findings describe
        egeria.create_annotation(body)
    assert len(egeria.held) == 2


def test_a_second_survey_gets_annotations_of_its_own():
    egeria = EgeriaReuse()
    walk = [ResourceMeasureAnnotation(summary=f"m{i}", analysis_step="walk", check_name=f"m{i}") for i in range(6)]
    first = _publish(egeria, "RE::fs::trial::run1", walk)
    second = _publish(egeria, "RE::fs::trial::run2", walk)
    assert len(egeria.held) == 12
    assert not set(first) & set(second)


def test_a_replay_of_the_same_publish_reuses_what_it_wrote():
    egeria = EgeriaReuse()
    anns = [_column_match("f.csv", "email")]
    assert _publish(egeria, "RE::fs::trial::run1", anns) == _publish(egeria, "RE::fs::trial::run1", anns)
    assert len(egeria.held) == 1


# ── counting what Egeria holds ──────────────────────────────────────────────────────────────────────────────────

def test_a_guid_returned_twice_in_one_publish_is_counted_once(caplog):
    """Egeria answers a reused annotation with its GUID, so counting the creates that answered over-counts."""
    discovery = SimpleNamespace(create_annotation=lambda body: "same-guid")
    anns = [_column_match("f.csv", "email"), _column_match("f.csv", "backup_email")]
    guids = publish_annotations(discovery, lambda qn: "", anns, "report-1", "RE::fs::trial::run1")
    assert guids == ["same-guid", None]
    assert "merged by Egeria" in caplog.text


# ── an Egeria without #9500 ─────────────────────────────────────────────────────────────────────────────────────

def test_an_egeria_without_the_subject_takes_the_annotation_without_it(caplog):
    egeria = EgeriaReuse(takes_subject=False)
    ann = _column_match("f.csv", "email")
    body = build_annotation_body(ann, annotation_qualified_name("RE::fs::trial::run1", 0, ann), "report-1")
    assert create_annotation_in_egeria(egeria, body) == "g1"
    assert [ANNOTATION_SUBJECT_KEY in c["properties"] for c in egeria.calls] == [True, False]
    assert ANNOTATION_SUBJECT_KEY in body["properties"]  # the caller's body is not changed
    assert "refused annotationSubject" in caplog.text


def test_any_other_refusal_is_raised_and_not_resent():
    calls = []

    def refuse(body):
        calls.append(body)
        raise RuntimeError("OPEN-METADATA-400-001 something else")

    ann = _column_match("f.csv", "email")
    body = build_annotation_body(ann, annotation_qualified_name("p", 0, ann), "report-1")
    with pytest.raises(RuntimeError, match="400-001"):
        create_annotation_in_egeria(SimpleNamespace(create_annotation=refuse), body)
    assert len(calls) == 1


def test_a_second_undeclared_property_refusal_is_raised():
    calls = []

    def refuse(body):
        calls.append(body)
        raise RuntimeError("OPEN-METADATA-400-028 unrecognized property names")

    ann = _column_match("f.csv", "email")
    body = build_annotation_body(ann, annotation_qualified_name("p", 0, ann), "report-1")
    with pytest.raises(RuntimeError, match="400-028"):
        create_annotation_in_egeria(SimpleNamespace(create_annotation=refuse), body)
    assert len(calls) == 2


# ── the outbox ──────────────────────────────────────────────────────────────────────────────────────────────────

def _old_queued_body() -> dict:
    """A body enqueued before annotations carried a subject."""
    ann = _column_match("f.csv", "email")
    body = build_annotation_body(ann, annotation_qualified_name("RE::fs::trial::run1", 0, ann), "report-1")
    body["properties"].pop(ANNOTATION_SUBJECT_KEY)
    return body


def test_a_body_queued_before_the_subject_gets_its_qualified_name_as_subject():
    body = _old_queued_body()
    out = ensure_annotation_subject(body)
    assert out["properties"][ANNOTATION_SUBJECT_KEY] == body["properties"]["qualifiedName"]
    assert ANNOTATION_SUBJECT_KEY not in body["properties"]


def test_a_body_with_a_subject_is_unchanged():
    body = {"properties": {"qualifiedName": "q", ANNOTATION_SUBJECT_KEY: "s"}}
    assert ensure_annotation_subject(body) is body
    assert ensure_annotation_subject({"x": 1}) == {"x": 1}


def test_the_drain_sends_an_old_queued_annotation_with_a_subject():
    egeria = EgeriaReuse()
    clients = SimpleNamespace(require=lambda name: egeria)
    body = _old_queued_body()
    egeria_outbox._create_annotation(clients, body)
    assert egeria.calls[0]["properties"][ANNOTATION_SUBJECT_KEY] == body["properties"]["qualifiedName"]


def test_the_contributors_refresh_does_not_send_the_subject():
    """The subject never changes after the create; an update without it still works on an Egeria without #9500."""
    updates = []
    discovery = SimpleNamespace(
        get_annotation_by_guid=lambda guid, **kw: {"properties": {"resourceProperties": {"as_of": "old"}}},
        update_annotation=lambda guid, body: updates.append(body))
    props = {"class": "ResourceMeasureAnnotationProperties", "annotationType": "Contributors",
             "qualifiedName": "q", ANNOTATION_SUBJECT_KEY: "q", "resourceProperties": {"as_of": "new"}}
    row = {"id": 1, "qualified_name": "q", "payload_json": json.dumps({"properties": props})}
    assert egeria_outbox._refresh_adopted_annotation(SimpleNamespace(require=lambda n: discovery), "g", row)
    assert ANNOTATION_SUBJECT_KEY not in updates[0]["properties"]
