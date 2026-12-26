"""Independent production monitor. No executor client, inbound handler or shell."""

import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from .evidence import Inspector
from .journal import DAY, Case
from .report import consult
from .signals import digest


class Advisor:
    def __init__(self, clients, journal):
        self.clients = clients
        self.journal = journal
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.pending = {}

    def answer(self, case, now):
        # A model outage must never block alert collection, evidence or delivery.
        for key, (job, created) in list(self.pending.items()):
            if now - created > 150:
                job.cancel()
                del self.pending[key]
        if "holmes" not in self.clients.urls:
            return "rules"
        if case.ref in self.pending:
            job, _ = self.pending[case.ref]
            if job.done():
                del self.pending[case.ref]
                try:
                    result = job.result()
                except Exception:
                    self.journal.put("model_failure", now)
                    return "rules"
                self.journal.put("model_success", now)
                return result
        elif (
            now - case.opened < 60
            and len(self.pending) < 2
            and self.journal.value("model_call") <= now - 30
        ):
            self.pending[case.ref] = (
                self.pool.submit(consult, self.clients, case.signal, case.initial),
                now,
            )
            self.journal.put("model_call", now)
        elif now - case.opened < 45:
            return ""
        else:
            return "rules"
        return "rules" if now - case.opened >= 60 else ""

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)


class Worker:
    def __init__(self, clients, journal, *, live=False, escalate_after=300, advisor=None):
        self.clients = clients
        self.journal = journal
        self.live = live
        self.escalate_after = escalate_after
        self.advisor = advisor
        if live:
            clients.check_delivery()
        with journal.db:
            if journal.value("mode") not in (0, 2 if live else 1):
                raise ValueError("observe and live require separate journals")
            journal.put("mode", 2 if live else 1)

    def tick(self, now=None):
        now = int(time.time() if now is None else now)
        j = self.journal
        j.cleanup(now)
        inspector = Inspector(self.clients, now)
        healthy = set()
        tasks = {}
        if (
            "bridge" in self.clients.urls
            and j.db.execute(
                "SELECT 1 FROM cases WHERE phase='open' AND json_extract(data,'$.signal.link')!='' LIMIT 1"
            ).fetchone()
        ):
            try:
                tasks = self.clients.tasks()
            except Exception:
                with j.db:
                    j.put("bridge_failure", now)
        for source in ("am", "keep"):
            if source == "keep" and source not in self.clients.urls:
                continue
            last = j.value(source + "_success")
            try:
                if source == "am":
                    signals = self.clients.am(now)
                else:
                    signals = self.clients.keep(now, max(now - DAY, (last or now) - 600))
                with j.db:
                    self.observe(source, signals, now, inspector, tasks, last)
                    j.put(source + "_success", now)
                    j.put(source + "_observed", len(signals))
                healthy.add(source[0].upper())
            except Exception as error:
                with j.db:
                    j.put(source + "_failure", now)
                print("alert_source_unavailable", source, type(error).__name__, flush=True)
        if self.live:
            j.dispatch(self.clients.send, now, healthy)
        with j.db:
            j.put("heartbeat", now)
        return healthy

    def observe(self, source, signals, now, inspector, tasks, last):
        j = self.journal
        cutoff = j.value(source + "_cutoff")
        if not cutoff:
            j.put(source + "_cutoff", now)
        current = {}
        for s in signals:
            existing = current.get(s.key)
            if not existing or (
                s.status == "muted"
                or existing.status != "muted"
                and (s.seen, -s.level) > (existing.seen, -existing.level)
            ):
                current[s.key] = s
        cases = j.cases(source)
        window = Counter(
            item.title
            for item in current.values()
            if item.event
            and item.hint
            and item.status == "firing"
            and 0 <= now - item.start <= 90
            and item.start > cutoff
        )
        for key, s in current.items():
            c = cases.get(key)
            if c and (s.seen < c.signal.seen or c.phase == "closed" and s.start <= c.ended):
                continue
            if not c or c.phase == "closed":
                if s.status == "resolved":
                    continue
                # New deployment and new feeds are quiet until their first
                # successful baseline. Never backfill pre-existing alerts.
                new = bool(
                    cutoff and s.start > cutoff and s.seen >= now - 1200 and s.status == "firing"
                )
                ref = source[0].upper() + "-" + digest(key, s.start)[:10].upper()
                c = Case(s, ref, now, s.start, "open" if new else "baseline", last_seen=now)
                cases[key] = c
            if s.status == "muted":
                j.cancel(c)
                c.phase = "baseline"
            if s.event and s.hint:
                s = replace(
                    s, count=max(c.signal.count, window[s.title] if 0 <= now - s.start <= 90 else 1)
                )
            if c.phase == "open" and s.level < c.signal.level and c.reported:
                c.signal = s
                j.queue(c, "escalation", now)
            c.signal = s
            c.last_seen = now

        for key, c in cases.items():
            if c.phase == "closed":
                continue
            signal = c.signal
            present = key in current
            resolved = present and signal.status == "resolved" if source == "keep" else not present
            if last and (now - last > 120 or j.value(source + "_failure") >= last):
                c.verified = c.absent = 0
            sample = now - c.checked >= 15
            if sample:
                c.absent = c.absent + 1 if resolved else 0
                c.checked = now
            if c.phase == "baseline":
                if c.absent >= 2:
                    c.phase = "closed"
                    c.ended = now
                j.save(c, now)
                continue
            if c.initial.code == "pending":
                c.initial = inspector.inspect(signal, absent=resolved)
                c.latest = c.initial
            if sample:
                if resolved or now != c.opened:
                    c.latest = inspector.inspect(signal, absent=resolved)
                if not resolved or c.latest.healthy is not True:
                    c.verified = 0
                elif source == "keep" or c.latest.sample_at > max(c.proof, c.last_seen):
                    c.proof = c.latest.sample_at
                    c.verified += 1
            if not c.reported:
                c.ai = self.advisor.answer(c, now) if self.advisor else "rules"
                if c.ai or c.verified >= 2:
                    j.queue(c, "analysis", now)
                    c.reported = True
            execution = tasks.get(signal.link)
            if execution and c.reported:
                created, changed, state = execution
                if (
                    c.first <= created <= changed
                    and changed > c.execution_time
                    and changed <= now + 60
                    and state != c.execution
                ):
                    c.execution, c.execution_time = state, changed
                    j.queue(c, "executor", now)
            if c.verified >= 2:
                j.cancel(c, results_only=True)
                j.queue(c, "recovered", now)
                c.phase = "closed"
                c.ended = now
            elif (
                c.reported
                and not c.escalated
                and now - c.opened >= self.escalate_after
                and not (
                    resolved
                    and c.latest.healthy is True
                    and now - c.opened < self.escalate_after + 90
                )
            ):
                j.queue(c, "result", now)
                c.escalated = True
            # An unconfirmed stale case is never called recovered. Bound retained
            # evidence after notifying the on-call group.
            elif (
                c.escalated
                and (c.absent > 0 or source == "keep")
                and now - max(c.opened, signal.seen) > 7 * DAY
            ):
                c.phase = "closed"
                c.ended = now
            j.save(c, now)
