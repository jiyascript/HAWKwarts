"""HTTP regression tests for academic planning and exports."""

import ast
import json
import csv
import io

import pymupdf

from copy import deepcopy
from unittest.mock import Mock, patch

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from fastapi import (
    FastAPI,
    Header,
    HTTPException,
    Request,
    Response,
)
from fastapi.testclient import TestClient
from pydantic import BaseModel

from backend.session.scheduler_bridge import schedule_session

from backend.session.export_service import (
    SUPPORTED_EXPORT_FORMATS,
    export_schedule_snapshot,
)
from backend.scheduler.requirement_resolver import resolve_requirements

from backend.session.session_manager import (
    SessionManager,
    SESSION_TIMEOUT,
)


@pytest.fixture
def api_context():
    """Load actual API handlers without initializing AI agents."""

    project_root = Path(__file__).resolve().parents[2]

    source = (
        project_root / "router_api.py"
    ).read_text(encoding="utf-8")

    tree = ast.parse(source)

    app = FastAPI()
    manager = SessionManager()

    legacy_history = {
        "sentinel": "legacy-history"
    }

    legacy_agent = SimpleNamespace(
        student_history=legacy_history
    )

    legacy_scheduler = Mock(
        return_value={
            "status": "success",
            "semesters": [],
            "total_planned_credits": 0,
        }
    )

    session_scheduler = Mock(
        wraps=schedule_session
    )

    namespace = {
        "app": app,
        "BaseModel": BaseModel,
        "courses_agent": legacy_agent,
        "run_scheduler": legacy_scheduler,
        "schedule_session": session_scheduler,
        "SUPPORTED_EXPORT_FORMATS": SUPPORTED_EXPORT_FORMATS,
        "export_schedule_snapshot": export_schedule_snapshot,
        "Header": Header,
        "HTTPException": HTTPException,
        "Request": Request,
        "Response": Response,
        "session_manager": manager,
        "SESSION_TIMEOUT": SESSION_TIMEOUT,
    }

    targets = {
        "protect_academic_responses",
        "require_advising_session",
        "create_advising_session",
        "ScheduleRequest",
        "generate_schedule",
        "download_schedule",
    }

    nodes = [
        node
        for node in tree.body
        if isinstance(
            node,
            (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef),
        )
        and node.name in targets
    ]

    assert len(nodes) == len(targets)

    exec(
        compile(
            ast.Module(
                body=nodes,
                type_ignores=[],
            ),
            "<schedule_export_api>",
            "exec",
        ),
        namespace,
    )

    # Test-only route for checking session credentials.
    @app.get("/schedule/test-session")
    def validate_session(
        session_id: str | None = Header(
            default=None,
            alias="X-Session-ID",
        ),
    ):
        namespace["require_advising_session"](
            session_id
        )

        return {"status": "success"}

    # Synthetic routes for isolated middleware testing.

    @app.post("/transcript")
    def test_transcript_response():
        return Response(
            content=b"synthetic-transcript-response",
            media_type="text/plain",
            headers={
                "Cache-Control": "public, max-age=3600"
            },
        )

    @app.get("/schedule/test-cache-error/{status_code}")
    def test_cache_error(status_code: int):
        raise HTTPException(
            status_code=status_code,
            detail="Synthetic HTTP error.",
        )

    @app.post("/chat")
    def test_chat_response():
        return {"answer": "Synthetic response."}

    @app.get("/programs")
    def test_programs_response():
        return []

    @app.post("/weekly-schedule")
    def test_weekly_response():
        return {"status": "success"}

    @app.get("/schedule-other")
    def test_unrelated_schedule_prefix():
        return {"status": "success"}

    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            manager=manager,
            namespace=namespace,
            legacy_history=legacy_history,
            legacy_agent=legacy_agent,
            legacy_scheduler=legacy_scheduler,
            session_scheduler=session_scheduler,
        )


def create_session(context):
    """Create an advising session through HTTP."""

    response = context.client.post(
        "/schedule/session"
    )

    assert response.status_code == 201

    return response.json()["session_id"]


def validate_session(context, session_id=None):
    """Send a credential to the test-only validation route."""

    headers = {}

    if session_id is not None:
        headers["X-Session-ID"] = session_id

    return context.client.get(
        "/schedule/test-session",
        headers=headers,
    )


def test_session_creation(api_context):
    response = api_context.client.post(
        "/schedule/session"
    )

    assert response.status_code == 201

    data = response.json()

    assert isinstance(data["session_id"], str)
    assert len(data["session_id"]) >= 32

    assert data["expires_after_seconds"] == 1800


def test_session_creation_cache_protection(api_context):
    response = api_context.client.post(
        "/schedule/session"
    )

    assert response.headers["Cache-Control"] == "no-store"


def test_session_credentials_are_unique(api_context):
    first = create_session(api_context)
    second = create_session(api_context)

    assert first != second


def test_valid_session_credential(api_context):
    session_id = create_session(api_context)

    response = validate_session(
        api_context,
        session_id,
    )

    assert response.status_code == 200
    assert response.json()["status"] == "success"


def test_missing_session_credential(api_context):
    response = validate_session(api_context)

    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "no-store"


def test_empty_session_credential(api_context):
    response = validate_session(
        api_context,
        "",
    )

    assert response.status_code == 401


def test_unknown_session_credential(api_context):
    response = validate_session(
        api_context,
        "unknown-test-session",
    )

    assert response.status_code == 404


def test_deleted_session_credential(api_context):
    session_id = create_session(api_context)

    api_context.manager.delete_session(
        session_id
    )

    response = validate_session(
        api_context,
        session_id,
    )

    assert response.status_code == 404


def test_expired_session_credential(api_context):
    session_id = create_session(api_context)

    api_context.manager._sessions[
        session_id
    ]["last_activity"] -= (
        SESSION_TIMEOUT + timedelta(seconds=1)
    )

    response = validate_session(
        api_context,
        session_id,
    )

    assert response.status_code == 404

    assert session_id not in (
        api_context.manager._sessions
    )


def test_session_creation_cleans_expired_sessions(
    api_context,
):
    expired = create_session(api_context)
    active = create_session(api_context)

    api_context.manager._sessions[
        expired
    ]["last_activity"] -= (
        SESSION_TIMEOUT + timedelta(seconds=1)
    )

    new_session = create_session(api_context)

    assert expired not in (
        api_context.manager._sessions
    )

    assert active in api_context.manager._sessions
    assert new_session in api_context.manager._sessions


def test_new_session_has_no_academic_data(api_context):
    session_id = create_session(api_context)

    assert api_context.manager.get_academic_history(
        session_id
    ) is None

    assert api_context.manager.get_schedule(
        session_id
    ) is None



# Session scheduling HTTP regression tests.

PROJECT_ROOT = Path(__file__).resolve().parents[2]

FIXTURES = PROJECT_ROOT / "backend/tests/fixtures"

SHARED_SCHEDULE = (
    PROJECT_ROOT
    / "backend/scheduler/results/schedule.json"
)


def shared_schedule_bytes():
    if SHARED_SCHEDULE.exists():
        return SHARED_SCHEDULE.read_bytes()

    return None


@pytest.fixture
def scheduling_context(api_context):
    """Prepare a controlled academic planning scenario."""

    history = json.loads(
        (FIXTURES / "update25_prerequisite_history.json")
        .read_text(encoding="utf-8")
    )

    program = json.loads(
        (FIXTURES / "update25_prerequisite_program.json")
        .read_text(encoding="utf-8")
    )

    original_history = deepcopy(history)
    original_program = deepcopy(program)

    original_shared = shared_schedule_bytes()

    session_id = create_session(api_context)

    api_context.manager.store_academic_history(
        session_id,
        history,
    )

    stored_history = api_context.manager.get_academic_history(
        session_id
    )

    parameters = {
        "program_id": program["program_id"],
        "academic_level": "undergraduate",
        "enrollment_status": "part_time",
    }

    def get_test_requirements(kind, program_id):
        assert kind == "program"
        assert program_id == program["program_id"]

        return deepcopy(program)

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
        yield SimpleNamespace(
            api=api_context,
            session_id=session_id,
            parameters=parameters,
            history=history,
            stored_history=stored_history,
        )

    assert history == original_history
    assert program == original_program

    assert shared_schedule_bytes() == original_shared


def request_schedule(
    context,
    session_id=None,
    parameters=None,
):
    headers = {}

    if session_id is not None:
        headers["X-Session-ID"] = session_id

    return context.api.client.post(
        "/schedule",
        headers=headers,
        json=(
            context.parameters
            if parameters is None
            else parameters
        ),
    )


def generate_successful_schedule(context):
    response = request_schedule(
        context,
        context.session_id,
    )

    assert response.status_code == 200, response.text

    result = response.json()

    assert result["status"] == "success"
    assert result["schema_version"] == "1.0"
    assert result["total_planned_credits"] == 6

    return result


def test_api_actual_z3_schedule(scheduling_context):
    context = scheduling_context

    result = generate_successful_schedule(context)

    assert result["total_planned_credits"] == 6

    context.api.legacy_scheduler.assert_not_called()


def test_api_prerequisite_ordering(scheduling_context):
    result = generate_successful_schedule(
        scheduling_context
    )

    planned = {
        semester["term"]: [
            course["code"]
            for course in semester["planned_courses"]
        ]
        for semester in result["semesters"]
    }

    assert "ARCH 107" in planned["Fall 2026"]
    assert "ARCH 108" in planned["Spring 2027"]


def test_api_schedule_storage(scheduling_context):
    context = scheduling_context

    result = generate_successful_schedule(context)

    assert context.api.manager.get_schedule(
        context.session_id
    ) == result


def test_api_schedule_session_isolation(scheduling_context):
    context = scheduling_context

    result = generate_successful_schedule(context)

    second_session = create_session(context.api)

    assert context.api.manager.get_schedule(
        second_session
    ) is None

    assert context.api.manager.get_academic_history(
        second_session
    ) is None

    assert context.api.manager.get_schedule(
        context.session_id
    ) == result

    context.api.legacy_scheduler.assert_not_called()


def test_api_schedule_missing_history(scheduling_context):
    context = scheduling_context

    empty_session = create_session(context.api)

    response = request_schedule(
        context,
        empty_session,
    )

    assert response.status_code == 400

    context.api.session_scheduler.assert_not_called()


def test_api_schedule_unknown_session(scheduling_context):
    context = scheduling_context

    response = request_schedule(
        context,
        "unknown-session",
    )

    assert response.status_code == 404

    context.api.session_scheduler.assert_not_called()


def test_api_schedule_empty_credential(scheduling_context):
    context = scheduling_context

    response = request_schedule(
        context,
        "",
    )

    assert response.status_code == 401

    context.api.session_scheduler.assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("academic_level", "invalid"),
        ("enrollment_status", "invalid"),
        ("program_id", ""),
    ],
)
def test_api_invalid_schedule_parameters(
    scheduling_context,
    field,
    value,
):
    context = scheduling_context

    original = generate_successful_schedule(context)

    response = request_schedule(
        context,
        context.session_id,
        {
            **context.parameters,
            field: value,
        },
    )

    assert response.status_code == 422

    assert context.api.manager.get_schedule(
        context.session_id
    ) == original


def test_api_unsatisfiable_schedule(scheduling_context):
    context = scheduling_context

    generate_successful_schedule(context)

    failure = {
        "schema_version": "1.0",
        "status": "unsatisfiable",
        "message": "Synthetic unsatisfiable schedule.",
        "semesters": [],
        "total_planned_credits": 0,
    }

    with patch(
        "backend.session.scheduler_bridge.run_scheduler",
        return_value=failure,
    ):
        response = request_schedule(
            context,
            context.session_id,
        )

    assert response.status_code == 200
    assert response.json() == failure

    assert context.api.manager.get_schedule(
        context.session_id
    ) is None


def test_api_schedule_regeneration(scheduling_context):
    context = scheduling_context

    generate_successful_schedule(context)

    context.api.manager.clear_schedule(
        context.session_id
    )

    assert context.api.manager.get_schedule(
        context.session_id
    ) is None

    result = generate_successful_schedule(context)

    assert context.api.manager.get_schedule(
        context.session_id
    ) == result


def test_api_unexpected_scheduler_failure(
    scheduling_context,
):
    context = scheduling_context

    generate_successful_schedule(context)

    internal_message = "Synthetic internal scheduler error."

    with patch(
        "backend.session.scheduler_bridge.run_scheduler",
        side_effect=RuntimeError(internal_message),
    ):
        response = request_schedule(
            context,
            context.session_id,
        )

    assert response.status_code == 500

    assert internal_message not in response.text

    assert context.api.manager.get_schedule(
        context.session_id
    ) is None


def test_api_schedule_expired_session(scheduling_context):
    context = scheduling_context

    context.api.manager._sessions[
        context.session_id
    ]["last_activity"] -= (
        SESSION_TIMEOUT + timedelta(seconds=1)
    )

    response = request_schedule(
        context,
        context.session_id,
    )

    assert response.status_code == 404

    context.api.session_scheduler.assert_not_called()


def test_api_legacy_schedule_compatibility(
    scheduling_context,
):
    context = scheduling_context

    response = request_schedule(context)

    assert response.status_code == 200

    assert response.json() == (
        context.api.legacy_scheduler.return_value
    )

    context.api.legacy_scheduler.assert_called_once()

    kwargs = (
        context.api.legacy_scheduler.call_args.kwargs
    )

    assert kwargs["raw_history"] is (
        context.api.legacy_history
    )

    assert kwargs["return_result"] is True

    context.api.session_scheduler.assert_not_called()


def test_api_schedule_original_data_protection(
    scheduling_context,
):
    context = scheduling_context

    generate_successful_schedule(context)

    assert context.api.manager.get_academic_history(
        context.session_id
    ) == context.stored_history

    assert context.api.legacy_agent.student_history is (
        context.api.legacy_history
    )

    assert context.api.legacy_history == {
        "sentinel": "legacy-history"
    }


def test_api_schedule_cache_protection(
    scheduling_context,
):
    context = scheduling_context

    response = request_schedule(
        context,
        context.session_id,
    )

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"

    response = request_schedule(
        context,
        "unknown-session",
    )

    assert response.status_code == 404
    assert response.headers["Cache-Control"] == "no-store"



# Schedule download HTTP regression tests.

EXPORT_FORMATS = ("json", "csv", "pdf")


@pytest.fixture
def download_context(scheduling_context):
    """Generate an actual schedule through the HTTP API."""

    context = scheduling_context

    result = generate_successful_schedule(context)

    return SimpleNamespace(
        api=context.api,
        session_id=context.session_id,
        history=context.history,
        result=result,
    )


def request_download(
    context,
    export_format,
    session_id=None,
):
    headers = {}

    if session_id is not None:
        headers["X-Session-ID"] = session_id

    return context.api.client.get(
        f"/schedule/export/{export_format}",
        headers=headers,
    )


def verify_download_headers(response, export_format):
    assert response.status_code == 200, response.text

    assert response.headers["Content-Type"].startswith(
        SUPPORTED_EXPORT_FORMATS[export_format]
    )

    assert response.headers["Content-Disposition"] == (
        'attachment; filename="'
        f'HAWKwarts_Academic_Plan.{export_format}"'
    )

    assert response.headers["Cache-Control"] == "no-store"

    assert response.headers[
        "X-Content-Type-Options"
    ] == "nosniff"


def verify_download_error(response, expected_status):
    assert response.status_code == expected_status, (
        response.text
    )

    assert response.headers["Cache-Control"] == "no-store"

    assert "Content-Disposition" not in response.headers

    assert "detail" in response.json()


def extract_download_text(response, export_format):
    """Extract comparable text from each export format."""

    if export_format == "pdf":
        with pymupdf.open(
            stream=response.content,
            filetype="pdf",
        ) as document:
            return "\n".join(
                page.get_text()
                for page in document
            )

    return response.content.decode("utf-8")


def test_api_json_download(download_context):
    context = download_context

    response = request_download(
        context,
        "json",
        context.session_id,
    )

    verify_download_headers(response, "json")

    assert response.json() == context.result


def test_api_csv_download(download_context):
    context = download_context

    response = request_download(
        context,
        "csv",
        context.session_id,
    )

    verify_download_headers(response, "csv")

    rows = list(
        csv.DictReader(
            io.StringIO(
                response.content.decode("utf-8")
            )
        )
    )

    assert len(rows) == 2

    assert {
        row["Course Code"]
        for row in rows
    } == {
        "ARCH 107",
        "ARCH 108",
    }

    assert sum(
        int(row["Credits"])
        for row in rows
    ) == 6

    assert {
        row["Course Code"]: row["Semester"]
        for row in rows
    } == {
        "ARCH 107": "Fall 2026",
        "ARCH 108": "Spring 2027",
    }


def test_api_pdf_download(download_context):
    context = download_context

    response = request_download(
        context,
        "pdf",
        context.session_id,
    )

    verify_download_headers(response, "pdf")

    assert response.content.startswith(b"%PDF")

    with pymupdf.open(
        stream=response.content,
        filetype="pdf",
    ) as document:

        assert len(document) >= 1

        text = "\n".join(
            page.get_text()
            for page in document
        )

    for expected in (
        "HAWKwarts",
        "ARCH 107",
        "ARCH 108",
        "Fall 2026",
        "Spring 2027",
    ):
        assert expected in text


def test_api_export_format_normalization(
    download_context,
):
    context = download_context

    response = request_download(
        context,
        "JSON",
        context.session_id,
    )

    verify_download_headers(response, "json")

    assert response.json() == context.result


def test_api_unsupported_export_format(
    download_context,
):
    context = download_context

    response = request_download(
        context,
        "xlsx",
        context.session_id,
    )

    verify_download_error(response, 400)


def test_api_download_missing_credential(api_context):
    context = SimpleNamespace(api=api_context)

    response = request_download(
        context,
        "json",
    )

    verify_download_error(response, 401)


def test_api_download_empty_credential(api_context):
    context = SimpleNamespace(api=api_context)

    response = request_download(
        context,
        "json",
        "",
    )

    verify_download_error(response, 401)


def test_api_download_unknown_session(api_context):
    context = SimpleNamespace(api=api_context)

    response = request_download(
        context,
        "pdf",
        "unknown-session",
    )

    verify_download_error(response, 404)


@pytest.mark.parametrize(
    "export_format",
    EXPORT_FORMATS,
)
def test_api_download_missing_schedule(
    api_context,
    export_format,
):
    context = SimpleNamespace(api=api_context)

    session_id = create_session(api_context)

    response = request_download(
        context,
        export_format,
        session_id,
    )

    verify_download_error(response, 409)


@pytest.mark.parametrize(
    "export_format",
    EXPORT_FORMATS,
)
def test_api_download_session_isolation(
    download_context,
    export_format,
):
    context = download_context

    second_session = create_session(context.api)

    context.api.manager.store_academic_history(
        second_session,
        context.history,
    )

    second_result = deepcopy(context.result)

    second_result["semesters"][0]["planned_courses"][0][
        "code"
    ] = "TEST 999"

    context.api.manager.store_schedule(
        second_session,
        second_result,
    )

    response_a = request_download(
        context,
        export_format,
        context.session_id,
    )

    response_b = request_download(
        context,
        export_format,
        second_session,
    )

    verify_download_headers(response_a, export_format)
    verify_download_headers(response_b, export_format)

    text_a = extract_download_text(
        response_a,
        export_format,
    )

    text_b = extract_download_text(
        response_b,
        export_format,
    )

    assert "ARCH 107" in text_a
    assert "TEST 999" not in text_a

    assert "TEST 999" in text_b
    assert "ARCH 107" not in text_b


@pytest.mark.parametrize(
    "export_format",
    EXPORT_FORMATS,
)
def test_api_export_without_scheduler_rerun(
    download_context,
    export_format,
):
    context = download_context

    previous_calls = (
        context.api.session_scheduler.call_count
    )

    with patch(
        "backend.session.scheduler_bridge.run_scheduler",
        side_effect=AssertionError(
            "Export must not rerun scheduling."
        ),
    ) as scheduler:

        response = request_download(
            context,
            export_format,
            context.session_id,
        )

        verify_download_headers(
            response,
            export_format,
        )

        scheduler.assert_not_called()

    assert (
        context.api.session_scheduler.call_count
        == previous_calls
    )

    context.api.legacy_scheduler.assert_not_called()


def test_api_unexpected_export_failure(
    download_context,
):
    context = download_context

    internal_message = "Synthetic internal export error."

    with patch.dict(
        context.api.namespace,
        {
            "export_schedule_snapshot": Mock(
                side_effect=RuntimeError(
                    internal_message
                )
            )
        },
    ):
        response = request_download(
            context,
            "pdf",
            context.session_id,
        )

    verify_download_error(response, 500)

    assert response.json()["detail"] == (
        "The academic plan could not be exported."
    )

    assert internal_message not in response.text

    assert context.api.manager.get_schedule(
        context.session_id
    ) == context.result


def test_api_download_deleted_session(api_context):
    context = SimpleNamespace(api=api_context)

    session_id = create_session(api_context)

    api_context.manager.delete_session(session_id)

    response = request_download(
        context,
        "json",
        session_id,
    )

    verify_download_error(response, 404)


def test_api_download_expired_session(
    download_context,
):
    context = download_context

    context.api.manager._sessions[
        context.session_id
    ]["last_activity"] -= (
        SESSION_TIMEOUT + timedelta(seconds=1)
    )

    response = request_download(
        context,
        "csv",
        context.session_id,
    )

    verify_download_error(response, 404)


@pytest.mark.parametrize(
    "export_format",
    EXPORT_FORMATS,
)
def test_api_download_after_transcript_replacement(
    download_context,
    export_format,
):
    context = download_context

    context.api.manager.store_academic_history(
        context.session_id,
        context.history,
    )

    assert context.api.manager.get_schedule(
        context.session_id
    ) is None

    response = request_download(
        context,
        export_format,
        context.session_id,
    )

    verify_download_error(response, 409)


def test_api_download_original_data_protection(
    download_context,
):
    context = download_context

    original_result = deepcopy(context.result)

    original_shared = shared_schedule_bytes()

    original_history = (
        context.api.manager.get_academic_history(
            context.session_id
        )
    )

    for export_format in EXPORT_FORMATS:

        response = request_download(
            context,
            export_format,
            context.session_id,
        )

        verify_download_headers(
            response,
            export_format,
        )

    assert context.result == original_result

    assert context.api.manager.get_schedule(
        context.session_id
    ) == original_result

    assert context.api.manager.get_academic_history(
        context.session_id
    ) == original_history

    assert shared_schedule_bytes() == original_shared



# Centralized academic response cache protection tests.


def test_api_transcript_cache_protection(api_context):
    response = api_context.client.post(
        "/transcript"
    )

    assert response.status_code == 200

    assert response.headers["Cache-Control"] == (
        "no-store"
    )

    assert response.content == (
        b"synthetic-transcript-response"
    )

    assert response.headers["Content-Type"].startswith(
        "text/plain"
    )


@pytest.mark.parametrize(
    "status_code",
    [400, 401, 404, 409, 413, 422, 500],
)
def test_api_handled_error_cache_protection(
    api_context,
    status_code,
):
    response = api_context.client.get(
        f"/schedule/test-cache-error/{status_code}"
    )

    assert response.status_code == status_code

    assert response.headers["Cache-Control"] == (
        "no-store"
    )

    assert response.json()["detail"] == (
        "Synthetic HTTP error."
    )


def test_api_invalid_request_cache_protection(
    api_context,
):
    response = api_context.client.post(
        "/schedule",
        json={"program_id": ["invalid-type"]},
    )

    assert response.status_code == 422

    assert response.headers["Cache-Control"] == (
        "no-store"
    )

    assert "detail" in response.json()

    api_context.session_scheduler.assert_not_called()
    api_context.legacy_scheduler.assert_not_called()


def test_api_malformed_json_cache_protection(
    api_context,
):
    response = api_context.client.post(
        "/schedule",
        content=b'{"program_id":',
        headers={
            "Content-Type": "application/json"
        },
    )

    assert response.status_code == 422

    assert response.headers["Cache-Control"] == (
        "no-store"
    )

    api_context.session_scheduler.assert_not_called()
    api_context.legacy_scheduler.assert_not_called()


def test_api_unknown_route_cache_protection(
    api_context,
):
    response = api_context.client.get(
        "/schedule/nonexistent-route"
    )

    assert response.status_code == 404

    assert response.headers["Cache-Control"] == (
        "no-store"
    )


@pytest.mark.parametrize(
    "route",
    [
        "/transcript",
        "/schedule",
        "/schedule/session",
    ],
)
def test_api_unsupported_method_cache_protection(
    api_context,
    route,
):
    response = api_context.client.get(route)

    assert response.status_code == 405

    assert response.headers["Cache-Control"] == (
        "no-store"
    )


@pytest.mark.parametrize(
    "method,route",
    [
        ("POST", "/chat"),
        ("GET", "/programs"),
        ("POST", "/weekly-schedule"),
        ("GET", "/schedule-other"),
    ],
)
def test_api_unrelated_cache_behavior_preserved(
    api_context,
    method,
    route,
):
    response = api_context.client.request(
        method,
        route,
    )

    assert response.status_code == 200

    assert "Cache-Control" not in response.headers



@pytest.mark.parametrize(
    "exception_type",
    [KeyError, ValueError, RuntimeError],
)
def test_api_export_snapshot_internal_failure(
    download_context,
    exception_type,
):
    context = download_context

    internal_message = "Synthetic private exporter failure."

    with patch.dict(
        context.api.namespace,
        {
            "export_schedule_snapshot": Mock(
                side_effect=exception_type(
                    internal_message
                )
            )
        },
    ):
        response = request_download(
            context,
            "pdf",
            context.session_id,
        )

    verify_download_error(response, 500)

    assert response.json()["detail"] == (
        "The academic plan could not be exported."
    )

    assert internal_message not in response.text

    assert context.api.manager.get_schedule(
        context.session_id
    ) == context.result


@pytest.mark.parametrize(
    "export_format",
    ["json", "csv", "pdf"],
)
def test_api_download_retrieves_schedule_once(
    download_context,
    export_format,
):
    context = download_context

    with patch.object(
        context.api.manager,
        "get_schedule",
        wraps=context.api.manager.get_schedule,
    ) as lookup:

        response = request_download(
            context,
            export_format,
            context.session_id,
        )

        assert response.status_code == 200

        lookup.assert_called_once_with(
            context.session_id
        )


def test_api_download_session_lookup_failure(
    download_context,
):
    context = download_context

    with patch.object(
        context.api.manager,
        "get_schedule",
        side_effect=KeyError(
            "Synthetic expired session."
        ),
    ):
        response = request_download(
            context,
            "pdf",
            context.session_id,
        )

    verify_download_error(response, 404)

    assert response.json()["detail"] == (
        "Advising session not found or expired."
    )

    assert "Synthetic expired session" not in response.text
