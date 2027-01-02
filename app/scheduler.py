"""One deadline-driven dispatch thread. All supported queue writers share this process."""

import logging
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Thread, current_thread
from time import monotonic

from sqlalchemy import event
from sqlmodel import Session, select

from app.config import get_settings
from app.db import engine
from app.models import AppSetting, EmailDraft, QueueHandoffRun, SenderAccount
from app.services.app_settings import is_queue_paused
from app.services.power_awake import sync_power_awake
from app.services.queue import (
    interval_deadline,
    process_due_queue,
    process_next_queue_handoff_batch,
    scan_followups,
)
from app.time_utils import persisted_utc, utc_now

log = logging.getLogger(__name__)


def _process_queue_job():
    with Session(engine) as session:
        try:
            intake = process_next_queue_handoff_batch(session)
        except Exception:
            session.rollback()
            log.exception("Queue intake failed")
            intake = {"failed": True}
        if not get_settings().dry_run_email:
            process_due_queue(session)
        sync_power_awake(session)
        return intake


def _delay(session):
    if is_queue_paused(session):
        return None
    if session.exec(
        select(QueueHandoffRun.id).where(QueueHandoffRun.status.in_(("pending", "running"))).limit(1)
    ).first():
        return 0
    if get_settings().dry_run_email:
        return None
    due = session.exec(
        select(EmailDraft.scheduled_at, EmailDraft.sender_account_id, EmailDraft.template_snapshot)
        .where(EmailDraft.status == "queued", EmailDraft.scheduled_at.is_not(None))
        .order_by(EmailDraft.scheduled_at)
        .limit(1)
    ).first()
    if due is None:
        return None
    slot, sender_id, snapshot = due
    now = utc_now()
    when = persisted_utc(slot)
    if when <= now and sender_id:
        sender = session.get(SenderAccount, sender_id)
        if sender and sender.is_active:
            deadline = interval_deadline(session, sender, snapshot)
            if deadline:
                when = max(when, deadline)
    return max(0, (when - now).total_seconds())


def _release_batch_memory():
    """After a drain only. Do not change queue state, cancel readers or unload the core."""
    import gc
    import sys

    # Only the file-backed Workbench pool. Preserve in-memory DBs and any
    # checked-out connections. New readers keep the compiled SQL statements.
    if (engine.dialect.name == "sqlite" and engine.url.database not in (None, "", ":memory:")
            and not engine.url.database.startswith("file:")
            and getattr(engine.pool, "checkedout", lambda: 1)() == 0):
        engine.dispose()
    gc.collect()
    # Return free allocator pages where the OS supports it. Optional on musl.
    if sys.platform in ("darwin", "linux"):
        import ctypes
        libc = ctypes.CDLL(None)
        if sys.platform == "darwin":
            relieve = getattr(libc, "malloc_zone_pressure_relief", None)
            if relieve:
                relieve.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
                relieve.restype = ctypes.c_size_t
                relieve(None, 0)
        else:
            trim = getattr(libc, "malloc_trim", None)
            if trim:
                trim.argtypes = [ctypes.c_size_t]
                trim.restype = ctypes.c_int
                trim(0)


def _maintenance(bounces):
    try:
        with Session(engine) as session:
            if bounces:
                from app.services.bounce_scanner import scan_bounces

                scan_bounces(session)
            else:
                scan_followups(session)
    except Exception:
        log.exception("Mailbox maintenance failed")


class DeadlineScheduler:
    thread = None

    def __init__(self):
        self.changed = Event()
        self.stop = Event()

    @property
    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self):
        if self.running:
            return
        self.stop.clear()
        self.thread = Thread(target=self.run, name="workbench-dispatch", daemon=True)
        self.thread.start()

    def run(self):
        settings = get_settings()
        intervals = {}
        if settings.bounce_scan_enabled:
            intervals[True] = max(5, settings.bounce_scan_interval_minutes) * 60
        deadlines = {job: monotonic() + interval for job, interval in intervals.items()}
        tasks = {}
        retry = 1
        batch_active = False
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="workbench-maintenance") as pool:
            while not self.stop.is_set():
                # Clear BEFORE reading durable state. A concurrent commit during a
                # pass leaves the event set, including between read and wait.
                self.changed.clear()
                if self.stop.is_set():
                    break
                for job, at in list(deadlines.items()):
                    if at <= monotonic():
                        if job not in tasks or tasks[job].done():
                            tasks[job] = pool.submit(_maintenance, job)
                        deadlines[job] = monotonic() + intervals[job]
                try:
                    with Session(engine) as session:
                        from app.services.followup_cadence import get_followup_cadence

                        if get_followup_cadence(session).enabled:
                            intervals[False] = 3600
                            deadlines.setdefault(False, monotonic() + 3600)
                        else:
                            deadlines.pop(False, None)
                        delay = _delay(session)
                    if delay == 0:
                        result = _process_queue_job()
                        if result.get("failed"):
                            raise RuntimeError("Queue intake will back off")
                        if not result.get("busy"):
                            batch_active = True
                        # Brief yield between committed chunks or on lock contention.
                        delay = 0.25 if result.get("busy") else 0.05
                    elif batch_active and delay is None:
                        batch_active = False
                        try:
                            _release_batch_memory()
                        except Exception:
                            log.warning("Optional batch memory release unavailable", exc_info=True)
                    retry = 1
                except Exception:
                    log.exception("Queue scheduling failed")
                    delay, retry = retry, min(60, retry * 2)
                timeout = max(0, min(deadlines.values()) - monotonic()) if deadlines else None
                if delay is not None:
                    timeout = min(
                        timeout if timeout is not None else 60, delay, 60
                    )  # recheck clock jumps for pending work only
                self.changed.wait(timeout)

    def shutdown(self, wait=True):
        self.stop.set()
        self.changed.set()
        if wait and self.running:
            self.thread.join()


scheduler = DeadlineScheduler()


@event.listens_for(Session, "before_flush")
def _track_change(session, *_):
    if any(
        isinstance(x, (EmailDraft, QueueHandoffRun, AppSetting, SenderAccount))
        for group in (session.new, session.dirty, session.deleted)
        for x in group
    ):
        session.info["dispatch_changed"] = True


@event.listens_for(Session, "do_orm_execute")
def _track_bulk_change(state):
    if state.is_update or state.is_delete or state.is_insert:
        state.session.info["dispatch_changed"] = True


@event.listens_for(Session, "after_commit")
def _notify(session):
    if session.info.pop("dispatch_changed", False) and current_thread() is not scheduler.thread:
        scheduler.changed.set()


def start_scheduler():
    scheduler.start()


def stop_scheduler(*, wait=False):
    scheduler.shutdown(wait)
