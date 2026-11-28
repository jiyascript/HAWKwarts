import copy
import csv
import io
import json

import pytest

from backend.scheduler.schedule_export import (
    export_failure_json,
    export_schedule_csv,
)


@pytest.fixture
def sample_schedule():
    return {
        "schema_version": "1.0",
        "status": "success",
        "academic_level": "undergraduate",
        "enrollment_status": "part_time",
        "semesters": [
            {
                "term": "Fall 2026",
                "existing_courses": [],
                "planned_courses": [
                    {
                        "code": "CS 115",
                        "credits": 2,
                        "course_level": "undergraduate",
                        "status": "planned",
                    },
                ],
            },
            {
                "term": "Spring 2027",
                "existing_courses": [],
                "planned_courses": [
                    {
                        "code": "CS 116",
                        "credits": 2,
                        "course_level": "undergraduate",
                        "status": "planned",
                    },
                    {
                        "code": "CS 350",
                        "credits": 3,
                        "course_level": "undergraduate",
                        "status": "planned",
                    },
                ],
            },
        ],
        "total_planned_credits": 7,
    }


def read_csv(content):
    return list(csv.DictReader(io.StringIO(content)))


def test_csv_returns_in_memory_text(sample_schedule):
    result = export_schedule_csv(sample_schedule)

    assert isinstance(result, str)
    assert result


def test_csv_preserves_headers(sample_schedule):
    result = export_schedule_csv(sample_schedule)
    reader = csv.DictReader(io.StringIO(result))

    assert reader.fieldnames == [
        "Semester",
        "Course Code",
        "Course Title",
        "Credits",
        "Course Level",
        "Status",
    ]


def test_csv_preserves_courses(sample_schedule):
    rows = read_csv(export_schedule_csv(sample_schedule))

    assert len(rows) == 3

    assert [row["Course Code"] for row in rows] == [
        "CS 115",
        "CS 116",
        "CS 350",
    ]


def test_csv_preserves_credits(sample_schedule):
    rows = read_csv(export_schedule_csv(sample_schedule))

    assert sum(int(row["Credits"]) for row in rows) == 7


def test_csv_preserves_semesters(sample_schedule):
    rows = read_csv(export_schedule_csv(sample_schedule))

    assert [row["Semester"] for row in rows] == [
        "Fall 2026",
        "Spring 2027",
        "Spring 2027",
    ]


def test_csv_handles_missing_titles(sample_schedule):
    rows = read_csv(export_schedule_csv(sample_schedule))

    assert all(row["Course Title"] == "" for row in rows)


def test_csv_includes_in_progress_courses(sample_schedule):
    sample_schedule["semesters"][0]["existing_courses"].append({
        "code": "MATH 151",
        "title": "Calculus I",
        "credits": 5,
        "course_level": "undergraduate",
        "status": "in_progress",
    })

    rows = read_csv(export_schedule_csv(sample_schedule))

    assert len(rows) == 4

    assert rows[0]["Course Code"] == "MATH 151"
    assert rows[0]["Course Title"] == "Calculus I"
    assert rows[0]["Credits"] == "5"
    assert rows[0]["Status"] == "in_progress"

    assert sum(int(row["Credits"]) for row in rows) == 12


def test_csv_writes_file(sample_schedule, tmp_path):
    destination = tmp_path / "exports" / "schedule.csv"

    result = export_schedule_csv(
        sample_schedule,
        output_path=destination,
    )

    assert result == destination
    assert destination.is_file()

    rows = read_csv(destination.read_text(encoding="utf-8"))

    assert len(rows) == 3


def test_csv_rejects_failed_schedule():
    with pytest.raises(ValueError):
        export_schedule_csv({
            "status": "unsatisfiable",
            "semesters": [],
        })


def test_csv_rejects_invalid_input():
    with pytest.raises(TypeError):
        export_schedule_csv(None)


def test_csv_rejects_missing_semesters():
    with pytest.raises(ValueError):
        export_schedule_csv({
            "status": "success",
        })


@pytest.mark.parametrize(
    "unsafe_title",
    [
        "=1+1",
        "+1+1",
        "-1+1",
        "@SUM(A1)",
        "  =1+1",
    ],
)
def test_csv_protects_against_formula_injection(
    sample_schedule,
    unsafe_title,
):
    course = sample_schedule["semesters"][0]["planned_courses"][0]
    course["title"] = unsafe_title

    rows = read_csv(export_schedule_csv(sample_schedule))

    assert rows[0]["Course Title"] == "'" + unsafe_title


def test_csv_does_not_modify_schedule(sample_schedule):
    original = copy.deepcopy(sample_schedule)

    export_schedule_csv(sample_schedule)

    assert sample_schedule == original


def test_existing_json_failure_export_still_works(tmp_path):
    destination = tmp_path / "failure.json"

    result = export_failure_json(
        output_path=destination,
        status="unsatisfiable",
        message="No valid schedule.",
        candidate_courses=["CS 115"],
        unavailable_courses=[],
    )

    assert result == destination
    assert destination.is_file()

    data = json.loads(destination.read_text(encoding="utf-8"))

    assert data["status"] == "unsatisfiable"
    assert data["semesters"] == []
    assert data["total_planned_credits"] == 0


import pymupdf

from backend.scheduler.schedule_export import export_schedule_pdf


def read_pdf_text(content):
    """Extract text from an in-memory PDF."""
    with pymupdf.open(
        stream=content,
        filetype="pdf",
    ) as document:
        return "\n".join(
            page.get_text() for page in document
        )


def test_pdf_returns_valid_bytes(sample_schedule):
    result = export_schedule_pdf(sample_schedule)

    assert isinstance(result, bytes)
    assert result.startswith(b"%PDF")

    with pymupdf.open(
        stream=result,
        filetype="pdf",
    ) as document:
        assert len(document) >= 1


def test_pdf_preserves_branding(sample_schedule):
    text = read_pdf_text(
        export_schedule_pdf(sample_schedule)
    )

    assert "HAWKwarts" in text
    assert "Personalized Academic Plan" in text
    assert "Illinois Institute of Technology" in text


def test_pdf_preserves_courses(sample_schedule):
    text = read_pdf_text(
        export_schedule_pdf(sample_schedule)
    )

    for code in ["CS 115", "CS 116", "CS 350"]:
        assert code in text


def test_pdf_preserves_semesters(sample_schedule):
    text = read_pdf_text(
        export_schedule_pdf(sample_schedule)
    )

    assert "Fall 2026" in text
    assert "Spring 2027" in text


def test_pdf_preserves_credit_totals(sample_schedule):
    text = read_pdf_text(
        export_schedule_pdf(sample_schedule)
    )

    assert "Total planned credits: 7" in text
    assert "Fall 2026 | 2 credits" in text
    assert "Spring 2027 | 5 credits" in text


def test_pdf_preserves_enrollment_information(sample_schedule):
    text = read_pdf_text(
        export_schedule_pdf(sample_schedule)
    )

    assert "Academic level: Undergraduate" in text
    assert "Enrollment status: Part-Time" in text


def test_pdf_preserves_course_titles(sample_schedule):
    sample_schedule["semesters"][0]["planned_courses"][0][
        "title"
    ] = "Introduction to Programming"

    text = read_pdf_text(
        export_schedule_pdf(sample_schedule)
    )

    assert "Introduction to Programming" in text


def test_pdf_includes_in_progress_courses(sample_schedule):
    sample_schedule["semesters"][0]["existing_courses"].append({
        "code": "MATH 151",
        "title": "Calculus I",
        "credits": 5,
        "course_level": "undergraduate",
        "status": "in_progress",
    })

    text = read_pdf_text(
        export_schedule_pdf(sample_schedule)
    )

    assert "MATH 151" in text
    assert "Calculus I" in text
    assert "In Progress" in text
    assert "Fall 2026 | 7 credits" in text

    # Planned credits exclude existing enrollment.
    assert "Total planned credits: 7" in text


def test_pdf_includes_enrollment_warnings(sample_schedule):
    sample_schedule["semesters"][0][
        "enrollment_warnings"
    ] = [
        "Semester credit load is below the configured minimum."
    ]

    text = read_pdf_text(
        export_schedule_pdf(sample_schedule)
    )

    assert "Warning:" in text
    assert "Semester credit load" in text


def test_pdf_handles_empty_semester(sample_schedule):
    sample_schedule["semesters"].append({
        "term": "Fall 2027",
        "existing_courses": [],
        "planned_courses": [],
    })

    text = read_pdf_text(
        export_schedule_pdf(sample_schedule)
    )

    assert "Fall 2027 | 0 credits" in text
    assert "No courses scheduled." in text


def test_pdf_supports_multiple_pages(sample_schedule):
    courses = []

    for index in range(1, 61):
        courses.append({
            "code": f"TEST {index:03d}",
            "title": f"Pagination Test Course {index}",
            "credits": 3,
            "course_level": "undergraduate",
            "status": "planned",
        })

    sample_schedule["semesters"] = [{
        "term": "Fall 2026",
        "existing_courses": [],
        "planned_courses": courses,
    }]

    sample_schedule["total_planned_credits"] = 180

    result = export_schedule_pdf(sample_schedule)

    with pymupdf.open(
        stream=result,
        filetype="pdf",
    ) as document:

        assert len(document) > 1

        text = "\n".join(
            page.get_text() for page in document
        )

        for index in range(1, 61):
            assert f"TEST {index:03d}" in text

        assert "Fall 2026 (continued)" in text
        assert "Total planned credits: 180" in text

        for index, page in enumerate(document, 1):
            assert f"Page {index}" in page.get_text()


def test_pdf_writes_file(sample_schedule, tmp_path):
    destination = tmp_path / "exports" / "schedule.pdf"

    result = export_schedule_pdf(
        sample_schedule,
        output_path=destination,
    )

    assert result == destination
    assert destination.is_file()

    with pymupdf.open(str(destination)) as document:
        assert len(document) >= 1


def test_pdf_rejects_failed_schedule():
    with pytest.raises(ValueError):
        export_schedule_pdf({
            "status": "unsatisfiable",
            "semesters": [],
        })


def test_pdf_rejects_invalid_input():
    with pytest.raises(TypeError):
        export_schedule_pdf(None)


def test_pdf_rejects_missing_semesters():
    with pytest.raises(ValueError):
        export_schedule_pdf({
            "status": "success",
        })


def test_pdf_does_not_modify_schedule(sample_schedule):
    original = copy.deepcopy(sample_schedule)

    export_schedule_pdf(sample_schedule)

    assert sample_schedule == original


def test_pdf_includes_academic_disclaimers(sample_schedule):
    text = read_pdf_text(
        export_schedule_pdf(sample_schedule)
    )

    normalized = " ".join(text.split())

    assert "not a verified degree audit" in normalized
    assert "Historical catalog requirements may differ" in normalized
    assert "Section-level time conflicts are not validated" in normalized
    assert "academic advisor" in normalized



# English punctuation compatibility regression tests.

import csv as _edge_csv
import io as _edge_io
from copy import deepcopy as _edge_deepcopy

import pytest as _edge_pytest
import pymupdf as _edge_pymupdf

from backend.scheduler.schedule_export import (
    export_schedule_csv as _edge_export_csv,
    export_schedule_pdf as _edge_export_pdf,
)


def _english_edge_schedule(title):
    return {
        "schema_version": "1.0",
        "status": "success",
        "academic_level": "undergraduate",
        "enrollment_status": "part_time",
        "total_planned_credits": 3,
        "semesters": [
            {
                "term": "Fall 2026",
                "existing_courses": [],
                "planned_courses": [
                    {
                        "code": "CS 115",
                        "title": title,
                        "credits": 3,
                        "course_level": "undergraduate",
                        "status": "planned",
                    }
                ],
                "total_credits": 3,
                "enrollment_warnings": [],
            }
        ],
    }


def _english_edge_pdf_text(schedule):
    content = _edge_export_pdf(schedule)

    with _edge_pymupdf.open(
        stream=content,
        filetype="pdf",
    ) as document:

        extracted = " ".join(
            page.get_text()
            for page in document
        )

    return " ".join(extracted.split())


@_edge_pytest.mark.parametrize(
    "original,expected",
    [
        (
            "Mathematics — Linear Algebra",
            "Mathematics - Linear Algebra",
        ),
        (
            "Programming – Advanced Topics",
            "Programming - Advanced Topics",
        ),
        (
            "Student’s Academic Plan",
            "Student's Academic Plan",
        ),
        (
            "Introduction to ‘Programming’",
            "Introduction to 'Programming'",
        ),
        (
            "Introduction to “Artificial Intelligence”",
            'Introduction to "Artificial Intelligence"',
        ),
        (
            "Advanced Topics…",
            "Advanced Topics...",
        ),
        (
            "Computer\u00a0Science",
            "Computer Science",
        ),
        (
            "Object\u2011Oriented Programming",
            "Object-Oriented Programming",
        ),
        (
            "Introduction to Computer Science",
            "Introduction to Computer Science",
        ),
        (
            "Café and résumé processing",
            "Café and résumé processing",
        ),
    ],
)
def test_english_pdf_punctuation(original, expected):
    schedule = _english_edge_schedule(original)
    before = _edge_deepcopy(schedule)

    extracted = _english_edge_pdf_text(schedule)

    assert expected in extracted

    csv_content = _edge_export_csv(schedule)

    rows = list(
        _edge_csv.DictReader(
            _edge_io.StringIO(csv_content)
        )
    )

    assert rows[0]["Course Title"] == original

    assert schedule == before


def test_english_pdf_semester_heading_punctuation():
    schedule = _english_edge_schedule(
        "Introduction to Computer Science"
    )

    schedule["semesters"][0]["term"] = (
        "Fall 2026 — Academic Plan"
    )

    before = _edge_deepcopy(schedule)

    extracted = _english_edge_pdf_text(schedule)

    assert (
        "Fall 2026 - Academic Plan | 3 credits"
        in extracted
    )

    assert schedule == before


def test_english_pdf_warning_punctuation():
    schedule = _english_edge_schedule(
        "Introduction to Computer Science"
    )

    schedule["semesters"][0]["enrollment_warnings"] = [
        "Review the student’s plan — advisor confirmation required."
    ]

    before = _edge_deepcopy(schedule)

    extracted = _english_edge_pdf_text(schedule)

    assert (
        "Review the student's plan - advisor confirmation required."
        in extracted
    )

    assert schedule == before


def test_english_pdf_long_course_title():
    title = (
        "Mathematical Foundations of Artificial Intelligence "
        "and Advanced Computational Systems "
    ) * 5

    schedule = _english_edge_schedule(title)

    before = _edge_deepcopy(schedule)

    extracted = _english_edge_pdf_text(schedule)

    assert " ".join(title.split()) in extracted

    assert schedule == before
