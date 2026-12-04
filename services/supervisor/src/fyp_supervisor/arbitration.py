"""Interactive vs background local resource arbitration (B406, A16, R01, R02).

Coordinates foreground interactive owner turns (chat replies and foreground
delegated runs) against deferrable background work (personal-fact extraction,
synthetic local checks, and background delegated ACP harness runs).

Design invariants:
- Never acquires ``store.lock`` or ``runtime.io`` internally, so status queries
  and cancellation remain sub-second even while the native C++ worker is busy.
- Interactive slots immediately block new background rounds and record live
  preemption/deferral counters and queue explanations for ``/v1/runtime`` and UI.
"""
from contextlib import contextmanager
import threading
import time
from fyp_contracts.models import now


class Arbitrator:
    def __init__(self):
        self._cond = threading.Condition(threading.Lock())
        self._interactive_active: list[str] = []
        self._interactive_waiting_io: list[str] = []
        self._background_active: list[str] = []
        self._background_deferred: list[str] = []
        self._preemptions_count = 0
        self._deferrals_count = 0
        self._last_preempted_source: str | None = None
        self._last_preempted_at: str | None = None

    def interactive_busy(self) -> bool:
        with self._cond:
            return bool(self._interactive_active)

    def record_preemption(self, source: str):
        with self._cond:
            self._preemptions_count += 1
            self._last_preempted_source = str(source)
            self._last_preempted_at = now()
            self._cond.notify_all()

    @contextmanager
    def interactive_slot(self, label: str):
        tag = str(label)
        with self._cond:
            self._interactive_active.append(tag)
            self._cond.notify_all()
        try:
            yield self
        finally:
            with self._cond:
                if tag in self._interactive_active:
                    self._interactive_active.remove(tag)
                if tag in self._interactive_waiting_io:
                    self._interactive_waiting_io.remove(tag)
                self._cond.notify_all()

    @contextmanager
    def interactive_io_wait(self, label: str = 'interactive'):
        """Mark when an interactive turn is waiting to enter the native IO lock."""
        tag = str(label)
        with self._cond:
            if tag not in self._interactive_waiting_io:
                self._interactive_waiting_io.append(tag)
        try:
            yield
        finally:
            with self._cond:
                if tag in self._interactive_waiting_io:
                    self._interactive_waiting_io.remove(tag)

    def mark_interactive_io_acquired(self, label: str = 'interactive'):
        tag = str(label)
        with self._cond:
            if tag in self._interactive_waiting_io:
                self._interactive_waiting_io.remove(tag)

    @contextmanager
    def background_slot(self, label: str):
        tag = str(label)
        with self._cond:
            self._background_active.append(tag)
        try:
            yield
        finally:
            with self._cond:
                if tag in self._background_active:
                    self._background_active.remove(tag)
                self._cond.notify_all()

    def notify(self):
        with self._cond:
            self._cond.notify_all()

    def wait_background_turn(
        self,
        cancel_event: threading.Event | None = None,
        *,
        label: str = 'background',
        max_wait: float = 120.0,
        abort_check=None,
    ) -> bool:
        """Yield to active interactive work before starting a background step.

        Returns True when background work may proceed, or False if cancelled/aborted.
        """
        tag = str(label)
        deadline = time.monotonic() + max_wait
        recorded_deferral = False
        with self._cond:
            while self._interactive_active:
                if (cancel_event is not None and cancel_event.is_set()) or (abort_check is not None and abort_check()):
                    if tag in self._background_deferred:
                        self._background_deferred.remove(tag)
                    return False
                if not recorded_deferral:
                    recorded_deferral = True
                    self._deferrals_count += 1
                    if tag not in self._background_deferred:
                        self._background_deferred.append(tag)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(timeout=min(0.1, remaining))
            if tag in self._background_deferred:
                self._background_deferred.remove(tag)
        return not ((cancel_event is not None and cancel_event.is_set()) or (abort_check is not None and abort_check()))

    def status(self) -> dict:
        with self._cond:
            inter = list(self._interactive_active)
            waiting = list(self._interactive_waiting_io)
            bg_act = list(self._background_active)
            bg_def = list(self._background_deferred)
            preemptions = self._preemptions_count
            deferrals = self._deferrals_count
            last_src = self._last_preempted_source
            last_at = self._last_preempted_at

        if inter and waiting and bg_act:
            state = 'interactive_queued_next'
            detail = f"Interactive reply has priority next; waiting for current background step ({', '.join(bg_act)}) to yield"
        elif inter and bg_def:
            state = 'interactive_preempting'
            detail = f"Interactive reply running with priority; deferred {len(bg_def)} background task(s)"
        elif inter:
            state = 'interactive_active'
            detail = 'Interactive reply running on local engine'
        elif bg_act:
            state = 'background_active'
            detail = f"Background work active ({', '.join(bg_act)}); will yield immediately if you send a message"
        else:
            state = 'idle'
            detail = 'Idle; interactive chat has immediate priority over background tasks'

        return {
            'version': 1,
            'priority_policy': 'interactive_first',
            'state': state,
            'detail': detail,
            'interactive_active': len(inter),
            'interactive_waiting_io': len(waiting),
            'background_active': bg_act,
            'background_deferred': bg_def,
            'preemptions_count': preemptions,
            'deferrals_count': deferrals,
            'last_preempted_source': last_src,
            'last_preempted_at': last_at,
        }
