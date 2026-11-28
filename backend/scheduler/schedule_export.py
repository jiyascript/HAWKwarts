import csv
import io
import json
from pathlib import Path

def export_failure_json(
    output_path,
    status,
    message,
    candidate_courses,
    unavailable_courses
):
    output = {
        "schema_version": "1.0",
        "status": status,
        "message": message,
        "candidate_courses": candidate_courses,
        "unavailable_courses": unavailable_courses,
        "semesters": [],
        "total_planned_credits": 0,
        "notes": [
            "No valid semester plan was generated.",
            "The schedule is a demonstration, not a verified degree audit."
        ]
    }

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with output_path.open("w", encoding="utf-8") as file:
        json.dump(output, file, indent=2)

    return output_path


def export_schedule_csv(schedule, output_path=None):
    """Export a successful schedule as CSV text or a CSV file."""

    if not isinstance(schedule, dict):
        raise TypeError("Schedule must be a dictionary.")

    if schedule.get("status") != "success":
        raise ValueError(
            "Only successful schedules can be exported as CSV."
        )

    if not isinstance(schedule.get("semesters"), list):
        raise ValueError("Schedule must contain a semester list.")

    def safe_text(value):
        """Prevent spreadsheet formula interpretation."""
        if value is None:
            return ""

        text = str(value)

        if text.lstrip().startswith(
            ("=", "+", "-", "@")
        ) or text.startswith(("\t", "\r", "\n")):
            return "'" + text

        return text

    buffer = io.StringIO(newline="")

    writer = csv.writer(buffer)

    writer.writerow([
        "Semester",
        "Course Code",
        "Course Title",
        "Credits",
        "Course Level",
        "Status",
    ])

    for semester in schedule["semesters"]:

        existing_courses = semester["existing_courses"]
        planned_courses = semester["planned_courses"]

        for course in existing_courses + planned_courses:

            writer.writerow([
                safe_text(semester["term"]),
                safe_text(course["code"]),
                safe_text(course.get("title")),
                course["credits"],
                safe_text(course.get("course_level")),
                safe_text(course["status"]),
            ])

    csv_content = buffer.getvalue()

    if output_path is None:
        return csv_content

    output_path = Path(output_path)

    output_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with output_path.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as file:
        file.write(csv_content)

    return output_path


def export_schedule_pdf(schedule, output_path=None):
    """Export a successful academic schedule as PDF bytes or a file."""

    import textwrap
    import pymupdf

    if not isinstance(schedule, dict):
        raise TypeError("Schedule must be a dictionary.")

    if schedule.get("status") != "success":
        raise ValueError(
            "Only successful schedules can be exported as PDF."
        )

    if not isinstance(schedule.get("semesters"), list):
        raise ValueError("Schedule must contain a semester list.")

    # Normalize common English punctuation for standard PDF fonts.
    punctuation_map = str.maketrans({
        "\u2014": "-",
        "\u2013": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2026": "...",
        "\u00a0": " ",
        "\u2011": "-",
    })

    def pdf_text(value):
        """Normalize English punctuation for PDF rendering only."""
        return str(value).translate(punctuation_map)

    RED = (0.8, 0.0, 0.0)
    CREAM = (247 / 255, 242 / 255, 232 / 255)
    DARK = (0.15, 0.15, 0.15)
    GRAY = (0.4, 0.4, 0.4)
    WHITE = (1, 1, 1)
    LIGHT = (0.91, 0.89, 0.85)

    PAGE_WIDTH = 612
    PAGE_HEIGHT = 792
    MARGIN = 40
    BOTTOM = PAGE_HEIGHT - 60

    document = pymupdf.open()

    page = None
    y = 0

    def new_page():
        nonlocal page, y

        page = document.new_page(
            width=PAGE_WIDTH,
            height=PAGE_HEIGHT,
        )

        page.draw_rect(
            page.rect,
            color=CREAM,
            fill=CREAM,
        )

        page.draw_rect(
            pymupdf.Rect(0, 0, PAGE_WIDTH, 8),
            color=RED,
            fill=RED,
        )

        page.insert_text(
            (MARGIN, 45),
            "HAWKwarts",
            fontsize=25,
            fontname="tibo",
            color=RED,
        )

        page.insert_text(
            (MARGIN, 65),
            "Personalized Academic Plan",
            fontsize=13,
            fontname="hebo",
            color=DARK,
        )

        page.insert_text(
            (MARGIN, 81),
            "Illinois Institute of Technology",
            fontsize=10,
            color=GRAY,
        )

        page.draw_line(
            (MARGIN, PAGE_HEIGHT - 45),
            (PAGE_WIDTH - MARGIN, PAGE_HEIGHT - 45),
            color=GRAY,
            width=0.5,
        )

        page.insert_text(
            (MARGIN, PAGE_HEIGHT - 28),
            "Generated by HAWKwarts",
            fontsize=8,
            color=GRAY,
        )

        page.insert_text(
            (PAGE_WIDTH - MARGIN - 40, PAGE_HEIGHT - 28),
            f"Page {len(document)}",
            fontsize=8,
            color=GRAY,
        )

        y = 105

    def ensure_space(height):
        if y + height > BOTTOM:
            new_page()
            return True

        return False

    def write_line(
        text,
        *,
        size=10,
        bold=False,
        color=DARK,
        indent=0,
    ):
        nonlocal y

        font = "hebo" if bold else "helv"

        max_chars = max(
            20,
            int((PAGE_WIDTH - 2 * MARGIN - indent) / size),
        )

        lines = textwrap.wrap(
            pdf_text(text),
            width=max_chars,
        ) or [""]

        for line in lines:
            ensure_space(size + 5)

            page.insert_text(
                (MARGIN + indent, y + size),
                line,
                fontsize=size,
                fontname=font,
                color=color,
            )

            y += size + 5

    def semester_header(term, credits):
        nonlocal y

        page.draw_rect(
            pymupdf.Rect(
                MARGIN,
                y,
                PAGE_WIDTH - MARGIN,
                y + 28,
            ),
            color=RED,
            fill=RED,
        )

        page.insert_text(
            (MARGIN + 10, y + 18),
            pdf_text(f"{term} | {credits} credits"),
            fontsize=12,
            fontname="hebo",
            color=WHITE,
        )

        y += 28

    def table_header():
        nonlocal y

        page.draw_rect(
            pymupdf.Rect(
                MARGIN,
                y,
                PAGE_WIDTH - MARGIN,
                y + 24,
            ),
            color=LIGHT,
            fill=LIGHT,
        )

        columns = [
            (MARGIN + 10, "Course"),
            (MARGIN + 275, "Level"),
            (MARGIN + 390, "Status"),
            (MARGIN + 480, "Credits"),
        ]

        for x, label in columns:
            page.insert_text(
                (x, y + 15),
                label,
                fontsize=9,
                fontname="hebo",
                color=DARK,
            )

        y += 24

    try:
        new_page()

        academic_level = str(
            schedule.get("academic_level", "Unknown")
        ).replace("_", " ").title()

        enrollment_status = str(
            schedule.get("enrollment_status", "Unknown")
        ).replace("_", "-").title()

        write_line(
            f"Academic level: {academic_level}",
            bold=True,
        )

        write_line(
            f"Enrollment status: {enrollment_status}"
        )

        write_line(
            "Total planned credits: "
            f"{schedule.get('total_planned_credits', 0)}",
            bold=True,
            color=RED,
        )

        y += 10

        for semester in schedule["semesters"]:

            term = semester["term"]

            courses = (
                semester["existing_courses"]
                + semester["planned_courses"]
            )

            total_credits = sum(
                course["credits"] for course in courses
            )

            ensure_space(85)

            semester_header(term, total_credits)
            table_header()

            if not courses:
                write_line(
                    "No courses scheduled.",
                    color=GRAY,
                    indent=10,
                )

            for index, course in enumerate(courses):

                title = course.get("title") or ""

                title_lines = textwrap.wrap(
                    pdf_text(title),
                    width=42,
                )

                row_height = 25 + 12 * len(title_lines)

                if row_height > 500:
                    raise ValueError(
                        "Course title is too long for PDF export."
                    )

                if ensure_space(row_height):
                    semester_header(
                        f"{term} (continued)",
                        total_credits,
                    )
                    table_header()

                fill = WHITE if index % 2 == 0 else LIGHT

                page.draw_rect(
                    pymupdf.Rect(
                        MARGIN,
                        y,
                        PAGE_WIDTH - MARGIN,
                        y + row_height,
                    ),
                    color=fill,
                    fill=fill,
                )

                values = [
                    (MARGIN + 10, course["code"]),
                    (
                        MARGIN + 275,
                        str(
                            course.get("course_level", "")
                        ).title(),
                    ),
                    (
                        MARGIN + 390,
                        str(course["status"])
                        .replace("_", " ")
                        .title(),
                    ),
                    (MARGIN + 480, course["credits"]),
                ]

                for x, value in values:
                    page.insert_text(
                        (x, y + 15),
                        pdf_text(value),
                        fontsize=9,
                        color=DARK,
                    )

                for line_index, line in enumerate(title_lines):
                    page.insert_text(
                        (
                            MARGIN + 10,
                            y + 28 + line_index * 12,
                        ),
                        line,
                        fontsize=9,
                        color=GRAY,
                    )

                y += row_height

            for warning in semester.get(
                "enrollment_warnings", []
            ):
                write_line(
                    f"Warning: {warning}",
                    size=9,
                    color=RED,
                )

            y += 18

        ensure_space(55)

        write_line(
            "Important Notes",
            size=12,
            bold=True,
        )

        write_line(
            "This academic plan is not a verified degree audit.",
            size=9,
            color=GRAY,
        )

        write_line(
            "Confirm degree requirements with your academic advisor.",
            size=9,
            color=GRAY,
        )

        write_line(
            "Historical catalog requirements may differ from "
            "the current academic catalog.",
            size=9,
            color=GRAY,
        )

        write_line(
            "Section-level time conflicts are not validated.",
            size=9,
            color=GRAY,
        )

        write_line(
            "In-progress courses are included in semester credit loads.",
            size=9,
            color=GRAY,
        )

        pdf_content = document.tobytes(
            garbage=4,
            deflate=True,
        )

    finally:
        document.close()

    if output_path is None:
        return pdf_content

    output_path = Path(output_path)

    output_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    output_path.write_bytes(pdf_content)

    return output_path
