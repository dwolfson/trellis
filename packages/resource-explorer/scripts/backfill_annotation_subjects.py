"""Give RE's annotations that have no annotationSubject the subject RE gives a new one ("item @ run"), once, in place.

**Run this first.** On an Egeria with odpi/egeria #9500, run it (a dry run, then `--apply`) BEFORE any Resource
Explorer that sends annotationSubject publishes to that Egeria: a scheduled survey, a person's publish, or an outbox
drain. A new annotation with a subject adopts one older annotation without a subject and merges over it, so every
publish before this has run overwrites older findings. The safe order is to run this script from the new code while
the running Resource Explorer is still the old one, then update the running one.

odpi/egeria #9500 (b66fa79c) reuses annotations. When a new annotation has a subject and nothing matches it exactly,
Egeria adopts the oldest annotation of the same type and annotationType on the same element that has NO subject, and
merges the new finding over it (AnnotationHandler.addAnnotationToReport, lines 562-574). RE sends a subject on every
annotation now (annotation_props.SUBJECT_RULES), but everything it published before has none. So on a resource with
history, each new annotation would overwrite one older finding. Once each older annotation has a subject of its own,
nothing new matches it and it is left alone. The project owner said yes to this step (2026-12-08).

**The subject written is the one RE gives a new annotation:** "item @ run", taken from its own qualifiedName
(annotation_props.subject_from_qualified_name). Within one survey run the item is unique, and the run is in the
subject, so no two annotations of one resource get the same subject and none becomes a match for another.

**Which annotations:** every annotation Egeria finds by the qualifiedName prefix `Annotation::` whose name is one
of RE's. Egeria's own surveys use the same prefix ("Annotation::<type>::<element name>::<guid>",
web/static/next/stages/native-report.js), so a name counts as RE's only when it has RE's shape: the survey time as
one of the two segments after the resource (`Annotation::{slug}::{time}::...`,
`Annotation::PostgreSQL::{slug}::{time}::...`, `Annotation::FileSystem::{slug}::[class_match::]{time}::...`). One
that already has a subject is never changed. A resource in a private investigation is reported, not written (only
its owner writes there; a lookup that fails counts as private).

**The write** is DataDiscovery's `update_annotation` with an `UpdateElementRequestBody` (`mergeUpdate: true`) whose
properties are the element's own properties class with `annotationSubject` and every number the element holds,
carried as read: Egeria's merge has written a number left out of the body as 0 (scripts/
backfill_classification_annotations.py). Egeria's update is a plain property update; it does no reuse matching
(AnnotationHandler.updateAnnotation, lines 1034-1048). Nothing is created or deleted. Each element is read back: a
write counts only when the read-back shows the subject and the same numbers.

**An Egeria without #9500** refuses the property (OPEN-METADATA-400-028). The first refusal with that id stops the
batch, whichever property it names: without #9500 there is nothing to protect, and with it the refusal is something
else that needs reading before anything more is written.

**Egeria's own annotations are never written**, but the dry run counts the ones at risk: RE publishes some results
under Egeria's own folder- and file-survey names (SHARED_WITH_EGERIA), with the same types. An Egeria survey from
before #9500 wrote those without a subject (a #9500 survey sets one, the path name), so a new RE finding of the same
type and name on the same element would adopt one. They are listed as `egeria_native_at_risk`.

Idempotent: an annotation that has a subject is skipped, so a re-run after a partial apply continues. One failure
does not stop the batch (apart from the refusal above); failures are listed and the exit code is 1. Every planned
write and its outcome is appended to a JSONL log (`--log`, default under ~/.re-gate/).

Usage (dry run is the default; nothing is written without --apply):
    uv run --all-packages --extra dev python packages/resource-explorer/scripts/backfill_annotation_subjects.py
    uv run --all-packages --extra dev python packages/resource-explorer/scripts/backfill_annotation_subjects.py --apply --limit 3
    uv run --all-packages --extra dev python packages/resource-explorer/scripts/backfill_annotation_subjects.py --apply
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from resource_explorer.surveyors.annotation_props import (
    ANNOTATION_SUBJECT_KEY,
    EGERIA_PROPERTIES_CLASSES,
    UNDECLARED_PROPERTY_MESSAGE_ID,
    subject_from_qualified_name,
)

RE_PREFIX = "Annotation::"
#: Egeria type name (the AnnotationType value) -> the properties class RE writes it with.
PROPERTIES_CLASS_OF_TYPE = {atype.value: cls for atype, cls in EGERIA_PROPERTIES_CLASSES.items()}

# Outcomes. Only STAMP writes.
STAMP = "stamp"
HAS_SUBJECT = "has_subject"               # already has a subject: never changed
UNKNOWN_TYPE = "unknown_type"             # a type RE does not publish: reported, not written
PRIVATE_OWNER = "private_owner"           # in a private investigation: only its owner writes there
REPORTED = (UNKNOWN_TYPE, PRIVATE_OWNER)

#: Egeria's own survey annotationTypes (SurveyFolderAnnotationType, SurveyFileAnnotationType at odpi/egeria b66fa79c)
#: that RE also publishes under the same name: surveyors/file_type_profile.py (repositories), filesystem/
#: folder_survey_annotations.py and the content fingerprint (filesystem/egeria_filesystem_surveyor.py). "Derive Schema
#: From Data" is only read from Egeria's own CSV survey (filesystem/file_profiles.py), never published, so it is not here.
SHARED_WITH_EGERIA = frozenset({
    "Capture File Counts", "Profile File Extensions", "Profile File Types", "Profile Asset Types",
    "Profile File Names to External Log", "Profile Deployed Implementation Types", "Missing File Reference Data",
    "Inaccessible files", "Content Fingerprint",
})


@dataclass
class Element:
    guid: str
    qualified_name: str
    type_name: str
    subject: str
    numbers: dict           # every number the element holds, carried as read
    entities: list          # [(entity_type, slug)] the name's resource could be


@dataclass
class PlanItem:
    element: Element
    outcome: str
    reason: str = ""
    body: dict | None = None


# ── which names are RE's ─────────────────────────────────────────────────────

def _is_time(segment: str) -> bool:
    try:
        datetime.fromisoformat(segment)
    except ValueError:
        return False
    return "T" in segment


def re_entities(qualified_name: str) -> list[tuple[str, str]]:
    """The (entity_type, slug) an RE annotation name belongs to, [] when the name is not RE's.

    `Annotation::PostgreSQL::{slug}::{time}::...` is a database, `Annotation::FileSystem::{slug}::...` a file system,
    `Annotation::{slug}::{time}::...` a repository or an open-data resource (the name does not say which). The survey
    time must be one of the two segments after the slug: Egeria's own names end in the element's name and a GUID."""
    parts = qualified_name.split("::")
    if len(parts) < 4 or parts[0] != "Annotation":
        return []
    if parts[1] in ("PostgreSQL", "FileSystem"):
        slug, rest = parts[2], parts[3:]
        entities = [("database" if parts[1] == "PostgreSQL" else "filesystem", slug)]
    else:
        slug, rest = parts[1], parts[2:]
        entities = [("repo", slug), ("open_data", slug)]
    if not slug or not any(_is_time(s) for s in rest[:2]):
        return []
    return entities


def element_from(raw) -> Element | None:
    """An RE annotation from one raw element, or None for anything else."""
    if not isinstance(raw, dict):
        return None
    header = raw.get("elementHeader") or {}
    props = raw.get("properties") or {}
    qn = props.get("qualifiedName") or ""
    entities = re_entities(qn)
    if not entities or not header.get("guid"):
        return None
    numbers = {k: v for k, v in props.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    return Element(guid=header["guid"], qualified_name=qn, type_name=((header.get("type") or {}).get("typeName")) or "",
                   subject=props.get(ANNOTATION_SUBJECT_KEY) or "", numbers=numbers, entities=entities)


def native_at_risk(raw) -> dict | None:
    """One of Egeria's own annotations that a new RE finding could adopt: not in RE's shape, no subject, and an
    annotationType RE also publishes. None for anything else."""
    if not isinstance(raw, dict):
        return None
    header = raw.get("elementHeader") or {}
    props = raw.get("properties") or {}
    qn = props.get("qualifiedName") or ""
    if (not header.get("guid") or re_entities(qn) or props.get(ANNOTATION_SUBJECT_KEY)
            or props.get("annotationType") not in SHARED_WITH_EGERIA):
        return None
    return {"guid": header["guid"], "qualifiedName": qn, "annotationType": props.get("annotationType"),
            "type": ((header.get("type") or {}).get("typeName")) or ""}


# ── reading Egeria ───────────────────────────────────────────────────────────

def _enumerate_once(discovery, page_size: int, native: dict | None = None) -> dict[str, Element]:
    """One full unordered pass over the annotation search (no sequencing_order: see the classification backfill).
    Raises when a page cannot be read."""
    found: dict[str, Element] = {}
    seen: set[str] = set()
    start = 0
    while True:
        page = discovery.find_annotations(search_string=RE_PREFIX, starts_with=True, ignore_case=False,
                                          start_from=start, page_size=page_size, output_format="JSON",
                                          graph_query_depth=0)
        if not isinstance(page, list):
            if start == 0 and not (isinstance(page, str) and "no elements" in page.lower()):
                raise RuntimeError(f"Egeria's annotation search did not answer with a list: {str(page)[:200]}")
            break
        guids = {((raw.get("elementHeader") or {}).get("guid") or "") for raw in page if isinstance(raw, dict)}
        if len(page) >= page_size and not (guids - seen):
            raise RuntimeError(f"Egeria's annotation search returned a full page at offset {start} with no new "
                               "element: the paging is not advancing, so the enumeration cannot be trusted")
        seen |= guids
        for raw in page:
            el = element_from(raw)
            if el is not None:
                found[el.guid] = el
            elif native is not None and (risk := native_at_risk(raw)) is not None:
                native[risk["guid"]] = risk
        if len(page) < page_size:
            break
        start += page_size
    return found


def enumerate_annotations(discovery, page_size: int = 200, warn=None, native: dict | None = None) -> list[Element]:
    """Every RE annotation in Egeria: two full passes, the union of both (unordered paging is not guaranteed
    stable). Raises when a page cannot be read: a partial enumeration must not pass for a complete one. `native`,
    when given, collects Egeria's own annotations at risk (native_at_risk), by GUID."""
    first = _enumerate_once(discovery, page_size, native)
    second = _enumerate_once(discovery, page_size, native)
    if set(first) != set(second) and warn is not None:
        warn(f"WARNING: the two enumeration passes disagree: pass 1 found {len(first)}, pass 2 found "
             f"{len(second)}; using the union ({len(set(first) | set(second))})")
    return sorted({**first, **second}.values(), key=lambda e: e.qualified_name)


def read_element(discovery, guid: str) -> Element | None:
    return element_from(discovery.get_annotation_by_guid(guid, output_format="JSON", graph_query_depth=0))


# ── the plan ─────────────────────────────────────────────────────────────────

def update_body(element: Element) -> dict:
    """The exact body sent: the subject, and every number the element holds so none is reset."""
    props = {"class": PROPERTIES_CLASS_OF_TYPE[element.type_name], **element.numbers,
             ANNOTATION_SUBJECT_KEY: subject_from_qualified_name(element.qualified_name)}
    return {"class": "UpdateElementRequestBody", "mergeUpdate": True, "properties": props}


def plan_one(element: Element, owner_of=None) -> PlanItem:
    if element.subject:
        return PlanItem(element, HAS_SUBJECT)
    if element.type_name not in PROPERTIES_CLASS_OF_TYPE:
        return PlanItem(element, UNKNOWN_TYPE, reason=f"type {element.type_name!r} is not one RE publishes")
    if owner_of is not None:
        for entity_type, slug in element.entities:
            try:
                owner = owner_of(entity_type, slug)
            except Exception as exc:  # noqa: BLE001 -- cannot tell is not "not private"
                return PlanItem(element, PRIVATE_OWNER,
                                reason=f"private owner of {entity_type}/{slug} could not be read: {exc}")
            if owner:
                return PlanItem(element, PRIVATE_OWNER, reason=f"{entity_type}/{slug} is in a private investigation")
    return PlanItem(element, STAMP, body=update_body(element))


def make_plan(elements: list[Element], owner_of=None) -> list[PlanItem]:
    return [plan_one(e, owner_of) for e in elements]


# ── the write ────────────────────────────────────────────────────────────────

class NoSubjectOnThisEgeria(RuntimeError):
    """This Egeria refused annotationSubject: it has no #9500, so it reuses nothing and needs no subjects."""


def _refused_the_subject(exc: BaseException) -> bool:
    from resource_explorer.egeria_absence import egeria_error_detail

    return UNDECLARED_PROPERTY_MESSAGE_ID in f"{egeria_error_detail(exc)} {exc}"


def apply_plan(discovery, plan: list[PlanItem], log, limit: int | None = None) -> tuple[int, list[tuple[PlanItem, str]]]:
    """Write every STAMP item (the first `limit` of them, for a canary); returns (written, failures). One failure
    never stops the batch; a refusal of the property itself raises NoSubjectOnThisEgeria."""
    written, failures = 0, []
    stamps = [i for i in plan if i.outcome == STAMP]
    for item in stamps[:limit] if limit is not None else stamps:
        el = item.element
        entry = {"guid": el.guid, "qualifiedName": el.qualified_name, "type": el.type_name}
        try:
            # Read again just before the write: the numbers carried must be what the element holds now, and a
            # subject set since the plan was made is left alone.
            fresh = read_element(discovery, el.guid)
            if fresh is None:
                raise RuntimeError("no RE annotation at this guid just before the write")
            if fresh.subject:
                log({**entry, "outcome": "skipped", "reason": f"has a subject now: {fresh.subject!r}"})
                continue
            try:
                discovery.update_annotation(el.guid, update_body(fresh))
            except Exception as exc:
                if _refused_the_subject(exc):
                    log({**entry, "outcome": "refused", "error": str(exc)[:500]})
                    raise NoSubjectOnThisEgeria(str(exc)[:500]) from exc
                raise
            back = read_element(discovery, el.guid)
            if back is None:
                raise RuntimeError("read-back found no RE annotation at this guid")
            wrong = {k: back.numbers.get(k) for k in fresh.numbers if back.numbers.get(k) != fresh.numbers[k]}
            if back.subject != subject_from_qualified_name(el.qualified_name):
                wrong[ANNOTATION_SUBJECT_KEY] = back.subject
            if wrong:
                raise RuntimeError(f"read-back differs from the plan: {wrong}")
        except NoSubjectOnThisEgeria:
            raise
        except Exception as exc:  # noqa: BLE001 -- one failure is recorded and the batch goes on
            words = f"{type(exc).__name__}: {str(exc)[:500]}"
            failures.append((item, words))
            log({**entry, "outcome": "failed", "error": words})
            continue
        written += 1
        log({**entry, "outcome": "written", "subject": back.subject})
    return written, failures


# ── reporting ────────────────────────────────────────────────────────────────

def print_report(plan: list[PlanItem], out=print, samples: int = 5, native: list[dict] | None = None) -> None:
    out(f"=== RE annotations in Egeria (qualifiedName prefix {RE_PREFIX}, RE's shape): {len(plan)} ===")
    out("\nby outcome:")
    for k, n in sorted(Counter(i.outcome for i in plan).items(), key=lambda kv: (-kv[1], kv[0])):
        out(f"  {n:6d}  {k}")
    out("\nto stamp, by type:")
    for k, n in sorted(Counter(i.element.type_name for i in plan if i.outcome == STAMP).items()):
        out(f"  {n:6d}  {k}")
    stamps = [i for i in plan if i.outcome == STAMP]
    out(f"\nsamples ({min(samples, len(stamps))} of {len(stamps)} to stamp):")
    for i in stamps[:samples]:
        out(f"  {i.element.guid}  {i.element.qualified_name}  ->  {subject_from_qualified_name(i.element.qualified_name)}")
    reported = [i for i in plan if i.outcome in REPORTED]
    if reported:
        out(f"\nreported, not written ({len(reported)}):")
        for i in reported:
            out(f"  {i.outcome:14s} {i.element.guid}  {i.element.qualified_name}  {i.reason}")
    if native is not None:
        out(f"\negeria_native_at_risk (Egeria's own, no subject, a name RE also publishes; never written): {len(native)}")
        for k, n in sorted(Counter((r["type"], r["annotationType"]) for r in native).items()):
            out(f"  {n:6d}  {k[0]}  {k[1]!r}")


def default_log_path() -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return Path.home() / ".re-gate" / f"annotation-subject-backfill-{stamp}.jsonl"


def jsonl_logger(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)

    def log(entry: dict) -> None:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": datetime.now(UTC).isoformat(), **entry}, sort_keys=True) + "\n")
    return log


def run(discovery, registry, *, apply: bool, log_path: Path, out=print, page_size: int = 200,
        limit: int | None = None) -> int:
    """Enumerate, plan, report, and (with apply) write. Returns the exit code."""
    from resource_explorer.private_publish import resolve_private_owner

    native: dict[str, dict] = {}
    elements = enumerate_annotations(discovery, page_size=page_size, warn=out, native=native)
    plan = make_plan(elements, owner_of=lambda et, slug: resolve_private_owner(registry, et, slug))
    out("APPLY" if apply else "DRY RUN (nothing is written; --apply to write)")
    print_report(plan, out=out, native=sorted(native.values(), key=lambda r: r["qualifiedName"]))
    log = jsonl_logger(log_path)
    mode = "apply" if apply else "dry-run"
    for r in native.values():
        log({"mode": mode, **r, "outcome": "egeria_native_at_risk"})
    for i in plan:
        if i.outcome != STAMP or not apply:
            log({"mode": mode, "guid": i.element.guid, "qualifiedName": i.element.qualified_name,
                 "outcome": "planned" if i.outcome == STAMP else i.outcome, "reason": i.reason, "body": i.body})
    if not apply:
        if limit is not None:
            out(f"--limit {limit} is ignored in a dry run: the whole plan is shown")
        out(f"\nlog: {log_path}")
        return 0
    try:
        written, failures = apply_plan(discovery, plan, lambda e: log({"mode": "apply", **e}), limit=limit)
    except NoSubjectOnThisEgeria as exc:
        out(f"\nSTOPPED: this Egeria refused a property it does not declare ({UNDECLARED_PROPERTY_MESSAGE_ID}). "
            f"Most likely annotationSubject, so it has no odpi/egeria #9500 and reuses no annotations. Nothing more "
            f"is written. ({exc})")
        out(f"log: {log_path}")
        return 1
    out(f"\nwritten (read back and verified): {written}   failed: {len(failures)}")
    for item, words in failures:
        out(f"  FAILED {item.element.guid}  {item.element.qualified_name}  {words}")
    out(f"log: {log_path}")
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="Write the subjects (default: dry run).")
    parser.add_argument("--log", type=Path, default=None, help="JSONL audit log (default: ~/.re-gate/…jsonl).")
    parser.add_argument("--page-size", type=int, default=200)
    parser.add_argument("--limit", type=int, default=None,
                        help="With --apply, write only the first N (a canary); a re-run continues.")
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 0:
        parser.error("--limit must be 0 or more")
    if args.page_size < 1:
        parser.error("--page-size must be 1 or more")

    from pyegeria import DataDiscovery

    from resource_explorer.egeria_clients import Daemon, DaemonReason, acting_as, egeria_client
    from resource_explorer.registry import ProjectRegistry

    with acting_as(Daemon(DaemonReason.RESYNC)) as identity:
        discovery = egeria_client(identity, purpose="annotation subject backfill").of(DataDiscovery)
        return run(discovery, ProjectRegistry(), apply=args.apply, log_path=args.log or default_log_path(),
                   page_size=args.page_size, limit=args.limit)


if __name__ == "__main__":
    sys.exit(main())
