"""In-memory advising sessions for HAWKwarts."""

from datetime import datetime, timedelta, timezone
import secrets
from copy import deepcopy
from threading import RLock

from backend.transcript.transcript_validator import (
    validate_academic_history,
)
from backend.transcript.transcript_editor import (
    apply_course_correction,
)
from backend.transcript.transfer_verification import apply_transfer_verification


SESSION_TIMEOUT = timedelta(minutes=30)


class SessionManager:
    """Manage temporary advising sessions in process memory."""

    def __init__(self):
        self._sessions = {}
        self._lock = RLock()

    def transaction(self):
        """Return the lock for compound session operations."""
        return self._lock

    def create_session(self):
        """Create an empty advising session and return its identifier."""
        with self._lock:
            session_id = secrets.token_urlsafe(32)
            now = datetime.now(timezone.utc)

            self._sessions[session_id] = {
                "created_at": now,
                "last_activity": now,
                "academic_history": None,
                "generated_schedule": None,
            }

            return session_id

    def store_academic_history(self, session_id, history):
        """Store a validated academic history in an existing session."""
        with self._lock:
            self._require_active_session(session_id)

            if not isinstance(history, dict):
                raise ValueError("Academic history must be a dictionary.")

            if history.get("validation_errors"):
                raise ValueError(
                    "Cannot store academic history containing "
                    "recorded validation errors."
                )

            validated = validate_academic_history(history)

            if validated["validation_errors"]:
                raise ValueError(
                    "Cannot store invalid academic history: "
                    f"{validated['validation_errors']}"
                )

            self._sessions[session_id]["academic_history"] = deepcopy(
                validated
            )
            self._sessions[session_id]["generated_schedule"] = None
            self._sessions[session_id]["last_activity"] = (
                datetime.now(timezone.utc)
            )

    def get_academic_history(self, session_id):
        """Return an independent copy of a session's academic history."""
        with self._lock:
            self._require_active_session(session_id)

            history = self._sessions[session_id]["academic_history"]

            result = deepcopy(history)
            self._sessions[session_id]["last_activity"] = (
                datetime.now(timezone.utc)
            )
            return result

    def correct_session_course(
        self, session_id, collection, index, changes
    ):
        """Apply a validated correction to a session's academic history."""
        with self._lock:
            self._require_active_session(session_id)

            history = self._sessions[session_id]["academic_history"]

            if history is None:
                raise ValueError(
                    "Cannot correct a course before storing academic history."
                )

            corrected = apply_course_correction(
                history, collection, index, changes
            )

            self._sessions[session_id]["academic_history"] = deepcopy(
                corrected
            )
            self._sessions[session_id]["generated_schedule"] = None
            self._sessions[session_id]["last_activity"] = (
                datetime.now(timezone.utc)
            )

            return deepcopy(corrected)

    def verify_session_transfer(
        self,
        session_id,
        index,
        verified,
        *,
        institutional_confirmation=False,
    ):
        """Apply a confirmed transfer decision to an active session."""
        with self._lock:
            self._require_active_session(session_id)

            history = self._sessions[session_id]["academic_history"]

            if history is None:
                raise ValueError(
                    "Cannot verify transfers before storing "
                    "academic history."
                )

            updated = apply_transfer_verification(
                history,
                index,
                verified,
                institutional_confirmation=institutional_confirmation,
            )

            self._sessions[session_id]["academic_history"] = (
                deepcopy(updated)
            )
            self._sessions[session_id]["generated_schedule"] = None
            self._sessions[session_id]["last_activity"] = (
                datetime.now(timezone.utc)
            )

            return deepcopy(updated)

    def store_schedule(self, session_id, schedule):
        """Store an independent copy of a successful schedule."""

        with self._lock:
            session = self._require_active_session(session_id)

            if session["academic_history"] is None:
                raise ValueError(
                    "Cannot store a schedule before academic history."
                )

            if not isinstance(schedule, dict):
                raise ValueError(
                    "Schedule must be a dictionary."
                )

            if schedule.get("status") != "success":
                raise ValueError(
                    "Only successful schedules can be stored."
                )

            if schedule.get("schema_version") != "1.0":
                raise ValueError(
                    "Unsupported schedule schema version."
                )

            if not isinstance(schedule.get("semesters"), list):
                raise ValueError(
                    "Schedule must contain a semester list."
                )

            session["generated_schedule"] = deepcopy(schedule)

            session["last_activity"] = datetime.now(timezone.utc)

    def get_schedule(self, session_id):
        """Return an independent copy of the stored schedule."""

        with self._lock:
            session = self._require_active_session(session_id)

            result = deepcopy(
                session["generated_schedule"]
            )

            session["last_activity"] = datetime.now(timezone.utc)

            return result

    def clear_schedule(self, session_id):
        """Remove the currently stored schedule."""

        with self._lock:
            session = self._require_active_session(session_id)

            session["generated_schedule"] = None

            session["last_activity"] = datetime.now(timezone.utc)

    def delete_session(self, session_id):
        """Remove an advising session and its stored academic history."""
        with self._lock:
            self._require_active_session(session_id)

            del self._sessions[session_id]

    def cleanup_expired_sessions(self, now=None):
        """Remove sessions inactive for at least SESSION_TIMEOUT."""
        with self._lock:
            if now is None:
                now = datetime.now(timezone.utc)

            if not isinstance(now, datetime) or (
                now.tzinfo is None or now.utcoffset() is None
            ):
                raise ValueError(
                    "Expiration time must be a timezone-aware datetime."
                )

            expired_ids = [
                session_id
                for session_id, session in self._sessions.items()
                if now - session["last_activity"] >= SESSION_TIMEOUT
            ]

            for session_id in expired_ids:
                del self._sessions[session_id]

            return len(expired_ids)

    def _require_active_session(self, session_id):
        """Return an active session or reject missing/expired sessions."""
        with self._lock:
            session = self._sessions.get(session_id)

            if session is None:
                raise KeyError("Advising session not found.")

            now = datetime.now(timezone.utc)

            if now - session["last_activity"] >= SESSION_TIMEOUT:
                del self._sessions[session_id]
                raise KeyError("Advising session has expired.")

            return session
