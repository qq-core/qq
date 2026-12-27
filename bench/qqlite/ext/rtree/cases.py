"""RTree coordinates, inclusive edges and index maintenance as observed through SQL."""

_SCENE = (
    "CREATE VIRTUAL TABLE boxes USING rtree(id, x0,x1, y0,y1)",
    "INSERT INTO boxes VALUES "
    "(8,-3,-1,-1,2),(0,-1,1,-1,1),(-5,0,0,0,0),(3,1,4,1,2),(4,2,4,3,4),(6,-2,2,-2,-1)",
)
_CROSS = "SELECT id FROM boxes WHERE x0<=1 AND x1>=-1 AND y0<=1 AND y1>=-1 ORDER BY id"
_SHAPE = "SELECT id,x0,x1,y0,y1 FROM boxes ORDER BY id"


CASES = {
    "rtree.overlap": (
        *_SCENE,
        "INSERT INTO boxes VALUES (10,-0.75,-0.25,0.25,0.75),(11,-2,-0.5,0.25,0.75)",
        _CROSS,
        "SELECT id FROM boxes WHERE x0<1 AND x1>-1 AND y0<1 AND y1>-1 ORDER BY id",
        "SELECT id FROM boxes WHERE x0>=-1 AND x1<=1 AND y0>=-1 AND y1<=1 ORDER BY id",
        "SELECT id FROM boxes WHERE x0<=0 AND x1>=0 AND y0<=0 AND y1>=0 ORDER BY id",
        "SELECT id FROM boxes WHERE x0<=NULL ORDER BY id",
        "SELECT id FROM boxes WHERE id IN (3,-5,0,99) AND y0<1 ORDER BY id DESC",
    ),
    "rtree.join": (
        *_SCENE,
        "SELECT a.id,b.id FROM boxes a JOIN boxes b ON a.id<b.id AND a.x0<=b.x1 AND a.x1>=b.x0 "
        "AND a.y0<=b.y1 AND a.y1>=b.y0 ORDER BY a.id,b.id",
    ),
    "rtree.rounding": (
        "CREATE VIRTUAL TABLE bounds USING rtree(id,lo,hi)",
        "INSERT INTO bounds VALUES (1,0.1,0.1),(2,-0.1,-0.1),(3,0.125,0.125),"
        "(4,16777217,16777217),(5,-16777217,-16777217),(6,0.1,0.125)",
        "SELECT id,lo,hi FROM bounds ORDER BY id",
        "SELECT id FROM bounds WHERE lo>=0.1 AND hi<=0.125 ORDER BY id",
        "SELECT id FROM bounds WHERE lo<=0.1 AND hi>=0.1 ORDER BY id",
        "SELECT id FROM bounds WHERE lo<=-0.1 AND hi>=-0.1 ORDER BY id",
        "SELECT id FROM bounds WHERE lo<16777217 AND hi>16777217 ORDER BY id",
    ),
    "rtree.i32": (
        "CREATE VIRTUAL TABLE ticks USING rtree_i32(id,start,stop)",
        "INSERT INTO ticks VALUES (11,-2147483648,2147483647),(12,16777217,16777217),"
        "(13,-8.75,0.75),(14,'22',29),(15,0,0)",
        "SELECT id,start,stop FROM ticks ORDER BY id",
        "SELECT id FROM ticks WHERE start<=16777216 AND stop>=16777216 ORDER BY id",
        "SELECT id FROM ticks WHERE start<=16777217 AND stop>=16777217 ORDER BY id",
        "SELECT id FROM ticks WHERE start<=-8.5 AND stop>=-8.5 ORDER BY id",
    ),
    "rtree.auxiliary": (
        "CREATE VIRTUAL TABLE sites USING rtree(id,lo,hi,+name TEXT,+payload BLOB)",
        "INSERT INTO sites VALUES (5,0,2,'west',X'0001FF'),(2,2,4,'east',NULL),(9,3,5,NULL,X'')",
        "SELECT rowid,id,name,payload FROM sites WHERE lo<=3 AND hi>=2 ORDER BY rowid",
        "UPDATE sites SET name='far east' WHERE id=2",
        "UPDATE sites SET lo=2.5,hi=4.5 WHERE id=5",
        "INSERT OR REPLACE INTO sites VALUES (9,-1,1,'home',X'00')",
        "SELECT id,lo,hi,name,payload FROM sites ORDER BY id",
    ),
    "rtree.mutation": (
        *_SCENE,
        "UPDATE boxes SET id=11,x0=0,x1=0,y0=1,y1=1 WHERE id=4",
        "INSERT OR REPLACE INTO boxes VALUES (8,2,5,2,5)",
        "DELETE FROM boxes WHERE id=0",
        _CROSS,
        "SAVEPOINT edit",
        "DELETE FROM boxes WHERE x0<1",
        "INSERT INTO boxes VALUES (0,-5,6,0,0)",
        _CROSS,
        "ROLLBACK TO edit",
        "RELEASE edit",
        _SHAPE,
        _CROSS,
    ),
    "rtree.ignore": (
        *_SCENE,
        "INSERT OR IGNORE INTO boxes VALUES (8,0,1,0,1)",
        "INSERT OR IGNORE INTO boxes VALUES (13,3,-3,0,1)",
        "UPDATE OR IGNORE boxes SET y1=-10 WHERE id=3",
        _SHAPE,
    ),
    "rtree.dimensions": (
        "CREATE VIRTUAL TABLE cells USING rtree(id,x0,x1,y0,y1,z0,z1,t0,t1,r0,r1)",
        "INSERT INTO cells VALUES (1,0,1,0,1,0,1,0,1,0,1),(2,0,1,0,1,0,1,0,1,2,3),"
        "(3,0,1,0,1,0,1,-1,0,2,3),(4,0,1,0,1,2,3,0,1,2,3)",
        "SELECT id FROM cells WHERE z1<=1 AND t0<=1 AND t1>=1 AND r0<=2 AND r1>=2 ORDER BY id",
        "SELECT id FROM cells WHERE t1=0 OR r1<2 ORDER BY id",
    ),
    "rtree.split": (
        "CREATE VIRTUAL TABLE grid USING rtree_i32(id,x0,x1,y0,y1)",
        "WITH RECURSIVE n(i) AS (VALUES(0) UNION ALL SELECT i+1 FROM n WHERE i<152) "
        "INSERT INTO grid SELECT i,i%17,i%17+1,i/17,i/17+1 FROM n",
        "SELECT count(*),sum(id) FROM grid WHERE x0<=6 AND x1>=4 AND y0<=5 AND y1>=3",
        "DELETE FROM grid WHERE x0<14",
        "UPDATE grid SET x0=x0-14,x1=x1-14",
        "INSERT INTO grid VALUES (200,0,1,1,9)",
        "SELECT id FROM grid WHERE x0<=1 AND x1>=0 AND y0<=7 AND y1>=5 ORDER BY id",
        "SELECT count(*),sum(id),min(x0),max(x1),min(y0),max(y1) FROM grid",
    ),
    "rtree.id_alias": (
        "CREATE VIRTUAL TABLE places USING rtree(id,lo,hi,+label TEXT)",
        "INSERT INTO places(rowid,lo,hi,label) VALUES (8,1,2,'via rowid')",
        "INSERT INTO places(rowid,id,lo,hi,label) VALUES (20,11,3,4,'both')",
        "INSERT INTO places(lo,hi,label) VALUES (5,6,'generated')",
        "SELECT rowid,id,lo,hi,label FROM places ORDER BY id",
        "UPDATE places SET rowid=42 WHERE label='generated'",
        "UPDATE places SET id=NULL WHERE label='via rowid'",
        "SELECT rowid,id,lo,hi,label FROM places ORDER BY id",
        "SELECT rtreecheck('places')",
    ),
    "rtree.mixed_keys": (
        "CREATE VIRTUAL TABLE bands USING rtree_i32(id,lo,hi)",
        "INSERT INTO bands VALUES (-9007199254740993,0,2),(1,1,2),(9007199254740992,2,4),(9007199254740993,2,5)",
        "SELECT rowid,id FROM bands WHERE id IN (1,'01',1.0,9007199254740993.0,'9007199254740993',NULL) ORDER BY id",
        "SELECT rowid,id FROM bands WHERE rowid IN ('-9007199254740993',9007199254740992.0,9007199254740993) "
        "AND lo IN (0,2.0,'2') ORDER BY id",
        "SELECT id FROM bands WHERE lo BETWEEN '1' AND '2' AND hi IN ('2',4.0,4.5,X'35') ORDER BY id",
    ),
    "rtree.input_types": (
        "CREATE VIRTUAL TABLE events USING rtree_i32(id,lo,hi,+tag INTEGER)",
        "INSERT INTO events VALUES (1,NULL,NULL,'002'),(2,'5e1','80',12.5),"
        "(3,'-7.8','9.3',X'00FF'),(4,'0x10','17',NULL),(5,2.9,3.1,8)",
        "SELECT id,lo,hi,typeof(tag),tag FROM events ORDER BY id",
        "UPDATE events SET lo=lo+0.75,hi=hi+1.75 WHERE id>1",
        "SELECT id,lo,hi,typeof(tag),tag FROM events ORDER BY id",
    ),
}
