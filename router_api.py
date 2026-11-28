import json
import os
import tempfile
import sys
from pathlib import Path

from fastapi import FastAPI, File, Header, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from router_agent import route_question
from faculty_agent.faculty_panel import last_panel, last_panels

import courses_rag.courses_agent as courses_agent
from courses_rag.course_panel import last_course_panel, last_course_panels
from courses_rag.schedule_session import last_schedule, take_update, show_sample_schedule as build_session_schedule
from courses_rag.transcript_lookup import load_student_transcript

from backend.transcript.transcript_parser import parse_transcript
from backend.scheduler.scheduler_poc import run_scheduler
from backend.session.scheduler_bridge import schedule_session

from backend.session.export_service import (
    SUPPORTED_EXPORT_FORMATS,
    export_schedule_snapshot,
)
from backend.session.session_manager import (
    SessionManager,
    SESSION_TIMEOUT,
)

app = FastAPI()

# Temporary, isolated academic advising sessions.
# Academic planning and exports share this manager.
session_manager = SessionManager()

app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:8443", "http://127.0.0.1:8443"], allow_methods=["*"], allow_headers=["*"])

PROJECT_ROOT = Path(__file__).resolve().parent
UPLOADED_HISTORY_PATH = PROJECT_ROOT / "transcript" / "uploaded_results.json"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024

_SEASON_ORDER = {"Winter": 0, "Spring": 1, "Summer": 2, "Fall": 3}

[sys.executable, "-m", "backend.scheduler.scheduler_poc",
 "--program-id", "computer-science:bs-bac-ba",
 "--academic-level", "undergraduate",
 "--enrollment-status", "full_time",
 "--history", str(UPLOADED_HISTORY_PATH)]

@app.middleware("http")
async def protect_academic_responses(
    request: Request,
    call_next,
):
    """Prevent caching of academic planning responses."""

    response = await call_next(request)

    path = request.url.path

    if (
        path == "/transcript"
        or path == "/schedule"
        or path.startswith("/schedule/")
    ):
        response.headers["Cache-Control"] = "no-store"

    return response


def require_advising_session(
    session_id: str | None,
) -> str:
    """Validate an advising session credential."""

    if not isinstance(session_id, str) or not session_id.strip():
        raise HTTPException(
            status_code=401,
            detail="An advising session is required.",
        )

    try:
        session_manager.get_academic_history(session_id)

    except KeyError:
        raise HTTPException(
            status_code=404,
            detail="Advising session not found or expired.",
        ) from None

    return session_id


@app.post("/schedule/session", status_code=201)
def create_advising_session(response: Response):
    """Create a temporary academic advising session."""

    session_manager.cleanup_expired_sessions()

    session_id = session_manager.create_session()

    response.headers["Cache-Control"] = "no-store"

    return {
        "session_id": session_id,
        "expires_after_seconds": int(
            SESSION_TIMEOUT.total_seconds()
        ),
    }


class ChatRequest(BaseModel): 
    question: str

@app.post("/chat")
def chat(request: ChatRequest):
    last_panel.set(None)
    last_panels.set(None)
    last_course_panel.set(None)
    last_course_panels.set(None)
    last_schedule.set(None)
    answer = route_question(request.question)
    professors = last_panels.get() or ([last_panel.get()] if last_panel.get() else [])
    courses = last_course_panels.get() or ([last_course_panel.get()] if last_course_panel.get() else [])
    panels = [p for p in [*courses, *professors] if p is not None]
    return {"answer": answer, "panel": last_panel.get(), "panels": panels, "schedule": last_schedule.get(),}

def _term_key(term):
    """Sort 'Fall 2025' style terms in calendar order."""
    parts = term.split()
    if len(parts) == 2 and parts[1].isdigit():
        return (int(parts[1]), _SEASON_ORDER.get(parts[0], 9))
    return (9999, 9)

def _page_semester(semester_id, label, courses):
    """One row of the Previous Coursework grid."""
    return {
        "id": semester_id,
        "label": label,
        "courses": [
            {
                "code": course["code"],
                "name": course.get("title") or course["code"],
                "credits": course.get("credits") or 0,
            }
            for course in courses
        ],
    }

@app.post("/transcript")
def upload_transcript(
    response: Response,
    file: UploadFile = File(...),
    session_id: str | None = Header(
        default=None,
        alias="X-Session-ID",
    ),
):
    response.headers["Cache-Control"] = "no-store"

    # Temporarily retain compatibility with the existing frontend.
    # Session-aware requests must never use shared student history.
    if session_id is not None:
        session_id = require_advising_session(session_id)

    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Please upload a PDF file.")

    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="That file is too large (10 MB maximum).")

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name

    try:
        history = parse_transcript(tmp_path)

    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from None

    except Exception:
        raise HTTPException(
            status_code=500,
            detail="The transcript could not be processed.",
        ) from None

    finally:
        Path(tmp_path).unlink(missing_ok=True)

    agent_loaded = False
    session_loaded = False

    if session_id is not None:

        try:
            session_manager.store_academic_history(
                session_id,
                history,
            )

        except KeyError:
            raise HTTPException(
                status_code=404,
                detail="Advising session not found or expired.",
            ) from None

        except ValueError:
            raise HTTPException(
                status_code=422,
                detail=(
                    "Academic history failed validation. "
                    "Review the transcript before scheduling."
                ),
            ) from None

        session_loaded = True

    else:
        # Legacy compatibility only. Remove after frontend migration.
        agent_loaded = True

        try:
            courses_agent.student_history = history

        except Exception:
            agent_loaded = False
            print("[TRANSCRIPT] The advisor could not load the history.")

        UPLOADED_HISTORY_PATH.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        UPLOADED_HISTORY_PATH.write_text(
            json.dumps(
                history,
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    # Group completed courses by semester for the page
    by_term = {}
    for course in history.get("completed_courses", []):
        by_term.setdefault(course.get("term") or "Other", []).append(course)

    semesters = []
    transfer = history.get("transfer_courses", [])
    if transfer:
        semesters.append(_page_semester("transfer", "Transfer", transfer))
    for term in sorted(by_term, key=_term_key):
        semesters.append(_page_semester(term, term, by_term[term]))

    print(f"[TRANSCRIPT] {len(history.get('completed_courses', []))} completed, "
          f"{len(transfer)} transfer, {len(history.get('in_progress_courses', []))} in progress")

    return {
        "semesters": semesters,
        "counts": {
            "completed": len(history.get("completed_courses", [])),
            "transfer": len(transfer),
            "in_progress": len(history.get("in_progress_courses", [])),
        },
        "warnings": history.get("warnings", []),
        "validation_errors": history.get("validation_errors", []),
        "agent_loaded": agent_loaded,
        "session_loaded": session_loaded,
    }

class ScheduleRequest(BaseModel):
    program_id: str = "computer-science:bs-bac-ba"
    academic_level: str = "undergraduate"
    enrollment_status: str = "full_time"

@app.post("/schedule")
def generate_schedule(
    request: ScheduleRequest,
    response: Response,
    session_id: str | None = Header(
        default=None,
        alias="X-Session-ID",
    ),
):
    response.headers["Cache-Control"] = "no-store"

    if session_id is not None:

        session_id = require_advising_session(session_id)

        try:
            history = session_manager.get_academic_history(
                session_id
            )

            if history is None:
                raise HTTPException(
                    status_code=400,
                    detail="Upload a transcript first.",
                )

            return schedule_session(
                session_manager,
                session_id,
                academic_level=request.academic_level,
                enrollment_status=request.enrollment_status,
                program_id=request.program_id,
            )

        except HTTPException:
            raise

        except KeyError:
            raise HTTPException(
                status_code=404,
                detail="Advising session not found or expired.",
            ) from None

        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=str(exc),
            ) from None

        except Exception:
            print("[SCHEDULE] Session scheduling failed.")

            raise HTTPException(
                status_code=500,
                detail="The academic plan could not be generated.",
            ) from None

    # Legacy compatibility only.
    # Remove after frontend session migration.
    history = courses_agent.student_history
    if history is None:
        raise HTTPException(status_code=400, detail="Upload a transcript first.")

    try:
        result = run_scheduler(
            raw_history=history,
            argv=[
                "--program-id", request.program_id,
                "--academic-level", request.academic_level,
                "--enrollment-status", request.enrollment_status,
            ],
            return_result=True,
        )
    except ValueError as exc:
        print(f"[SCHEDULE] run_scheduler failed: {exc!r}")
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:
        print(f"[SCHEDULE] run_scheduler failed: {exc!r}")
        raise HTTPException(status_code=500, detail=str(exc))

    return result

@app.get("/schedule/export/{export_format}")
def download_schedule(
    export_format: str,
    session_id: str | None = Header(
        default=None,
        alias="X-Session-ID",
    ),
):
    """Download a previously generated academic plan."""

    error_headers = {
        "Cache-Control": "no-store",
    }

    try:
        session_id = require_advising_session(session_id)

        export_format = export_format.strip().lower()

        if export_format not in SUPPORTED_EXPORT_FORMATS:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Unsupported export format. "
                    "Supported formats are JSON, CSV, and PDF."
                ),
            )

        try:
            schedule = session_manager.get_schedule(session_id)
        except KeyError:
            raise HTTPException(
                status_code=404,
                detail="Advising session not found or expired.",
            ) from None

        if schedule is None or schedule.get("status") != "success":
            raise HTTPException(
                status_code=409,
                detail=(
                    "No generated schedule is available. "
                    "Generate a new academic plan before exporting."
                ),
            )

        exported = export_schedule_snapshot(
            schedule,
            export_format,
        )

        filename = exported["filename"]

        return Response(
            content=exported["content"],
            media_type=exported["media_type"],
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{filename}"'
                ),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    except HTTPException as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.detail,
            headers={
                **(exc.headers or {}),
                **error_headers,
            },
        ) from None

    except Exception:
        print("[EXPORT] Academic plan export failed.")

        raise HTTPException(
            status_code=500,
            detail="The academic plan could not be exported.",
            headers=error_headers,
        ) from None


class BuildWeeklyRequest(BaseModel):
    term: str
    course_ids: list[str]

@app.post("/weekly-schedule")
def build_weekly_schedule(request: BuildWeeklyRequest):
    result = build_session_schedule(request.term, request.course_ids)
    payload = take_update()

    if not result.get("schedule_changed"):
        raise HTTPException(status_code=400, detail=result.get("error", "Could not build a schedule."))

    return {"result": result, "schedule": payload}

@app.get("/programs")
def list_programs():
    path = PROJECT_ROOT / "courses_rag" / "data" / "programs.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [
        {"id": p["id"], "name": p["name"], "credential": p["credential"], "level": p["level"]}
        for p in raw
    ]