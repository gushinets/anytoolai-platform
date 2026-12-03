from __future__ import annotations

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from anytoolai_platform_core.storage.transactions import (
    RollbackRecoveryPhase,
    build_session_factory,
    mark_session_rollback_only,
    register_rollback_recovery_callback,
    register_transaction_cleanup_callback,
    transaction_boundary,
)


def test_noncritical_rollback_recovery_failure_preserves_original_exception() -> None:
    session_factory = build_session_factory(sa.create_engine("sqlite:///:memory:", future=True))

    with pytest.raises(RuntimeError, match="original failure") as error:
        with transaction_boundary(session_factory) as session:
            register_rollback_recovery_callback(
                session,
                lambda _session_factory: (_ for _ in ()).throw(
                    RuntimeError("recovery failure")
                ),
                phase=RollbackRecoveryPhase.workflow_events,
            )
            raise RuntimeError("original failure")

    assert any(
        "rollback recovery callback failed: RuntimeError: recovery failure" in note
        for note in getattr(error.value, "__notes__", [])
    )


def test_critical_rollback_recovery_failure_runs_cleanup_and_blocks_original_error() -> None:
    session_factory = build_session_factory(sa.create_engine("sqlite:///:memory:", future=True))
    cleanup_calls: list[str] = []

    with pytest.raises(RuntimeError, match="critical rollback recovery callback failed") as error:
        with transaction_boundary(session_factory) as session:
            register_transaction_cleanup_callback(
                session,
                lambda _session: cleanup_calls.append("cleanup"),
            )
            register_rollback_recovery_callback(
                session,
                lambda _session_factory: (_ for _ in ()).throw(
                    RuntimeError("recovery failure")
                ),
                phase=RollbackRecoveryPhase.quota_exhaustion,
                critical=True,
            )
            raise RuntimeError("original failure")

    assert str(error.value.__cause__) == "recovery failure"
    assert cleanup_calls == ["cleanup"]


def test_critical_cleanup_failure_blocks_original_exception_after_successful_recovery() -> None:
    session_factory = build_session_factory(sa.create_engine("sqlite:///:memory:", future=True))

    with pytest.raises(RuntimeError, match="critical transaction cleanup callback failed") as error:
        with transaction_boundary(session_factory) as session:
            register_transaction_cleanup_callback(
                session,
                lambda _session: (_ for _ in ()).throw(
                    RuntimeError("cleanup failure")
                ),
                critical=True,
            )
            register_rollback_recovery_callback(
                session,
                lambda _session_factory: None,
                phase=RollbackRecoveryPhase.quota_exhaustion,
                critical=True,
            )
            raise RuntimeError("original failure")

    assert str(error.value.__cause__) == "cleanup failure"


def test_critical_recovery_failure_preserved_when_critical_cleanup_also_fails() -> None:
    session_factory = build_session_factory(sa.create_engine("sqlite:///:memory:", future=True))

    with pytest.raises(RuntimeError, match="critical rollback recovery callback failed") as error:
        with transaction_boundary(session_factory) as session:
            register_transaction_cleanup_callback(
                session,
                lambda _session: (_ for _ in ()).throw(
                    RuntimeError("cleanup failure")
                ),
                critical=True,
            )
            register_rollback_recovery_callback(
                session,
                lambda _session_factory: (_ for _ in ()).throw(
                    RuntimeError("recovery failure")
                ),
                phase=RollbackRecoveryPhase.quota_exhaustion,
                critical=True,
            )
            raise RuntimeError("original failure")

    assert str(error.value.__cause__) == "recovery failure"
    assert any(
        "transaction cleanup callback failed: RuntimeError: cleanup failure" in note
        for note in getattr(error.value, "__notes__", [])
    )


def test_mark_session_rollback_only_blocks_commit_and_clears_after_outer_rollback() -> None:
    class _Base(DeclarativeBase):
        pass

    class _Item(_Base):
        __tablename__ = "items"

        id: Mapped[int] = mapped_column(sa.Integer, primary_key=True)
        label: Mapped[str] = mapped_column(sa.String)

    engine = sa.create_engine("sqlite:///:memory:", future=True)
    _Base.metadata.create_all(engine)
    session_factory = build_session_factory(engine)

    # 1) Nested savepoint + ORM flush SUBTRANSACTION rollback (duplicate PK IntegrityError)
    #    must NOT clear the outer root transaction's rollback-only taint.
    with pytest.raises(RuntimeError, match="tainted transaction"):
        with transaction_boundary(session_factory) as session:
            session.add(_Item(id=1, label="uncommitted"))
            session.flush()
            mark_session_rollback_only(session, RuntimeError("tainted transaction"))
            try:
                with session.begin_nested():
                    session.add(_Item(id=1, label="duplicate"))
                    session.flush()
            except sa.exc.IntegrityError:
                pass

    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT id, label FROM items")).fetchall() == []

    # 2) Explicit outer rollback clears the taint so the same session can commit a new transaction.
    with session_factory() as session:
        with session.begin():
            session.execute(sa.text("INSERT INTO items VALUES (2, 'rolled-back')"))
            mark_session_rollback_only(session, RuntimeError("tainted again"))
            session.rollback()
        with session.begin():
            session.execute(sa.text("INSERT INTO items VALUES (3, 'committed')"))

    # 3) Raw Session.commit() raises before COMMIT and stays tainted until rollback/close;
    #    Session.close() ends the root transaction and clears the taint on session reuse.
    reusable_session = session_factory()
    try:
        reusable_session.execute(sa.text("INSERT INTO items VALUES (4, 'raw-uncommitted')"))
        mark_session_rollback_only(reusable_session, RuntimeError("raw commit blocked"))
        with pytest.raises(RuntimeError, match="raw commit blocked"):
            reusable_session.commit()
        with pytest.raises(RuntimeError, match="raw commit blocked"):
            reusable_session.commit()
        reusable_session.close()

        # Reusing the same Session after close() must commit an unrelated transaction cleanly.
        with reusable_session.begin():
            reusable_session.execute(sa.text("INSERT INTO items VALUES (5, 'reused-after-close')"))
    finally:
        reusable_session.close()

    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT id, label FROM items ORDER BY id")).fetchall() == [
            (3, "committed"),
            (5, "reused-after-close"),
        ]
    engine.dispose()
