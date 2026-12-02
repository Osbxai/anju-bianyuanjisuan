"""PostgreSQL role heartbeats and leased work queue."""

from uuid import uuid4

from device_agent.device_service import ServiceError


class CloudStore:
    def __init__(self, dsn, pool_size=3):
        if pool_size < 3:
            raise ServiceError("INVALID_POOL", "Cloud roles require at least three connections")
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        self.pool = ConnectionPool(
            dsn, min_size=3, max_size=pool_size, kwargs={"row_factory": dict_row}, open=True
        )
        self.pool.wait(timeout=10)
        with self.pool.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS cloud_roles(
                id TEXT PRIMARY KEY,role TEXT NOT NULL,heartbeat TIMESTAMPTZ NOT NULL DEFAULT now())""")
            db.execute("""CREATE TABLE IF NOT EXISTS cloud_runs(
                id TEXT PRIMARY KEY,idem TEXT UNIQUE NOT NULL,payload JSONB NOT NULL,config_revision TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',owner TEXT,lease_until TIMESTAMPTZ,
                result JSONB,created_at TIMESTAMPTZ NOT NULL DEFAULT now(),finished_at TIMESTAMPTZ)""")

    def heartbeat(self, identity, role):
        with self.pool.connection() as db:
            db.execute(
                """INSERT INTO cloud_roles VALUES(%s,%s,now()) ON CONFLICT(id)
                DO UPDATE SET heartbeat=now(),role=excluded.role""",
                (identity, role),
            )

    def enqueue(self, key, payload, revision):
        from psycopg.types.json import Jsonb

        with self.pool.connection() as db:
            db.execute(
                """INSERT INTO cloud_runs(id,idem,payload,config_revision) VALUES(%s,%s,%s,%s)
                ON CONFLICT(idem) DO NOTHING""",
                (uuid4().hex, key, Jsonb(payload), revision),
            )
            row = db.execute("SELECT * FROM cloud_runs WHERE idem=%s", (key,)).fetchone()
            def semantic(value):
                if "configurationDigest" in value:
                    return {k: v for k, v in value.items() if k != "configurationSnapshot"}
                return value
            if semantic(row["payload"]) != semantic(payload) or row["config_revision"] != revision:
                raise ServiceError(
                    "IDEMPOTENCY_CONFLICT", "Key reused with different run configuration", 409
                )
            return row

    def claim(self, owner):
        with self.pool.connection() as db:
            return db.execute(
                """UPDATE cloud_runs SET status='running',owner=%s,lease_until=now()+interval '30 seconds'
                WHERE id=(SELECT id FROM cloud_runs WHERE status='queued' ORDER BY created_at
                          FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING *""",
                (owner,),
            ).fetchone()

    def renew(self, rid, owner):
        with self.pool.connection() as db:
            return (
                db.execute(
                    """UPDATE cloud_runs SET lease_until=now()+interval '30 seconds'
                WHERE id=%s AND owner=%s AND status='running' AND lease_until>now()""",
                    (rid, owner),
                ).rowcount
                == 1
            )

    def settle(self, rid, owner, result, success):
        from psycopg.types.json import Jsonb

        with self.pool.connection() as db:
            changed = db.execute(
                """UPDATE cloud_runs SET status=%s,result=%s,finished_at=now()
                WHERE id=%s AND owner=%s AND status='running' AND lease_until>now()""",
                ("completed" if success else "failed", Jsonb(result), rid, owner),
            ).rowcount
            if not changed:
                raise ServiceError("LEASE_LOST", "Worker no longer owns run", 409)

    def reconcile(self):
        with self.pool.connection() as db:
            return db.execute("""UPDATE cloud_runs SET status='failed',
                result='{"code":"LEASE_EXPIRED"}'::jsonb,finished_at=now()
                WHERE status='running' AND lease_until<=now()""").rowcount

    def cleanup(self):
        with self.pool.connection() as db:
            return db.execute("""DELETE FROM cloud_runs WHERE status IN ('completed','failed')
                AND finished_at<now()-interval '1 hour'""").rowcount

    def close(self):
        self.pool.close()

    def get(self, rid):
        with self.pool.connection() as db:
            row = db.execute("SELECT * FROM cloud_runs WHERE id=%s", (rid,)).fetchone()
        if row is None:
            raise ServiceError("NOT_FOUND", "Cloud run not found", 404)
        return row

    def roles(self):
        with self.pool.connection() as db:
            return db.execute("""SELECT id,role,heartbeat,heartbeat>now()-interval '30 seconds' AS active
                FROM cloud_roles ORDER BY role,id""").fetchall()
