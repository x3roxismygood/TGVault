import time
from contextvars import ContextVar
from dataclasses import dataclass, field

from .catalog import BLOCK, meta

current_download = ContextVar("current_download", default=None)


@dataclass
class Download:
    key: str
    size: int
    overhead: int = 0
    received: int = 0
    sent: int = 0
    state: str = "downloading"
    error: str = ""
    updated: float = field(default_factory=time.monotonic)
    tasks: set = field(default_factory=set)

    def logical(self, offset):
        blocks, tail = divmod(offset, BLOCK + self.overhead)
        return min(self.size, blocks * BLOCK + max(0, tail - self.overhead))

    def status(self):
        return {
            "received": self.received,
            "sent": self.sent,
            "state": self.state,
            "error": self.error,
        }

    def cancel(self):
        self.state = "cancelled"
        for task in self.tasks:
            task.cancel()

    def fail(self, reason):
        self.state = "error"
        self.error = reason

    def receiving(self, count):
        self.received = min(self.size, self.received + count)
        self.updated = time.monotonic()


def upload_progress(gw, uid, overhead):
    status = gw.upload_status(uid)
    if status.get("expired"):
        return status
    db = gw.db
    if status.get("complete"):
        row = db.execute(
            """SELECT r.key,coalesce(v.size,o.size)
                       FROM td_receipts r JOIN td_objects o USING(key)
                       LEFT JOIN td_private v USING(key) WHERE r.upload=?""",
            (uid,),
        ).fetchone()
        if not row:
            return {"expired": True}
        key, total = row
    else:
        from .files import BLOCK

        key, count = db.execute(
            """SELECT u.key,coalesce(p.received,0)
                                FROM td_uploads u LEFT JOIN td_progress p USING(key)
                                WHERE u.id=?""",
            (uid,),
        ).fetchone()
        total = 0
        if count:
            last = db.execute(
                "SELECT size FROM td_parts WHERE key=? ORDER BY num DESC LIMIT 1",
                (key,),
            ).fetchone()
            total = (count - 1) * BLOCK + last[0] - overhead
    pending = 0
    queued = sending = retry = 0
    error = ""
    current = getattr(gw.remote, "sending", None)
    # El índice parcial solo recorre la cola, incluso en archivos de millones de bloques.
    for local, size, problem, until in db.execute(
        """SELECT local,size,error,retry
        FROM td_parts INDEXED BY spool WHERE local IS NOT NULL AND key=?""",
        (key,),
    ):
        pending += 1
        queued += size - overhead
        if current and current[0] == local:
            sending = max(0, min(size, current[1]) - overhead)
        if problem in ("Corrupt", "Mismatch"):
            error = "corrupt"
        elif until:
            retry = max(retry, until)
    if pending and not error:
        retry = max(retry, int(meta(db, "wait_until", 0)))
        if gw.remote is None:
            error = "offline"
    status.update(
        server=total,
        confirmed=max(0, total - queued),
        sending=sending,
        pending=pending,
        retry=max(0, retry - int(time.time())),
        error=error,
    )
    return status
