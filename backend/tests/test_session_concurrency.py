"""Concurrency regression tests for academic advising sessions."""

import json
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Event
from unittest.mock import patch

import pytest

from backend.session.session_manager import (
    SessionManager,
    SESSION_TIMEOUT,
)
from backend.session.scheduler_bridge import schedule_session


FIXTURES = Path(__file__).resolve().parent / "fixtures"

TIMEOUT = 10

BRIDGE = "backend.session.scheduler_bridge"


def load_history():
    return json.loads(
        (
            FIXTURES / "update25_prerequisite_history.json"
        ).read_text(encoding="utf-8")
    )


def make_schedule(code="ARCH 107"):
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
                        "code": code,
                        "credits": 3,
                        "course_level": "undergraduate",
                        "status": "planned",
                    }
                ],
            }
        ],
    }


def create_loaded_session(manager):
    session_id = manager.create_session()

    manager.store_academic_history(
        session_id,
        load_history(),
    )

    return session_id


def generate(manager, session_id):
    return schedule_session(
        manager,
        session_id,
        academic_level="undergraduate",
        enrollment_status="part_time",
        program_id="test-concurrency",
    )


def blocking_scheduler(started, release, result):
    def run(**kwargs):
        started.set()

        assert release.wait(TIMEOUT), (
            "Scheduler release timed out."
        )

        return deepcopy(result)

    return run


def assert_transaction_locked(manager):
    lock = manager.transaction()

    acquired = lock.acquire(blocking=False)

    if acquired:
        lock.release()

    assert not acquired, (
        "Scheduling did not hold the session transaction lock."
    )


def test_concurrent_session_creation():
    manager = SessionManager()

    with ThreadPoolExecutor(max_workers=8) as pool:
        session_ids = list(
            pool.map(
                lambda _: manager.create_session(),
                range(100),
            )
        )

    assert len(session_ids) == 100
    assert len(set(session_ids)) == 100
    assert len(manager._sessions) == 100

    for session_id in session_ids:
        assert manager.get_academic_history(
            session_id
        ) is None


def test_transcript_replacement_during_scheduling():
    manager = SessionManager()
    session_id = create_loaded_session(manager)

    replacement = load_history()

    started = Event()
    release = Event()
    replacing = Event()

    def replace_history():
        replacing.set()

        manager.store_academic_history(
            session_id,
            replacement,
        )

    with patch(
        f"{BRIDGE}.run_scheduler",
        side_effect=blocking_scheduler(
            started,
            release,
            make_schedule(),
        ),
    ):
        with ThreadPoolExecutor(max_workers=2) as pool:
            generation = pool.submit(
                generate,
                manager,
                session_id,
            )

            try:
                assert started.wait(TIMEOUT)

                assert_transaction_locked(manager)

                replacement_future = pool.submit(
                    replace_history
                )

                assert replacing.wait(TIMEOUT)

                assert not replacement_future.done()

            finally:
                release.set()

            assert generation.result(
                timeout=TIMEOUT
            )["status"] == "success"

            replacement_future.result(
                timeout=TIMEOUT
            )

    assert manager.get_schedule(session_id) is None

    assert manager.get_academic_history(
        session_id
    ) is not None


def test_session_deletion_during_scheduling():
    manager = SessionManager()
    session_id = create_loaded_session(manager)

    started = Event()
    release = Event()
    deleting = Event()

    def delete():
        deleting.set()
        manager.delete_session(session_id)

    with patch(
        f"{BRIDGE}.run_scheduler",
        side_effect=blocking_scheduler(
            started,
            release,
            make_schedule(),
        ),
    ):
        with ThreadPoolExecutor(max_workers=2) as pool:
            generation = pool.submit(
                generate,
                manager,
                session_id,
            )

            try:
                assert started.wait(TIMEOUT)

                assert_transaction_locked(manager)

                deletion = pool.submit(delete)

                assert deleting.wait(TIMEOUT)
                assert not deletion.done()

            finally:
                release.set()

            generation.result(timeout=TIMEOUT)
            deletion.result(timeout=TIMEOUT)

    assert session_id not in manager._sessions

    with pytest.raises(KeyError):
        manager.get_schedule(session_id)


def test_schedule_retrieval_during_generation():
    manager = SessionManager()
    session_id = create_loaded_session(manager)

    expected = make_schedule("ARCH 108")

    started = Event()
    release = Event()
    reading = Event()

    def retrieve():
        reading.set()
        return manager.get_schedule(session_id)

    with patch(
        f"{BRIDGE}.run_scheduler",
        side_effect=blocking_scheduler(
            started,
            release,
            expected,
        ),
    ):
        with ThreadPoolExecutor(max_workers=2) as pool:
            generation = pool.submit(
                generate,
                manager,
                session_id,
            )

            try:
                assert started.wait(TIMEOUT)

                assert_transaction_locked(manager)

                retrieval = pool.submit(retrieve)

                assert reading.wait(TIMEOUT)
                assert not retrieval.done()

            finally:
                release.set()

            generation.result(timeout=TIMEOUT)

            snapshot = retrieval.result(
                timeout=TIMEOUT
            )

    assert snapshot == expected

    snapshot["semesters"].clear()

    assert manager.get_schedule(
        session_id
    ) == expected


def test_concurrent_scheduling_session_isolation():
    manager = SessionManager()

    first = create_loaded_session(manager)
    second = create_loaded_session(manager)

    first_started = Event()
    second_started = Event()
    second_requested = Event()
    release = Event()

    first_result = make_schedule("ARCH 107")
    second_result = make_schedule("ARCH 108")

    def solver(**kwargs):
        if not first_started.is_set():
            first_started.set()

            assert release.wait(TIMEOUT)

            return deepcopy(first_result)

        second_started.set()

        return deepcopy(second_result)

    def generate_second():
        second_requested.set()
        return generate(manager, second)

    with patch(
        f"{BRIDGE}.run_scheduler",
        side_effect=solver,
    ) as mocked_solver:

        with ThreadPoolExecutor(max_workers=2) as pool:
            first_future = pool.submit(
                generate,
                manager,
                first,
            )

            try:
                assert first_started.wait(TIMEOUT)

                assert_transaction_locked(manager)

                second_future = pool.submit(
                    generate_second
                )

                assert second_requested.wait(TIMEOUT)

                assert not second_started.is_set()

            finally:
                release.set()

            assert first_future.result(
                timeout=TIMEOUT
            ) == first_result

            assert second_future.result(
                timeout=TIMEOUT
            ) == second_result

        assert mocked_solver.call_count == 2

    assert manager.get_schedule(first) == first_result
    assert manager.get_schedule(second) == second_result


def test_scheduler_exception_releases_lock():
    manager = SessionManager()
    session_id = create_loaded_session(manager)

    with patch(
        f"{BRIDGE}.run_scheduler",
        side_effect=RuntimeError(
            "Synthetic scheduler failure."
        ),
    ):
        with pytest.raises(RuntimeError):
            generate(manager, session_id)

    def recover():
        lock = manager.transaction()

        acquired = lock.acquire(timeout=TIMEOUT)

        assert acquired, (
            "Session lock was not released."
        )

        try:
            assert manager.get_schedule(
                session_id
            ) is None

            return generate(manager, session_id)

        finally:
            lock.release()

    expected = make_schedule()

    with patch(
        f"{BRIDGE}.run_scheduler",
        return_value=expected,
    ):
        with ThreadPoolExecutor(max_workers=1) as pool:
            recovery = pool.submit(recover)

            assert recovery.result(
                timeout=TIMEOUT + 1
            ) == expected

    assert manager.get_schedule(
        session_id
    ) == expected


def test_concurrent_expiration_cleanup():
    manager = SessionManager()

    expired = [
        manager.create_session()
        for _ in range(50)
    ]

    with manager.transaction():
        for session_id in expired:
            manager._sessions[
                session_id
            ]["last_activity"] -= (
                SESSION_TIMEOUT
                + timedelta(seconds=1)
            )

    def create_sessions():
        return [
            manager.create_session()
            for _ in range(50)
        ]

    with ThreadPoolExecutor(max_workers=4) as pool:
        creation_a = pool.submit(create_sessions)
        cleanup_a = pool.submit(
            manager.cleanup_expired_sessions
        )

        creation_b = pool.submit(create_sessions)
        cleanup_b = pool.submit(
            manager.cleanup_expired_sessions
        )

        active = (
            creation_a.result(timeout=TIMEOUT)
            + creation_b.result(timeout=TIMEOUT)
        )

        removed = (
            cleanup_a.result(timeout=TIMEOUT)
            + cleanup_b.result(timeout=TIMEOUT)
        )

    assert removed == 50

    assert len(set(active)) == 100

    assert set(manager._sessions) == set(active)

    assert not (
        set(expired) & set(manager._sessions)
    )
