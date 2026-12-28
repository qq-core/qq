"""Cases that compare typed rows across a failed statement on the same connection."""

VALUE = "SELECT id,v FROM t ORDER BY id"
EVENTS = "SELECT k,id,n FROM log ORDER BY rowid"
LOG = "CREATE TABLE log(k TEXT,id INT,n INT)"


def trigger(policy):
    sql = (
        "CREATE TABLE t(id INTEGER PRIMARY KEY,v INT)", LOG,
        "CREATE TRIGGER stop BEFORE INSERT ON t BEGIN "
        "INSERT INTO log VALUES('seen',new.id,new.v); "
        f"SELECT CASE WHEN new.v<0 THEN raise({policy},'negative') END; END",
        "BEGIN", "INSERT INTO t VALUES(8,2)", "SAVEPOINT s",
        "INSERT INTO t VALUES(1,2),(2,-1),(3,4) RETURNING id,v",
        VALUE, EVENTS, "ROLLBACK TO s", "RELEASE s", "COMMIT", VALUE, EVENTS,
    )
    errors = ((7, "step", 19),)
    if policy == "ROLLBACK":
        errors += ((10, "step", 1), (11, "step", 1), (12, "step", 1))
    return sql, errors


# Error entries contain the one-based statement number, phase and primary result code.
CASES = {
    "coercion.partial_read": (
        (
            "CREATE TABLE t(id INTEGER PRIMARY KEY,v INT)",
            "INSERT INTO t VALUES(1,-2),(2,-9223372036854775808),(3,-4)",
            "SELECT id,abs(v) FROM t ORDER BY id", VALUE,
        ),
        ((3, "step", 1),),
    ),
    "trigger.raise_fail_returning": trigger("FAIL"),
    "trigger.raise_abort_returning": trigger("ABORT"),
    "trigger.raise_rollback_returning": trigger("ROLLBACK"),
    "upsert.abort_over_outer_fail": (
        (
            "CREATE TABLE t(id INTEGER PRIMARY KEY,v INT UNIQUE)", "INSERT INTO t VALUES(1,5)", LOG,
            "CREATE TRIGGER record_new AFTER UPDATE ON t BEGIN INSERT INTO log VALUES('updated',new.id,new.v); END",
            "SAVEPOINT s", "INSERT INTO t VALUES(2,9)", "SAVEPOINT s",
            "INSERT OR FAIL INTO t VALUES(3,2),(2,5) ON CONFLICT(id) DO UPDATE SET v=excluded.v RETURNING id,v",
            VALUE, EVENTS, "ROLLBACK TO s", "RELEASE s", "ROLLBACK TO s", "RELEASE s", VALUE, EVENTS,
        ),
        ((8, "step", 19),),
    ),
    "savepoint.release_deferred_repair": (
        (
            "PRAGMA foreign_keys=ON", "CREATE TABLE p(k INT PRIMARY KEY)",
            "CREATE TABLE c(k INT REFERENCES p DEFERRABLE INITIALLY DEFERRED)",
            "SAVEPOINT s", "INSERT INTO c VALUES(7)", "RELEASE s", "SELECT count(*) FROM c",
            "INSERT INTO p VALUES(7)", "RELEASE s", "INSERT INTO c VALUES(8)", "SELECT k FROM c ORDER BY k",
        ),
        ((6, "step", 19), (10, "step", 19)),
    ),
    "view.prepare_after_drop": (
        (
            "CREATE TABLE t(id INTEGER PRIMARY KEY,v BLOB)", "INSERT INTO t VALUES(1,x'00ff')",
            "CREATE VIEW visible AS SELECT id,v FROM t", "SAVEPOINT s", "DROP TABLE t", "SELECT id,v FROM visible",
            "ROLLBACK TO s", "SELECT id,v FROM visible", "RELEASE s",
        ),
        ((6, "prepare", 1),),
    ),
}
