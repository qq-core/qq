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
    "cte.priority": (
        "WITH RECURSIVE tree(n,d) AS (VALUES(1,0) UNION ALL SELECT n*2+bit,d+1 FROM tree "
        "CROSS JOIN (SELECT 0 AS bit UNION ALL SELECT 1) WHERE d<4 ORDER BY 2 DESC,1 LIMIT 8 OFFSET 1) "
        "SELECT n,d FROM tree ORDER BY n",
    ),
    "cte.correlated": (
        *_GROUPS,
        "WITH totals AS NOT MATERIALIZED (SELECT k,sum(v) AS n FROM g GROUP BY k) "
        "SELECT id,(SELECT n FROM totals WHERE k=x.k),EXISTS(SELECT 1 FROM totals WHERE n=x.v) FROM g x ORDER BY id",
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
    "window.chain": (
        *_GROUPS,
        "SELECT id,first_value(v) OVER w,last_value(v) OVER w,nth_value(v,2) OVER w FROM g "
        "WINDOW p AS (PARTITION BY k),w AS (p ORDER BY id ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING "
        "EXCLUDE CURRENT ROW) ORDER BY id",
    ),
    "window.range": (
        *_GROUPS,
        "SELECT id,count(*) OVER w,sum(v) OVER w FROM g WINDOW w AS "
        "(ORDER BY v DESC NULLS LAST RANGE BETWEEN 3 PRECEDING AND CURRENT ROW EXCLUDE GROUP) ORDER BY id",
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
    "trigger.ignore": (
        *_STORE,
        "CREATE TABLE seen(k)",
        "CREATE TRIGGER gate BEFORE INSERT ON stock BEGIN INSERT INTO seen VALUES(NEW.k); "
        "SELECT CASE WHEN NEW.n<0 THEN RAISE(IGNORE) END; END",
        "INSERT INTO stock VALUES('C',-1,0),('D',3,4)",
        "SELECT k FROM seen ORDER BY k",
        _CHECK,
    ),
    "trigger.recursive": (
        "PRAGMA recursive_triggers=ON",
        "CREATE TABLE t(n INTEGER)",
        "INSERT INTO t VALUES(0)",
        "CREATE TRIGGER bump AFTER UPDATE OF n ON t WHEN NEW.n<4 BEGIN UPDATE t SET n=NEW.n+1; END",
        "UPDATE t SET n=1 RETURNING n",
        "SELECT n,changes(),total_changes() FROM t",
    ),
    "view.instead": (
        *_STORE,
        "CREATE VIEW active(item,qty) AS SELECT k,n FROM stock WHERE n>0",
        "CREATE TRIGGER sold INSTEAD OF DELETE ON active BEGIN UPDATE stock SET n=0 WHERE k=OLD.item; END",
        "DELETE FROM active WHERE item='a'",
        "SELECT item,qty FROM active ORDER BY item",
        _CHECK,
    ),
    "view.update": (
        *_STORE,
        "CREATE VIEW line(item,quantity,cost) AS SELECT k,n,n*coalesce(price,0) FROM stock",
        "CREATE TRIGGER resize INSTEAD OF UPDATE OF quantity ON line BEGIN "
        "UPDATE stock SET n=NEW.quantity WHERE k=OLD.item; END",
        "UPDATE line SET quantity=quantity+2 WHERE item='a'",
        "SELECT * FROM line ORDER BY item",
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
    "upsert.arms": (
        "CREATE TABLE u(k TEXT COLLATE NOCASE UNIQUE, i INTEGER UNIQUE, n INTEGER)",
        "INSERT INTO u VALUES('a',1,10),('b',2,20)",
        "INSERT INTO u VALUES('A',2,3) ON CONFLICT(k) DO UPDATE SET n=n+excluded.n "
        "ON CONFLICT(i) DO UPDATE SET n=-1 RETURNING k,i,n",
        "INSERT INTO u VALUES('c',2,7) ON CONFLICT(k) DO NOTHING ON CONFLICT DO UPDATE SET n=excluded.n RETURNING *",
        "SELECT * FROM u ORDER BY i",
    ),
    "generated.dependency": (
        "CREATE TABLE gen(k TEXT,n INT,code TEXT GENERATED ALWAYS AS (lower(k)) STORED,"
        "tag AS (code||':'||n) VIRTUAL)",
        "CREATE INDEX tags ON gen(tag)",
        "INSERT INTO gen(k,n) VALUES('Tea',2) RETURNING code,tag",
        "UPDATE gen SET n=12 WHERE tag='tea:2' RETURNING tag",
        "SELECT k,tag FROM gen WHERE tag='tea:12'",
    ),
    "generated.unique": (
        "CREATE TABLE items(k TEXT,n INT,code TEXT COLLATE NOCASE AS (lower(k)) UNIQUE,"
        "padded TEXT AS (printf('%04d',n)) STORED) STRICT",
        "INSERT INTO items(k,n) VALUES('Tea','02')",
        "INSERT INTO items(k,n) VALUES('TEA',7) ON CONFLICT(code) DO UPDATE SET n=n+excluded.n RETURNING *",
        "SELECT k,padded,typeof(n) FROM items WHERE code='TEA'",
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
    "affinity.unary": (
        "CREATE TABLE t(x NUMERIC,y TEXT)",
        "INSERT INTO t VALUES (1,'01'),(2,'2.0'),(NULL,'3'),('z','z')",
        "SELECT x=y,+x=y,x=+y,+x=+y,x IN (y),y IN (x),y IN (SELECT x FROM t) FROM t ORDER BY rowid",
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
    "subquery.offset": (
        *_GROUPS,
        "SELECT a.id,EXISTS(SELECT 1 FROM g b WHERE a.k=b.k AND b.v IS NOT NULL LIMIT 1 OFFSET 1),"
        "(SELECT b.v FROM g b WHERE a.k=b.k ORDER BY id DESC LIMIT 1 OFFSET 2),"
        "(a.k,a.v) NOT IN (SELECT k,v FROM g WHERE id<a.id) FROM g a ORDER BY a.id",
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
    "savepoint.deferred": (
        "PRAGMA foreign_keys=ON",
        "CREATE TABLE parent(id INTEGER PRIMARY KEY)",
        "CREATE TABLE child(p REFERENCES parent DEFERRABLE INITIALLY DEFERRED)",
        "BEGIN",
        "SAVEPOINT nested",
        "INSERT INTO child VALUES(7)",
        "RELEASE nested",
        "INSERT INTO parent VALUES(7)",
        "COMMIT",
        "SELECT child.p,parent.id FROM child LEFT JOIN parent ON child.p=parent.id",
    ),
    "savepoint.conflict": (
        *_STORE,
        "SAVEPOINT root",
        "INSERT OR IGNORE INTO stock VALUES('A',0,0),('c',5,7)",
        "SELECT changes(),last_insert_rowid()",
        "ROLLBACK TO root",
        "SELECT changes(),last_insert_rowid()",
        "RELEASE root",
        _CHECK,
    ),
    "join.full_using": (
        "CREATE TABLE l(k TEXT COLLATE NOCASE, x)",
        "CREATE TABLE r(k TEXT, y)",
        "INSERT INTO l VALUES ('a',1),('b',2),(NULL,3)",
        "INSERT INTO r VALUES ('A',4),('c',5),(NULL,6)",
        "SELECT k,l.k,r.k,x,y FROM l FULL OUTER JOIN r USING(k) ORDER BY x,y",
    ),
}
