"""End-to-end regression tests for session schedule exports."""

import copy
import csv
import io
import json

from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pymupdf
import pytest

from backend.scheduler.requirement_resolver import (
    resolve_requirements,
)
from backend.session.session_manager import (
    SessionManager,
    SESSION_TIMEOUT,
)
from backend.session.scheduler_bridge import schedule_session
from backend.session.export_service import export_session_schedule
from backend.transcript.transcript_validator import (
    build_academic_history,
)


FIXTURES = Path("backend/tests/fixtures")

SCHEDULE_PATH = Path(
    "backend/scheduler/results/schedule.json"
)

BRIDGE_MODULE = "backend.session.scheduler_bridge"

FORMATS = {
    "json": "application/json",
    "csv": "text/csv",
    "pdf": "application/pdf",
}


def read_fixture(filename):
    """Load an existing scheduler regression fixture."""
    return json.loads(
        (FIXTURES / filename).read_text(encoding="utf-8")
    )


def shared_schedule_bytes():
    """Capture shared scheduler output without modifying it."""
    if SCHEDULE_PATH.exists():
        return SCHEDULE_PATH.read_bytes()

    return None


@pytest.fixture
def generated_session():
    """Generate a real Z3 schedule using existing fixtures."""

    program = read_fixture(
        "update25_prerequisite_program.json"
    )

    history = read_fixture(
        "update25_prerequisite_history.json"
    )

    original_program = copy.deepcopy(program)
    original_history = copy.deepcopy(history)

    before = shared_schedule_bytes()

    manager = SessionManager()
    session_id = manager.create_session()

    manager.store_academic_history(
        session_id,
        history,
    )

    stored_history = manager.get_academic_history(
        session_id
    )

    parameters = {
        "academic_level": "undergraduate",
        "enrollment_status": "part_time",
        "program_id": program["program_id"],
    }

    def get_test_requirements(kind, program_id):
        assert kind == "program"
        assert program_id == program["program_id"]
        return program

    with (
        patch(
            "backend.scheduler.scheduler_poc.get_requirements",
            side_effect=get_test_requirements,
        ),
        patch(
            "backend.scheduler.scheduler_poc.resolve_requirements",
            side_effect=resolve_requirements,
        ),
    ):
        result = schedule_session(
            manager,
            session_id,
            **parameters,
        )

    assert result["status"] == "success"
    assert result["total_planned_credits"] == 6

    assert manager.get_schedule(session_id) == result

    assert manager.get_academic_history(
        session_id
    ) == stored_history

    assert history == original_history
    assert program == original_program
    assert shared_schedule_bytes() == before

    yield manager, session_id, result, parameters

    assert shared_schedule_bytes() == before


def test_actual_scheduler_stores_successful_schedule(
    generated_session,
):
    manager, session_id, result, _ = generated_session

    assert result["schema_version"] == "1.0"

    semesters = {
        semester["term"]: semester
        for semester in result["semesters"]
    }

    assert [
        course["code"]
        for course in semesters["Fall 2026"]["planned_courses"]
    ] == ["ARCH 107"]

    assert [
        course["code"]
        for course in semesters["Spring 2027"]["planned_courses"]
    ] == ["ARCH 108"]

    assert manager.get_schedule(session_id) == result


def test_actual_scheduler_json_export(generated_session):
    manager, session_id, schedule, _ = generated_session

    result = export_session_schedule(
        manager,
        session_id,
        "json",
    )

    assert result["filename"] == "HAWKwarts_Academic_Plan.json"
    assert result["media_type"] == "application/json"
    assert isinstance(result["content"], bytes)

    assert json.loads(result["content"]) == schedule


def test_actual_scheduler_csv_export(generated_session):
    manager, session_id, _, _ = generated_session

    result = export_session_schedule(
        manager,
        session_id,
        "csv",
    )

    assert result["filename"] == "HAWKwarts_Academic_Plan.csv"
    assert result["media_type"] == "text/csv"

    rows = list(
        csv.DictReader(
            io.StringIO(
                result["content"].decode("utf-8")
            )
        )
    )

    planned = [
        row for row in rows
        if row["Status"] == "planned"
    ]

    assert len(planned) == 2

    assert [
        (row["Semester"], row["Course Code"])
        for row in planned
    ] == [
        ("Fall 2026", "ARCH 107"),
        ("Spring 2027", "ARCH 108"),
    ]

    assert sum(
        float(row["Credits"]) for row in planned
    ) == 6


def test_actual_scheduler_pdf_export(generated_session):
    manager, session_id, _, _ = generated_session

    result = export_session_schedule(
        manager,
        session_id,
        "pdf",
    )

    assert result["filename"] == "HAWKwarts_Academic_Plan.pdf"
    assert result["media_type"] == "application/pdf"
    assert result["content"].startswith(b"%PDF")

    with pymupdf.open(
        stream=result["content"],
        filetype="pdf",
    ) as document:

        assert len(document) >= 1

        text = "\n".join(
            page.get_text() for page in document
        )

    for expected in [
        "HAWKwarts",
        "Fall 2026",
        "Spring 2027",
        "ARCH 107",
        "ARCH 108",
    ]:
        assert expected in text


@pytest.mark.parametrize("export_format", FORMATS)
def test_export_does_not_rerun_scheduler(
    generated_session,
    export_format,
):
    manager, session_id, _, _ = generated_session

    with patch(
        f"{BRIDGE_MODULE}.run_scheduler",
        side_effect=AssertionError(
            "Export must not rerun the scheduler."
        ),
    ) as mocked_scheduler:

        result = export_session_schedule(
            manager,
            session_id,
            export_format,
        )

        mocked_scheduler.assert_not_called()

    assert result["media_type"] == FORMATS[export_format]
    assert isinstance(result["content"], bytes)
    assert result["content"]


def test_history_replacement_invalidates_export(
    generated_session,
):
    manager, session_id, _, _ = generated_session

    history = manager.get_academic_history(session_id)

    manager.store_academic_history(
        session_id,
        history,
    )

    assert manager.get_schedule(session_id) is None

    with pytest.raises(ValueError, match="No generated schedule"):
        export_session_schedule(
            manager,
            session_id,
            "pdf",
        )


def test_course_correction_invalidates_export(
    generated_session,
):
    manager, _, schedule, _ = generated_session

    session_id = manager.create_session()

    history = build_academic_history([
        {
            "code": "CS 100",
            "title": "Introduction to Computer Science",
            "credits": 3.0,
            "grade": "F",
            "term": "Fall 2025",
            "level": "UG",
            "status": "institution",
        },
    ])

    manager.store_academic_history(
        session_id,
        history,
    )

    # Reuse a successful plan to isolate real correction behavior.
    manager.store_schedule(session_id, schedule)

    updated = manager.correct_session_course(
        session_id,
        collection="all_institution_records",
        index=0,
        changes={"grade": "A"},
    )

    assert updated["all_institution_records"][0]["grade"] == "A"
    assert manager.get_schedule(session_id) is None

    with pytest.raises(ValueError, match="No generated schedule"):
        export_session_schedule(
            manager,
            session_id,
            "json",
        )


def test_transfer_verification_invalidates_export(
    generated_session,
):
    manager, _, schedule, _ = generated_session

    session_id = manager.create_session()

    history = build_academic_history([
        {
            "code": "CS 100",
            "title": "Introduction to Computer Science",
            "credits": 3.0,
            "grade": "A",
            "term": "Fall 2025",
            "level": "UG",
            "status": "institution",
        },
        {
            "code": "MATH 151",
            "title": "Calculus I",
            "credits": 5.0,
            "grade": "TR",
            "term": None,
            "level": None,
            "status": "transfer",
            "equivalency_verified": False,
        },
    ])

    manager.store_academic_history(
        session_id,
        history,
    )

    manager.store_schedule(session_id, schedule)

    updated = manager.verify_session_transfer(
        session_id,
        index=0,
        verified=True,
        institutional_confirmation=True,
    )

    assert (
        updated["transfer_courses"][0]["equivalency_verified"]
        is True
    )

    assert manager.get_schedule(session_id) is None

    with pytest.raises(ValueError, match="No generated schedule"):
        export_session_schedule(
            manager,
            session_id,
            "csv",
        )


def test_failed_history_validation_preserves_export(
    generated_session,
):
    manager, session_id, schedule, _ = generated_session

    history = manager.get_academic_history(session_id)

    invalid_history = copy.deepcopy(history)

    invalid_history["validation_errors"] = [
        "Invalid academic history."
    ]

    with pytest.raises(ValueError):
        manager.store_academic_history(
            session_id,
            invalid_history,
        )

    assert manager.get_academic_history(session_id) == history
    assert manager.get_schedule(session_id) == schedule

    result = export_session_schedule(
        manager,
        session_id,
        "json",
    )

    assert json.loads(result["content"]) == schedule


@pytest.mark.parametrize(
    "status",
    [
        "unsatisfiable",
        "insufficient_electives",
        "insufficient_pathways",
        "no_schedulable_courses",
    ],
)
def test_failed_scheduling_invalidates_export(
    generated_session,
    status,
):
    manager, session_id, _, parameters = generated_session

    failure = {
        "schema_version": "1.0",
        "status": status,
        "message": "No valid schedule generated.",
        "semesters": [],
        "total_planned_credits": 0,
    }

    with patch(
        f"{BRIDGE_MODULE}.run_scheduler",
        return_value=failure,
    ):
        result = schedule_session(
            manager,
            session_id,
            **parameters,
        )

    assert result == failure
    assert manager.get_schedule(session_id) is None

    with pytest.raises(ValueError, match="No generated schedule"):
        export_session_schedule(
            manager,
            session_id,
            "pdf",
        )


def test_scheduler_exception_invalidates_export(
    generated_session,
):
    manager, session_id, _, parameters = generated_session

    with patch(
        f"{BRIDGE_MODULE}.run_scheduler",
        side_effect=RuntimeError("Simulated scheduler failure."),
    ):
        with pytest.raises(RuntimeError):
            schedule_session(
                manager,
                session_id,
                **parameters,
            )

    assert manager.get_schedule(session_id) is None

    with pytest.raises(ValueError, match="No generated schedule"):
        export_session_schedule(
            manager,
            session_id,
            "json",
        )


@pytest.mark.parametrize("export_format", FORMATS)
def test_session_exports_are_isolated(
    generated_session,
    export_format,
):
    manager, session_a, schedule, _ = generated_session

    session_b = manager.create_session()

    manager.store_academic_history(
        session_b,
        manager.get_academic_history(session_a),
    )

    second_schedule = copy.deepcopy(schedule)

    second_schedule["semesters"][0]["planned_courses"][0][
        "code"
    ] = "TEST 999"

    manager.store_schedule(
        session_b,
        second_schedule,
    )

    result_a = export_session_schedule(
        manager,
        session_a,
        export_format,
    )

    result_b = export_session_schedule(
        manager,
        session_b,
        export_format,
    )

    def extract_text(result):
        if export_format != "pdf":
            return result["content"].decode("utf-8")

        with pymupdf.open(
            stream=result["content"],
            filetype="pdf",
        ) as document:
            return "\n".join(
                page.get_text() for page in document
            )

    text_a = extract_text(result_a)
    text_b = extract_text(result_b)

    assert "ARCH 107" in text_a
    assert "TEST 999" not in text_a

    assert "TEST 999" in text_b
    assert "ARCH 107" not in text_b

    assert manager.get_schedule(session_a) == schedule
    assert manager.get_schedule(session_b) == second_schedule


def test_deleted_session_cannot_export(generated_session):
    manager, session_id, _, _ = generated_session

    manager.delete_session(session_id)

    with pytest.raises(KeyError):
        export_session_schedule(
            manager,
            session_id,
            "json",
        )


def test_expired_session_cannot_export(generated_session):
    manager, session_id, _, _ = generated_session

    manager._sessions[session_id]["last_activity"] -= (
        SESSION_TIMEOUT + timedelta(seconds=1)
    )

    with pytest.raises(KeyError):
        export_session_schedule(
            manager,
            session_id,
            "pdf",
        )


def test_missing_schedule_cannot_export():
    manager = SessionManager()
    session_id = manager.create_session()

    with pytest.raises(ValueError, match="No generated schedule"):
        export_session_schedule(
            manager,
            session_id,
            "csv",
        )


@pytest.mark.parametrize(
    "invalid_format",
    ["xlsx", "html", "", None, 123, "../../schedule"],
)
def test_invalid_export_formats_are_rejected(
    generated_session,
    invalid_format,
):
    manager, session_id, schedule, _ = generated_session

    with pytest.raises(ValueError):
        export_session_schedule(
            manager,
            session_id,
            invalid_format,
        )

    assert manager.get_schedule(session_id) == schedule


def test_returned_schedule_cannot_modify_export(
    generated_session,
):
    manager, session_id, schedule, _ = generated_session

    original = copy.deepcopy(schedule)

    schedule["semesters"].clear()

    result = export_session_schedule(
        manager,
        session_id,
        "json",
    )

    assert json.loads(result["content"]) == original


def test_all_exports_preserve_shared_scheduler_output(
    generated_session,
):
    manager, session_id, schedule, _ = generated_session

    before = shared_schedule_bytes()
    original = copy.deepcopy(schedule)

    for export_format in FORMATS:
        export_session_schedule(
            manager,
            session_id,
            export_format,
        )

    assert shared_schedule_bytes() == before
    assert manager.get_schedule(session_id) == original
    assert schedule == original
