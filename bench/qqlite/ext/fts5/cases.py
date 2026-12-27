"""FTS5 content, posting lists and rank as observed through SQL."""

_BOOKS = (
    "CREATE VIRTUAL TABLE books USING fts5(title, body)",
    "INSERT INTO books(rowid,title,body) VALUES "
    "(7,'Red maps','red red red blue road'),"
    "(-3,'Blue sky','green red map road'),"
    "(0,'Red sky','maple green road'),"
    "(5,'Sky','red blue red blue road'),"
    "(9,'Green','blue road map'),"
    "(4,'Atlas',''),"
    "(2,NULL,NULL)",
)
_RANK = "SELECT rowid,bm25(books),bm25(books,5.0,0.25) FROM books WHERE books MATCH 'red OR road' ORDER BY rowid"
_ACCENTS = (
    "INSERT INTO words(rowid,body) VALUES "
    "(1,'Café CAFÉ cafe\u0301'),(2,'cafe CAFETERIA'),(3,'cáñón hội'),(4,'cAFe! ho\u0323\u0302i')"
)


_DOCS = (
    "CREATE VIRTUAL TABLE docs USING fts5(body)",
    "INSERT INTO docs VALUES ('red green blue sky'),('red red green blue'),"
    "('a red green blue sky b'),('green blue'),('plain')",
)

CASES = {
    "fts5.rank": (
        *_BOOKS,
        _RANK,
        "SELECT rowid,bm25(books) FROM books WHERE books MATCH 'red OR (blue AND sky)' ORDER BY rowid",
        "SELECT rowid,bm25(books) FROM books WHERE books MATCH 'map* OR sky' ORDER BY bm25(books),rowid",
    ),
    "fts5.rank_config": (
        *_BOOKS,
        "SELECT rowid,rank FROM books('map* OR sky') ORDER BY rank,rowid",
        "SELECT rowid,rank FROM books WHERE books MATCH 'sky OR road' "
        "AND rank MATCH 'bm25(2.0, 0.0)' ORDER BY rank,rowid",
    ),
    "fts5.phrase": (
        *_BOOKS,
        """SELECT rowid,bm25(books) FROM books WHERE books MATCH '"red blue"' ORDER BY rowid""",
        "SELECT rowid FROM books WHERE books MATCH 'red + map*' ORDER BY rowid",
        "SELECT rowid FROM books WHERE books MATCH 'body : ^red' ORDER BY rowid",
        "SELECT rowid FROM books WHERE books MATCH '^blue + road' ORDER BY rowid",
        "SELECT rowid FROM books WHERE books MATCH 'sky + green' ORDER BY rowid",
    ),
    "fts5.boolean": (
        *_BOOKS,
        "SELECT rowid FROM books WHERE books MATCH 'red OR green AND sky' ORDER BY rowid",
        "SELECT rowid FROM books WHERE books MATCH '(red OR green) AND sky' ORDER BY rowid",
        "SELECT rowid FROM books WHERE books MATCH 'road NOT red blue' ORDER BY rowid",
        "SELECT rowid FROM books WHERE books MATCH 'road NOT red AND blue' ORDER BY rowid",
        "SELECT rowid FROM books WHERE books MATCH 'title:(red OR blue) AND -title:map*' ORDER BY rowid",
        "SELECT rowid FROM books WHERE books MATCH '{title body}: (title:red NOT body:blue)' ORDER BY rowid",
    ),
    "fts5.column": (
        *_BOOKS,
        "SELECT rowid FROM books WHERE title MATCH 'sky' ORDER BY rowid",
        "SELECT rowid FROM books WHERE body MATCH 'sky' ORDER BY rowid",
        "SELECT rowid FROM books WHERE title MATCH 'sky' AND body MATCH 'red' ORDER BY rowid",
        "SELECT rowid FROM books WHERE books MATCH 'title: (body:green OR maps)' ORDER BY rowid",
    ),
    "fts5.near": (
        *_BOOKS,
        "SELECT rowid,bm25(books) FROM books WHERE books MATCH 'NEAR(red blue, 0)' ORDER BY rowid",
        "SELECT rowid FROM books WHERE books MATCH 'NEAR(map* road, 1)' ORDER BY rowid",
        """SELECT rowid FROM books WHERE books MATCH 'NEAR("red blue" road, 0)' ORDER BY rowid""",
        "SELECT rowid FROM books WHERE books MATCH 'NEAR(green map* road, 2)' ORDER BY rowid",
    ),
    "fts5.highlight": (
        *_BOOKS,
        """SELECT rowid,highlight(books,1,'[',']') FROM books WHERE books MATCH '"red red" OR sky' ORDER BY rowid""",
        "SELECT rowid,snippet(books,-1,'<','>','...',3) FROM books WHERE books MATCH 'road OR sky' ORDER BY rowid",
        "INSERT INTO books(rowid,title,body) VALUES (11,'Glossary','étoile, café — cafe\u0301!')",
        "SELECT rowid,highlight(books,1,'[',']') FROM books WHERE books MATCH 'cafe' ORDER BY rowid",
    ),
    "fts5.update": (
        *_BOOKS,
        _RANK,
        "UPDATE books SET rowid=12,body='sea and sand' WHERE rowid=7",
        "DELETE FROM books WHERE rowid=-3",
        "INSERT OR REPLACE INTO books(rowid,title,body) VALUES (9,'Red sea','vast ocean')",
        "SELECT rowid,title FROM books WHERE books MATCH 'blue OR sea' ORDER BY rowid",
        _RANK,
        "SAVEPOINT edit",
        "DELETE FROM books WHERE books MATCH 'red'",
        _RANK,
        "ROLLBACK TO edit",
        "RELEASE edit",
        _RANK,
    ),
    "fts5.unicode61": (
        "CREATE VIRTUAL TABLE words USING fts5(body)",
        _ACCENTS,
        "SELECT rowid FROM words WHERE words MATCH 'CAFE' ORDER BY rowid",
        "SELECT rowid FROM words WHERE words MATCH 'hoi' ORDER BY rowid",
        "SELECT rowid FROM words WHERE words MATCH 'canon' ORDER BY rowid",
    ),
    "fts5.diacritics": (
        "CREATE VIRTUAL TABLE words USING fts5(body, tokenize='unicode61 remove_diacritics 2')",
        _ACCENTS,
        "SELECT rowid FROM words WHERE words MATCH 'hoi' ORDER BY rowid",
    ),
    "fts5.ascii": (
        "CREATE VIRTUAL TABLE words USING fts5(body, tokenize='ascii', prefix='2 3')",
        _ACCENTS,
        "SELECT rowid FROM words WHERE words MATCH 'cafe' ORDER BY rowid",
        "SELECT rowid,highlight(words,0,'[',']') FROM words WHERE words MATCH 'Café' ORDER BY rowid",
        "SELECT rowid,bm25(words) FROM words WHERE words MATCH 'caf*' ORDER BY rowid",
    ),
    "fts5.porter": (
        "CREATE VIRTUAL TABLE words USING fts5(body, tokenize='porter unicode61')",
        "INSERT INTO words VALUES ('Run through the park'),('She is running'),('RUNS!'),('runner')",
        "SELECT rowid,highlight(words,0,'[',']') FROM words WHERE words MATCH 'runs' ORDER BY rowid",
    ),
    "fts5.trigram": (
        "CREATE VIRTUAL TABLE words USING fts5(body, tokenize='trigram')",
        "INSERT INTO words VALUES ('Workshops'),('a SHOP'),('shopping'),('ship'),('shopshop')",
        "SELECT rowid FROM words WHERE words MATCH 'sh' ORDER BY rowid",
        "SELECT rowid,highlight(words,0,'[',']') FROM words WHERE words MATCH 'shop' ORDER BY rowid",
        "SELECT rowid FROM words WHERE body LIKE '%hop%' ORDER BY rowid",
    ),
    "fts5.vocabulary": (
        *_BOOKS,
        "CREATE VIRTUAL TABLE terms USING fts5vocab(books, 'row')",
        "CREATE VIRTUAL TABLE positions USING fts5vocab(books, 'instance')",
        "SELECT term,doc,cnt FROM terms ORDER BY term",
        "SELECT term,doc,col,offset FROM positions WHERE term='red' ORDER BY doc,col,offset",
        "DELETE FROM books WHERE rowid=7",
        "SELECT term,doc,cnt FROM terms WHERE term IN ('red','maps') ORDER BY term",
    ),
    "fts5.external": (
        "CREATE TABLE articles(id INTEGER PRIMARY KEY, text TEXT)",
        "INSERT INTO articles VALUES (2,'early news'),(8,'late news')",
        "CREATE VIRTUAL TABLE search USING fts5(text,content='articles',content_rowid='id')",
        "SELECT rowid,text FROM search WHERE search MATCH 'news' ORDER BY rowid",
        "INSERT INTO search(search) VALUES ('rebuild')",
        "SELECT rowid,text FROM search WHERE search MATCH 'news' ORDER BY rowid",
        "INSERT INTO search(search,rowid,text) VALUES ('delete',2,'early news')",
        "UPDATE articles SET text='evening paper' WHERE id=2",
        "INSERT INTO search(rowid,text) SELECT id,text FROM articles WHERE id=2",
        "SELECT rowid,text FROM search WHERE search MATCH 'news' ORDER BY rowid",
        "SELECT rowid,text FROM search WHERE search MATCH 'paper' ORDER BY rowid",
    ),
    "fts5.contentless": (
        "CREATE VIRTUAL TABLE terms USING fts5(k,v,content='',contentless_delete=1)",
        "INSERT INTO terms(rowid,k,v) VALUES (3,'item','table'),(4,'item','chair')",
        "SELECT rowid,k,v FROM terms WHERE terms MATCH 'item' ORDER BY rowid",
        "DELETE FROM terms WHERE rowid=3",
        "UPDATE terms SET k='stock',v='desk' WHERE rowid=4",
        "SELECT rowid FROM terms WHERE terms MATCH 'item' ORDER BY rowid",
        "SELECT rowid FROM terms WHERE terms MATCH 'desk' ORDER BY rowid",
    ),
    "fts5.rank_aux": (
        *_DOCS,
        "SELECT rowid,rank FROM docs WHERE docs MATCH 'red' "
        "AND rank MATCH 'highlight(0, ''['', '']'')' ORDER BY rowid",
    ),
    "fts5.trigram_edges": (
        "CREATE VIRTUAL TABLE grams USING fts5(body,tokenize='trigram')",
        "INSERT INTO grams VALUES ('abcdef'),('abc def'),('abcdefghi'),('abcabc'),('xxabcdefyy')",
        "SELECT rowid,highlight(grams,0,'[',']') FROM grams('abc OR def OR ghi') ORDER BY rowid",
        "SELECT rowid,highlight(grams,0,'[',']') FROM grams('abcd OR defg') ORDER BY rowid",
    ),
    "fts5.overlap_window": (
        *_DOCS,
        "SELECT rowid,highlight(docs,0,'[',']'),snippet(docs,0,'[',']','...',2) "
        """FROM docs('"red green blue" OR "green blue sky"') ORDER BY rowid""",
        "SELECT rowid,highlight(docs,0,'[',']'),snippet(docs,0,'[',']','...',3) "
        """FROM docs('NEAR("red green" "green blue",0)') ORDER BY rowid""",
    ),
    "fts5.sentence_window": (
        "CREATE VIRTUAL TABLE docs USING fts5(body)",
        "INSERT INTO docs VALUES ('a. red fox c d'),('a: red fox c d'),('a! red fox c d'),"
        "('a? red fox c d'),('a. Red fox c d. Red fox')",
        "SELECT rowid,snippet(docs,0,'[',']','...',3) FROM docs('red OR fox') ORDER BY rowid",
    ),
    "fts5.reduced_vocab": (
        "CREATE VIRTUAL TABLE docs USING fts5(title,body,detail=column,columnsize=0)",
        "INSERT INTO docs VALUES ('Tea tea','iced tea'),('Tea','cup'),('cup','tea tea tea')",
        "CREATE VIRTUAL TABLE v USING fts5vocab(docs,'col')",
        "CREATE VIRTUAL TABLE p USING fts5vocab(docs,'instance')",
        "SELECT term,col,doc,cnt FROM v ORDER BY term,col",
        "SELECT term,doc,col,offset FROM p WHERE term='tea' ORDER BY doc,col",
        "SELECT rowid,highlight(docs,1,'[',']'),bm25(docs) FROM docs('body:tea') ORDER BY rowid",
    ),
    "fts5.delete_setting": (
        "CREATE VIRTUAL TABLE docs USING fts5(body)",
        "INSERT INTO docs VALUES('rose iris'),('iris oak')",
        "INSERT INTO docs(docs,rank) VALUES('secure-delete',1)",
        "UPDATE docs SET body='rose oak' WHERE rowid=1",
        "SELECT rowid,body FROM docs WHERE docs MATCH 'iris' ORDER BY rowid",
        "INSERT INTO docs(docs,rank) VALUES('secure-delete',0)",
        "INSERT INTO docs(docs) VALUES('rebuild')",
        "SELECT rowid,body FROM docs WHERE docs MATCH 'oak' ORDER BY rowid",
    ),
}
