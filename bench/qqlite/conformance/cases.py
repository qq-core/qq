"""Each case starts in a new in-memory database. Every string contains one complete statement."""

_GROUPS = (
    "CREATE TABLE g(id INTEGER PRIMARY KEY, k TEXT, v INTEGER)",
    "INSERT INTO g VALUES(1,'a',2),(2,'a',2),(3,'a',NULL),(4,'b',5),(5,'b',1)",
)
_STORE = (
    "CREATE TABLE stock(k TEXT COLLATE NOCASE PRIMARY KEY, n INTEGER NOT NULL, price REAL)",
    "INSERT INTO stock VALUES('A',1,2.5),('b',2,NULL)",
)
_CHECK = "SELECT k,n,price FROM stock ORDER BY k"

CASES = {
    "cte.recursive": (
        "WITH RECURSIVE t(n,s) AS (VALUES(1,'') UNION ALL SELECT n+1,s||n FROM t WHERE n<6) "
        "SELECT n,s FROM t ORDER BY n DESC LIMIT 3 OFFSET 1",
    ),
    "cte.cycle": (
        "WITH RECURSIVE e(a,b) AS (VALUES (1,2),(2,3),(3,1),(1,4)),"
        "reach(n) AS (VALUES(1) UNION SELECT e.b FROM e JOIN reach ON e.a=reach.n) "
        "SELECT n FROM reach ORDER BY n",
    ),
    "cte.shadow": (
        *_GROUPS,
        "WITH g(id) AS MATERIALIZED (SELECT max(id) FROM main.g), t AS (SELECT id+1 AS n FROM g) "
        "SELECT a.n,b.id FROM t a CROSS JOIN g b",
    ),
    "window.frame": (
        *_GROUPS,
        "SELECT id,sum(v) FILTER(WHERE v IS NOT NULL) OVER w,lag(v,1,-1) OVER w,lead(v) OVER w "
        "FROM g WINDOW w AS (PARTITION BY k ORDER BY id ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) ORDER BY id",
    ),
    "window.peers": (
        *_GROUPS,
        "SELECT id,rank() OVER w,dense_rank() OVER w,sum(v) OVER "
        "(ORDER BY v NULLS LAST GROUPS BETWEEN 1 PRECEDING AND CURRENT ROW EXCLUDE TIES) "
        "FROM g WINDOW w AS (ORDER BY v NULLS LAST) ORDER BY id",
    ),
    "trigger.update": (
        *_STORE,
        "CREATE TABLE log(old_n,new_n)",
        "CREATE TRIGGER changed AFTER UPDATE OF n ON stock WHEN NEW.n <> OLD.n BEGIN "
        "INSERT INTO log VALUES(OLD.n,NEW.n); UPDATE stock SET price=NEW.n*0.25 WHERE k=OLD.k; END",
        "UPDATE stock SET n=n+3 WHERE k='a' RETURNING n,price",
        "UPDATE stock SET n=n WHERE k='B'",
        "SELECT * FROM log ORDER BY rowid",
        _CHECK,
    ),
    "view.instead": (
        *_STORE,
        "CREATE VIEW active(item,qty) AS SELECT k,n FROM stock WHERE n>0",
        "CREATE TRIGGER sold INSTEAD OF DELETE ON active BEGIN UPDATE stock SET n=0 WHERE k=OLD.item; END",
        "DELETE FROM active WHERE item='a'",
        "SELECT item,qty FROM active ORDER BY item",
        _CHECK,
    ),
    "upsert.returning": (
        *_STORE,
        "INSERT INTO stock VALUES('a',7,0.25) ON CONFLICT(k) DO UPDATE SET n=n+excluded.n,"
        "price=coalesce(price,0)+excluded.price RETURNING k,n,price,typeof(price)",
        "INSERT INTO stock VALUES('B',1,NULL) ON CONFLICT(k) DO UPDATE SET n=excluded.n "
        "WHERE excluded.n>stock.n RETURNING k",
        "INSERT INTO stock VALUES('c',3,5) ON CONFLICT DO NOTHING RETURNING *",
        _CHECK,
    ),
    "upsert.partial": (
        "CREATE TABLE p(k,v,live)",
        "CREATE UNIQUE INDEX current ON p(k) WHERE live=1",
        "INSERT INTO p VALUES('a','old',0),('a','new',1)",
        "INSERT INTO p VALUES('a','latest',1) ON CONFLICT(k) WHERE live=1 "
        "DO UPDATE SET v=excluded.v RETURNING k,v",
        "SELECT * FROM p ORDER BY live",
    ),
    "generated.dependency": (
        "CREATE TABLE gen(k TEXT,n INT,code TEXT GENERATED ALWAYS AS (lower(k)) STORED,"
        "tag AS (code||':'||n) VIRTUAL)",
        "CREATE INDEX tags ON gen(tag)",
        "INSERT INTO gen(k,n) VALUES('Tea',2) RETURNING code,tag",
        "UPDATE gen SET n=12 WHERE tag='tea:2' RETURNING tag",
        "SELECT k,tag FROM gen WHERE tag='tea:12'",
    ),
    "collate.precedence": (
        "SELECT 'A' COLLATE NOCASE='a' COLLATE BINARY,'A'='a' COLLATE NOCASE,"
        "'á'='Á' COLLATE NOCASE, 'a ' COLLATE RTRIM='a','a'||char(0)||'z'='a'||char(0)||'y' COLLATE NOCASE",
    ),
    "collate.group": (
        "CREATE TABLE names(v TEXT COLLATE NOCASE)",
        "INSERT INTO names VALUES('a'),('A'),('a '),('A '),('b'),(NULL),(NULL)",
        "SELECT min(v COLLATE BINARY),count(*) FROM names GROUP BY v ORDER BY min(v COLLATE BINARY)",
    ),
    "null.truth": (
        "SELECT NULL IS NULL, NULL=NULL, NOT NULL, 0 AND NULL, 1 OR NULL, 2 NOT IN (1,NULL),"
        "NULL IN (),NULL IS DISTINCT FROM 0, NULL IS NOT DISTINCT FROM NULL, NULLIF(1,1.0),"
        "CASE NULL WHEN NULL THEN 'x' ELSE 'y' END",
    ),
    "affinity.storage": (
        "CREATE TABLE a(v NUMERIC, t TEXT, r REAL, b BLOB)",
        "INSERT INTO a VALUES('3.0e+5',7.00,1,'001'),(' 42 ',x'3000',NULL,13),('0x10',NULL,'x',x'')",
        "SELECT typeof(v),v,typeof(t),t,typeof(r),r,typeof(b),b FROM a ORDER BY rowid",
    ),
    "affinity.compare": (
        "CREATE TABLE a(n INTEGER, t TEXT)",
        "INSERT INTO a VALUES(2,'02')",
        "SELECT n=t, +n=t, n IN ('02'), t IN (n), t IN (SELECT n FROM a), "
        "n BETWEEN '1' AND '11', t BETWEEN 1 AND 11 FROM a",
    ),
    "coercion.boundary": (
        "SELECT CAST('9223372036854775808' AS INTEGER),CAST('-9223372036854775809' AS INTEGER),"
        "CAST('123e5' AS INTEGER),CAST('123e5' AS NUMERIC),CAST('  -2.5e2z' AS REAL),"
        "9223372036854775807+1,-7/3,-7%3,1/0,1.0/0,CAST(x'780079' AS TEXT),x'780079'",
    ),
    "subquery.correlated": (
        *_GROUPS,
        "SELECT a.id,(SELECT b.v FROM g b WHERE b.k=a.k AND b.id<a.id ORDER BY b.id DESC LIMIT 1),"
        "EXISTS(SELECT 1 FROM g c WHERE c.v>a.v) FROM g a ORDER BY a.id",
    ),
    "subquery.rowvalue": (
        *_GROUPS,
        "SELECT id,(k,v) IN (SELECT k,v FROM g WHERE id<>a.id),"
        "(k,v)>(SELECT k,v FROM g WHERE id=1) FROM g a ORDER BY id",
    ),
    "savepoint.shadow": (
        *_STORE,
        "BEGIN",
        "SAVEPOINT a",
        "DELETE FROM stock WHERE k='a'",
        "SAVEPOINT A",
        "UPDATE stock SET n=22",
        "ROLLBACK TO a",
        _CHECK,
        "RELEASE a",
        "ROLLBACK TO a",
        "RELEASE a",
        "COMMIT",
        _CHECK,
    ),
    "savepoint.ddl": (
        "SAVEPOINT outer",
        "CREATE TABLE t(v TEXT)",
        "INSERT INTO t VALUES('a')",
        "SAVEPOINT inner",
        "ALTER TABLE t ADD COLUMN extra INT DEFAULT 2",
        "SELECT * FROM t",
        "ROLLBACK TO inner",
        "RELEASE outer",
        "SELECT * FROM t",
    ),
}
