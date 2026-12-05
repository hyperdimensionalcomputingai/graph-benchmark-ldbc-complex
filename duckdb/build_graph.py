"""
Load the LDBC SNB SF1 CSV files into DuckDB tables and define a SQL/PGQ property graph
over them with the DuckPGQ community extension.

Node and relationship tables follow ladybugdb/etl/schema.cypher. Because SQL/PGQ vertex
tables cannot carry two labels, posts and comments are also materialised together as
Message, with message-level edge tables (messageHasCreator, messageIsLocatedIn, likes,
replyOf) for the queries that match either kind of message.
"""

from pathlib import Path

import duckdb

DB_PATH = Path(__file__).with_name("ldbc_snb_sf1.duckdb")
CSV_DIR = Path(__file__).parent.parent / "csv"
# Keep DuckPGQ next to the database rather than in ~/.duckdb
EXTENSION_DIR = Path(__file__).with_name(".extensions")

# CSV timestamps look like 2010-02-14T15:32:10.447+0000; they are stored as naive UTC.
TS = "TIMESTAMPTZ"

# table name -> (csv file, [(column, type)])
NODES: dict[str, tuple[str, list[tuple[str, str]]]] = {
    "Person": ("dynamic/person_0_0.csv", [
        ("id", "BIGINT"), ("firstName", "VARCHAR"), ("lastName", "VARCHAR"), ("gender", "VARCHAR"),
        ("birthday", "DATE"), ("creationDate", TS), ("locationIP", "VARCHAR"), ("browserUsed", "VARCHAR"),
    ]),
    "Comment": ("dynamic/comment_0_0.csv", [
        ("id", "BIGINT"), ("creationDate", TS), ("locationIP", "VARCHAR"), ("browserUsed", "VARCHAR"),
        ("content", "VARCHAR"), ("length", "BIGINT"),
    ]),
    "Post": ("dynamic/post_0_0.csv", [
        ("id", "BIGINT"), ("imageFile", "VARCHAR"), ("creationDate", TS), ("locationIP", "VARCHAR"),
        ("browserUsed", "VARCHAR"), ("language", "VARCHAR"), ("content", "VARCHAR"), ("length", "BIGINT"),
    ]),
    "Forum": ("dynamic/forum_0_0.csv", [("id", "BIGINT"), ("title", "VARCHAR"), ("creationDate", TS)]),
    "Organisation": ("static/organisation_0_0.csv", [
        ("id", "BIGINT"), ("type", "VARCHAR"), ("name", "VARCHAR"), ("url", "VARCHAR"),
    ]),
    "Place": ("static/place_0_0.csv", [("id", "BIGINT"), ("name", "VARCHAR"), ("url", "VARCHAR"), ("type", "VARCHAR")]),
    "Tag": ("static/tag_0_0.csv", [("id", "BIGINT"), ("name", "VARCHAR"), ("url", "VARCHAR")]),
    "Tagclass": ("static/tagclass_0_0.csv", [("id", "BIGINT"), ("name", "VARCHAR"), ("url", "VARCHAR")]),
}

# table name -> (csv file, source table, destination table, [extra (column, type)])
# Every edge table has columns src and dst holding the endpoint IDs.
EDGES: dict[str, tuple[str, str, str, list[tuple[str, str]]]] = {
    "containerOf": ("dynamic/forum_containerOf_post_0_0.csv", "Forum", "Post", []),
    "commentHasCreator": ("dynamic/comment_hasCreator_person_0_0.csv", "Comment", "Person", []),
    "postHasCreator": ("dynamic/post_hasCreator_person_0_0.csv", "Post", "Person", []),
    "hasInterest": ("dynamic/person_hasInterest_tag_0_0.csv", "Person", "Tag", []),
    "hasMember": ("dynamic/forum_hasMember_person_0_0.csv", "Forum", "Person", [("joinDate", TS)]),
    "hasModerator": ("dynamic/forum_hasModerator_person_0_0.csv", "Forum", "Person", []),
    "commentHasTag": ("dynamic/comment_hasTag_tag_0_0.csv", "Comment", "Tag", []),
    "forumHasTag": ("dynamic/forum_hasTag_tag_0_0.csv", "Forum", "Tag", []),
    "postHasTag": ("dynamic/post_hasTag_tag_0_0.csv", "Post", "Tag", []),
    "hasType": ("static/tag_hasType_tagclass_0_0.csv", "Tag", "Tagclass", []),
    "commentIsLocatedIn": ("dynamic/comment_isLocatedIn_place_0_0.csv", "Comment", "Place", []),
    "organisationIsLocatedIn": ("static/organisation_isLocatedIn_place_0_0.csv", "Organisation", "Place", []),
    "personIsLocatedIn": ("dynamic/person_isLocatedIn_place_0_0.csv", "Person", "Place", []),
    "postIsLocatedIn": ("dynamic/post_isLocatedIn_place_0_0.csv", "Post", "Place", []),
    "isPartOf": ("static/place_isPartOf_place_0_0.csv", "Place", "Place", []),
    "isSubclassOf": ("static/tagclass_isSubclassOf_tagclass_0_0.csv", "Tagclass", "Tagclass", []),
    "knows": ("dynamic/person_knows_person_0_0.csv", "Person", "Person", [("creationDate", TS)]),
    "likeComment": ("dynamic/person_likes_comment_0_0.csv", "Person", "Comment", [("creationDate", TS)]),
    "likePost": ("dynamic/person_likes_post_0_0.csv", "Person", "Post", [("creationDate", TS)]),
    "replyOfComment": ("dynamic/comment_replyOf_comment_0_0.csv", "Comment", "Comment", []),
    "replyOfPost": ("dynamic/comment_replyOf_post_0_0.csv", "Comment", "Post", []),
    "studyAt": ("dynamic/person_studyAt_organisation_0_0.csv", "Person", "Organisation", [("classYear", "BIGINT")]),
    "workAt": ("dynamic/person_workAt_organisation_0_0.csv", "Person", "Organisation", [("workFrom", "BIGINT")]),
}

# Message-level tables derived from the Post and Comment tables above:
# table name -> (SELECT statement, source table, destination table)
DERIVED_EDGES: dict[str, tuple[str, str, str]] = {
    "messageHasCreator": (
        "SELECT * FROM postHasCreator UNION ALL SELECT * FROM commentHasCreator", "Message", "Person"),
    "messageIsLocatedIn": (
        "SELECT * FROM postIsLocatedIn UNION ALL SELECT * FROM commentIsLocatedIn", "Message", "Place"),
    "likes": ("SELECT * FROM likePost UNION ALL SELECT * FROM likeComment", "Person", "Message"),
    "replyOf": ("SELECT * FROM replyOfPost UNION ALL SELECT * FROM replyOfComment", "Comment", "Message"),
}


def _select(columns: list[tuple[str, str]]) -> str:
    # Store timestamps as naive UTC, like the embedded graph engines
    return ", ".join(
        f"CAST(column{i:02d} AS TIMESTAMP) AS {name}" if typ == TS else f"column{i:02d} AS {name}"
        for i, (name, typ) in enumerate(columns)
    )


def _read_csv(path: str, columns: list[tuple[str, str]]) -> str:
    types = ", ".join(f"'column{i:02d}': '{typ}'" for i, (_, typ) in enumerate(columns))
    return (
        f"SELECT {_select(columns)} FROM read_csv('{CSV_DIR / path}', delim='|', header=true, "
        f"auto_detect=false, quote='', escape='', columns={{{types}}})"
    )


def property_graph_ddl() -> str:
    vertices = [*NODES, "Message"]
    edges = [
        (name, src, dst) for name, (_, src, dst, _) in EDGES.items()
    ] + [(name, src, dst) for name, (_, src, dst) in DERIVED_EDGES.items()]
    edge_ddl = ",\n    ".join(
        f"{name} SOURCE KEY (src) REFERENCES {src} (id) DESTINATION KEY (dst) REFERENCES {dst} (id) LABEL {name}"
        for name, src, dst in edges
    )
    return (
        "CREATE OR REPLACE PROPERTY GRAPH snb\n"
        f"VERTEX TABLES ({', '.join(vertices)})\n"
        f"EDGE TABLES (\n    {edge_ddl}\n)"
    )


def connect(db_path: Path = DB_PATH, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    "Open the database with DuckPGQ loaded, installing it from the community repository if needed."
    conn = duckdb.connect(str(db_path), read_only=read_only, config={"extension_directory": str(EXTENSION_DIR)})
    load_duckpgq(conn)
    return conn


def load_duckpgq(conn: duckdb.DuckDBPyConnection) -> None:
    try:
        conn.load_extension("duckpgq")
    except duckdb.Error:
        conn.install_extension("duckpgq", repository="community")
        conn.load_extension("duckpgq")
    # DuckDB 2.0's parser only accepts DuckPGQ's statements (CREATE PROPERTY GRAPH,
    # GRAPH_TABLE) once its grammar extension is switched on
    conn.execute("SET active_grammar_extensions = ['duckpgq']")


def build(db_path: Path = DB_PATH) -> None:
    db_path.unlink(missing_ok=True)
    Path(f"{db_path}.wal").unlink(missing_ok=True)
    conn = connect(db_path)
    conn.execute("SET TimeZone = 'UTC'")
    for name, (path, columns) in NODES.items():
        conn.execute(f"CREATE TABLE {name} AS {_read_csv(path, columns)} ORDER BY id")
        print(f"{name}: {conn.execute(f"SELECT count(*) FROM {name}").fetchall()[0][0]} rows")
    conn.execute("""
        CREATE TABLE Message AS
        SELECT id, creationDate, locationIP, browserUsed, content, length, imageFile, language, true AS isPost
        FROM Post
        UNION ALL
        SELECT id, creationDate, locationIP, browserUsed, content, length, NULL, NULL, false
        FROM Comment
        ORDER BY id
    """)
    for name, (path, _, _, extra) in EDGES.items():
        columns = [("src", "BIGINT"), ("dst", "BIGINT"), *extra]
        conn.execute(f"CREATE TABLE {name} AS {_read_csv(path, columns)} ORDER BY src, dst")
        print(f"{name}: {conn.execute(f"SELECT count(*) FROM {name}").fetchall()[0][0]} rows")
    for name, (select, _, _) in DERIVED_EDGES.items():
        conn.execute(f"CREATE TABLE {name} AS {select} ORDER BY src, dst")
        print(f"{name}: {conn.execute(f"SELECT count(*) FROM {name}").fetchall()[0][0]} rows")

    conn.execute(property_graph_ddl())
    print("Property graph snb created.")
    conn.execute("CHECKPOINT")
    conn.close()


if __name__ == "__main__":
    build()
