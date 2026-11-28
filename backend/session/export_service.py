"""Session-specific academic schedule exports."""

import json

from backend.scheduler.schedule_export import (
    export_schedule_csv,
    export_schedule_pdf,
)


SUPPORTED_EXPORT_FORMATS = {
    "json": "application/json",
    "csv": "text/csv",
    "pdf": "application/pdf",
}


def export_session_schedule(
    session_manager,
    session_id,
    export_format,
):
    """Export an existing session schedule without rerunning Z3."""

    return _export_schedule(
        session_manager,
        session_id,
        export_format,
    )


def export_schedule_snapshot(schedule, export_format):
    """Render a previously retrieved academic schedule."""

    return _export_schedule(
        None,
        None,
        export_format,
        schedule=schedule,
    )


def _export_schedule(
    session_manager,
    session_id,
    export_format,
    *,
    schedule=None,
):
    """Validate and render an academic schedule."""

    if not isinstance(export_format, str):
        raise ValueError(
            "Export format must be a string."
        )

    export_format = export_format.strip().lower()

    if export_format not in SUPPORTED_EXPORT_FORMATS:
        raise ValueError(
            "Unsupported export format. "
            "Supported formats are JSON, CSV, and PDF."
        )

    if session_manager is not None:
        schedule = session_manager.get_schedule(session_id)

    if schedule is None:
        raise ValueError(
            "No generated schedule is available. "
            "Generate a new academic plan before exporting."
        )

    if schedule.get("status") != "success":
        raise ValueError(
            "Only successful schedules can be exported."
        )

    if export_format == "json":
        content = json.dumps(
            schedule,
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")

    elif export_format == "csv":
        content = export_schedule_csv(
            schedule
        ).encode("utf-8")

    else:
        content = export_schedule_pdf(schedule)

    return {
        "filename": (
            f"HAWKwarts_Academic_Plan.{export_format}"
        ),
        "media_type": (
            SUPPORTED_EXPORT_FORMATS[export_format]
        ),
        "content": content,
    }
