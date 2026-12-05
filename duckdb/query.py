"""
LDBC SNB Interactive complex queries IC1-IC14 on DuckDB, using SQL/PGQ via the DuckPGQ
community extension.

Each query matches its graph patterns with GRAPH_TABLE over the `snb` property graph
defined in build_graph.py and does the rest (aggregation, optional matches, ranking) in
plain SQL around it. The results follow ladybugdb/query.py and the golden answers in
../expected/; the differences from the Cypher versions are:
- Vertex tables carry one label, so messages are matched on the Message vertex table (posts
  and comments together) through the message-level edge tables messageHasCreator,
  messageIsLocatedIn, likes and replyOf.
- Cypher's OPTIONAL MATCH, collect() and pattern predicates become LEFT JOINs, list() and
  NOT IN subqueries outside GRAPH_TABLE.
- IC1, IC13 and the 1-2 hop friend traversals (IC3, IC5, IC6, IC9, IC11) use ANY SHORTEST
  with quantified paths (`-{1,3}`, `-{1,30}`, `-{1,2}`). DuckPGQ has no ALL SHORTEST, so
  IC14 takes each person's distance from person1 from an ANY SHORTEST search and walks back
  from person2 along knows edges that lower the distance by one, which yields every shortest
  path.
- IC12's tag class hierarchy uses an ANY SHORTEST search over isSubclassOf, as DuckPGQ
  cannot quantify a path over two edge labels (hasType|isSubclassOf).

Fixed parameters use local SF1 person IDs and IC3 countries; other values follow the
official examples. Each query uses one fixture, not a generated workload.
"""

import os
from datetime import datetime, timezone
from typing import Any

import duckdb

import build_graph

# Queries running longer than this fail instead of being timed.
QUERY_TIMEOUT_SECONDS = float(os.environ.get("QUERY_TIMEOUT_SECONDS", "10"))

# Friends within two hops of $personId, excluding the person, as in Cypher's
# (person)-[:knows*1..2]-(friend) WHERE person <> friend
FRIENDS_1_2 = """
    SELECT friendId FROM GRAPH_TABLE (snb
        MATCH ANY SHORTEST (person:Person WHERE person.id = $personId)-[k:knows]-{1,2}(friend:Person)
        WHERE friend.id <> person.id
        COLUMNS (friend.id AS friendId))
"""


def connect() -> duckdb.DuckDBPyConnection:
    conn = build_graph.connect(read_only=True)
    conn.execute(f"SET max_execution_time = {int(QUERY_TIMEOUT_SECONDS * 1000)}")
    return conn


def _execute(conn: duckdb.DuckDBPyConnection, name: str, query: str, params: dict[str, Any]):
    # TIMESTAMP columns are naive UTC
    params = {k: v.replace(tzinfo=None) if isinstance(v, datetime) else v for k, v in params.items()}
    try:
        cursor = conn.execute(query, params)
        columns = [d[0] for d in cursor.description]
        rows = cursor.fetchall()
    except duckdb.InterruptException as e:
        raise TimeoutError(f"{name} exceeded {QUERY_TIMEOUT_SECONDS:g} s") from e
    return [dict(zip(columns, row)) for row in rows]


def run_query1(conn):
    "IC1. Transitive friends with certain name"
    params = {"personId": 1131, "firstName": "Jose"}
    query = """
        WITH friend AS (
            SELECT friendId, distance
            FROM GRAPH_TABLE (snb
                MATCH p = ANY SHORTEST (person:Person WHERE person.id = $personId)-[k:knows]-{1,3}
                      (friend:Person WHERE friend.firstName = $firstName)
                COLUMNS (friend.id AS friendId, friend.lastName AS lastName, path_length(p) AS distance))
            WHERE friendId <> $personId
            ORDER BY distance ASC, lastName ASC, friendId ASC
            LIMIT 20
        ),
        unis AS (
            SELECT friendId, list([uniName, CAST(classYear AS VARCHAR), cityName]) AS universities
            FROM GRAPH_TABLE (snb
                MATCH (friend:Person)-[s:studyAt]->(uni:Organisation)-[l:organisationIsLocatedIn]->(city:Place)
                COLUMNS (friend.id AS friendId, uni.name AS uniName, s.classYear AS classYear, city.name AS cityName))
            WHERE friendId IN (SELECT friendId FROM friend)
            GROUP BY friendId
        ),
        companies AS (
            SELECT friendId, list([companyName, CAST(workFrom AS VARCHAR), countryName]) AS companies
            FROM GRAPH_TABLE (snb
                MATCH (friend:Person)-[w:workAt]->(company:Organisation)-[l:organisationIsLocatedIn]->(country:Place)
                COLUMNS (friend.id AS friendId, company.name AS companyName, w.workFrom AS workFrom,
                         country.name AS countryName))
            WHERE friendId IN (SELECT friendId FROM friend)
            GROUP BY friendId
        )
        SELECT
            p.friendId,
            p.friendLastName,
            friend.distance AS distanceFromPerson,
            p.friendBirthday,
            p.friendCreationDate,
            p.friendGender,
            p.friendBrowserUsed,
            p.friendLocationIp,
            p.friendCityName,
            coalesce(unis.universities, []) AS friendUniversities,
            coalesce(companies.companies, []) AS friendCompanies
        FROM friend
        JOIN GRAPH_TABLE (snb
            MATCH (f:Person)-[l:personIsLocatedIn]->(city:Place)
            COLUMNS (f.id AS friendId, f.lastName AS friendLastName, f.birthday AS friendBirthday,
                     f.creationDate AS friendCreationDate, f.gender AS friendGender,
                     f.browserUsed AS friendBrowserUsed, f.locationIP AS friendLocationIp,
                     city.name AS friendCityName)
        ) p USING (friendId)
        LEFT JOIN unis USING (friendId)
        LEFT JOIN companies USING (friendId)
        ORDER BY distanceFromPerson ASC, friendLastName ASC, friendId ASC
        LIMIT 20
    """
    return _execute(conn, "IC1", query, params)


def run_query2(conn):
    "IC2. Recent messages by your friends"
    params = {"personId": 1131, "maxDate": datetime(2010, 10, 16, 12, tzinfo=timezone.utc)}
    query = """
        SELECT *
        FROM GRAPH_TABLE (snb
            MATCH (person:Person WHERE person.id = $personId)-[k:knows]-(friend:Person)
                  <-[c:messageHasCreator]-(message:Message WHERE message.creationDate <= $maxDate)
            COLUMNS (
                friend.id AS personId,
                friend.firstName AS personFirstName,
                friend.lastName AS personLastName,
                message.id AS postOrCommentId,
                coalesce(message.content, message.imageFile) AS postOrCommentContent,
                message.creationDate AS postOrCommentCreationDate))
        ORDER BY postOrCommentCreationDate DESC, postOrCommentId ASC
        LIMIT 20
    """
    return _execute(conn, "IC2", query, params)


def run_query3(conn):
    "IC3. Friends and friends of friends that have been to given countries"
    params = {
        'personId': 1131,
        'countryXName': 'Panama',
        'countryYName': 'South_Africa',
        'startDate': datetime(2010, 6, 1, 12, tzinfo=timezone.utc),
        'endDate': datetime(2010, 6, 29, 12, tzinfo=timezone.utc),
    }
    query = f"""
        WITH cities AS (
            SELECT cityId
            FROM GRAPH_TABLE (snb
                MATCH (city:Place WHERE city.type = 'city')-[i:isPartOf]->(country:Place)
                WHERE country.type = 'country' AND country.name IN ($countryXName, $countryYName)
                COLUMNS (city.id AS cityId))
        ),
        friend AS (
            SELECT friendId
            FROM GRAPH_TABLE (snb
                MATCH (f:Person)-[l:personIsLocatedIn]->(city:Place)
                COLUMNS (f.id AS friendId, city.id AS cityId))
            WHERE friendId IN ({FRIENDS_1_2}) AND cityId NOT IN (SELECT cityId FROM cities)
        )
        SELECT
            friendId,
            friendFirstName,
            friendLastName,
            count(*) FILTER (WHERE countryName = $countryXName) AS xCount,
            count(*) FILTER (WHERE countryName = $countryYName) AS yCount,
            xCount + yCount AS xyCount
        FROM GRAPH_TABLE (snb
            MATCH (f:Person)<-[c:messageHasCreator]-(message:Message)-[l:messageIsLocatedIn]->(country:Place)
            WHERE message.creationDate >= $startDate AND message.creationDate < $endDate
              AND country.type = 'country' AND country.name IN ($countryXName, $countryYName)
            COLUMNS (f.id AS friendId, f.firstName AS friendFirstName, f.lastName AS friendLastName,
                     country.name AS countryName))
        WHERE friendId IN (SELECT friendId FROM friend)
        GROUP BY friendId, friendFirstName, friendLastName
        HAVING xCount > 0 AND yCount > 0
        ORDER BY xyCount DESC, friendId ASC
        LIMIT 20
    """
    return _execute(conn, "IC3", query, params)


def run_query4(conn):
    "IC4. New topics"
    params = {
        'personId': 1131,
        'startDate': datetime(2010, 6, 1, tzinfo=timezone.utc),
        'endDate': datetime(2010, 6, 30, tzinfo=timezone.utc),
    }
    query = """
        WITH tagPost AS (
            SELECT DISTINCT *
            FROM GRAPH_TABLE (snb
                MATCH (person:Person WHERE person.id = $personId)-[k:knows]-(friend:Person)
                      <-[c:postHasCreator]-(post:Post WHERE post.creationDate < $endDate)
                      -[h:postHasTag]->(tag:Tag)
                COLUMNS (tag.id AS tagId, tag.name AS tagName, post.id AS postId,
                         post.creationDate AS creationDate))
        )
        SELECT tagName, count(*) FILTER (WHERE creationDate >= $startDate) AS postCount
        FROM tagPost
        GROUP BY tagId, tagName
        HAVING postCount > 0 AND count(*) FILTER (WHERE creationDate < $startDate) = 0
        ORDER BY postCount DESC, tagName ASC
        LIMIT 10
    """
    return _execute(conn, "IC4", query, params)


def run_query5(conn):
    "IC5. New groups"
    params = {"personId": 1131, "minDate": datetime(2010, 11, 1, 12, tzinfo=timezone.utc)}
    query = f"""
        WITH friend AS ({FRIENDS_1_2}),
        membership AS (
            SELECT forumId, forumTitle, friendId
            FROM GRAPH_TABLE (snb
                MATCH (forum:Forum)-[m:hasMember]->(f:Person)
                WHERE m.joinDate > $minDate
                COLUMNS (forum.id AS forumId, forum.title AS forumTitle, f.id AS friendId))
            WHERE friendId IN (SELECT friendId FROM friend)
        ),
        friendPost AS (
            SELECT forumId, friendId, postId
            FROM GRAPH_TABLE (snb
                MATCH (forum:Forum)-[c:containerOf]->(post:Post)-[h:postHasCreator]->(f:Person)
                COLUMNS (forum.id AS forumId, post.id AS postId, f.id AS friendId))
            WHERE friendId IN (SELECT friendId FROM friend)
        )
        SELECT forumTitle AS forumName, count(friendPost.postId) AS postCount
        FROM membership
        LEFT JOIN friendPost USING (forumId, friendId)
        GROUP BY forumId, forumTitle
        ORDER BY postCount DESC, forumId ASC
        LIMIT 20
    """
    return _execute(conn, "IC5", query, params)


def run_query6(conn):
    "IC6. Tag co-occurrence"
    params = {"personId": 1131, "tagName": "Carl_Gustaf_Emil_Mannerheim"}
    query = f"""
        SELECT tagName, count(*) AS postCount
        FROM GRAPH_TABLE (snb
            MATCH (f:Person)<-[c:postHasCreator]-(post:Post)-[h1:postHasTag]->(known:Tag WHERE known.name = $tagName),
                  (post)-[h2:postHasTag]->(tag:Tag)
            WHERE tag.id <> known.id
            COLUMNS (f.id AS friendId, tag.name AS tagName))
        WHERE friendId IN ({FRIENDS_1_2})
        GROUP BY tagName
        ORDER BY postCount DESC, tagName ASC
        LIMIT 10
    """
    return _execute(conn, "IC6", query, params)


def run_query7(conn):
    "IC7. Recent likers"
    params = {"personId": 1131}
    query = """
        SELECT
            likerId AS personId,
            likerFirstName AS personFirstName,
            likerLastName AS personLastName,
            likeTime AS likeCreationDate,
            messageId AS commentOrPostId,
            content AS commentOrPostContent,
            (epoch_ms(likeTime) - epoch_ms(messageTime)) // 1000 // 60 AS minutesLatency,
            likerId NOT IN (
                SELECT friendId FROM GRAPH_TABLE (snb
                    MATCH (person:Person WHERE person.id = $personId)-[k:knows]-(friend:Person)
                    COLUMNS (friend.id AS friendId))
            ) AS isNew
        FROM GRAPH_TABLE (snb
            MATCH (person:Person WHERE person.id = $personId)<-[c:messageHasCreator]-(message:Message)<-[l:likes]-(liker:Person)
            COLUMNS (liker.id AS likerId, liker.firstName AS likerFirstName, liker.lastName AS likerLastName,
                     l.creationDate AS likeTime, message.id AS messageId,
                     coalesce(message.content, message.imageFile) AS content,
                     message.creationDate AS messageTime))
        -- Each liker's latest like, and of several at that time the lowest message ID
        QUALIFY row_number() OVER (PARTITION BY likerId ORDER BY likeTime DESC, messageId ASC) = 1
        ORDER BY likeCreationDate DESC, personId ASC
        LIMIT 20
    """
    return _execute(conn, "IC7", query, params)


def run_query8(conn):
    "IC8. Recent replies"
    params = {"personId": 1131}
    query = """
        SELECT *
        FROM GRAPH_TABLE (snb
            MATCH (start:Person WHERE start.id = $personId)<-[c1:messageHasCreator]-(:Message)
                  <-[r:replyOf]-(comment:Comment)-[c2:commentHasCreator]->(person:Person)
            COLUMNS (
                person.id AS personId,
                person.firstName AS personFirstName,
                person.lastName AS personLastName,
                comment.creationDate AS commentCreationDate,
                comment.id AS commentId,
                comment.content AS commentContent))
        ORDER BY commentCreationDate DESC, commentId ASC
        LIMIT 20
    """
    return _execute(conn, "IC8", query, params)


def run_query9(conn):
    "IC9. Recent messages by friends or friends of friends"
    params = {"personId": 1131, "maxDate": datetime(2010, 11, 16, 12, tzinfo=timezone.utc)}
    query = f"""
        SELECT * EXCLUDE (friendId)
        FROM GRAPH_TABLE (snb
            MATCH (f:Person)<-[c:messageHasCreator]-(message:Message WHERE message.creationDate < $maxDate)
            COLUMNS (
                f.id AS friendId,
                f.id AS personId,
                f.firstName AS personFirstName,
                f.lastName AS personLastName,
                message.id AS commentOrPostId,
                coalesce(message.content, message.imageFile) AS commentOrPostContent,
                message.creationDate AS commentOrPostCreationDate))
        WHERE friendId IN ({FRIENDS_1_2})
        ORDER BY commentOrPostCreationDate DESC, commentOrPostId ASC
        LIMIT 20
    """
    return _execute(conn, "IC9", query, params)


def run_query10(conn):
    "IC10. Friend recommendation"
    params = {"personId": 1131, "month": 5}
    query = """
        WITH candidate AS (
            SELECT DISTINCT *
            FROM GRAPH_TABLE (snb
                MATCH (person:Person WHERE person.id = $personId)-[k1:knows]-(:Person)-[k2:knows]-(friend:Person)
                      -[l:personIsLocatedIn]->(city:Place)
                WHERE friend.id <> person.id
                  AND ((month(friend.birthday) = $month AND day(friend.birthday) >= 21) OR
                       (month(friend.birthday) = ($month % 12) + 1 AND day(friend.birthday) < 22))
                COLUMNS (friend.id AS personId, friend.firstName AS personFirstName,
                         friend.lastName AS personLastName, friend.gender AS personGender,
                         city.name AS personCityName))
            WHERE personId NOT IN (
                SELECT friendId FROM GRAPH_TABLE (snb
                    MATCH (person:Person WHERE person.id = $personId)-[k:knows]-(friend:Person)
                    COLUMNS (friend.id AS friendId)))
        ),
        postCount AS (
            SELECT personId, count(*) AS postCount
            FROM GRAPH_TABLE (snb
                MATCH (f:Person)<-[c:postHasCreator]-(post:Post)
                COLUMNS (f.id AS personId))
            WHERE personId IN (SELECT personId FROM candidate)
            GROUP BY personId
        ),
        commonPostCount AS (
            SELECT personId, count(DISTINCT postId) AS commonPostCount
            FROM GRAPH_TABLE (snb
                MATCH (f:Person)<-[c:postHasCreator]-(post:Post)-[h:postHasTag]->(:Tag)
                      <-[i:hasInterest]-(person:Person WHERE person.id = $personId)
                COLUMNS (f.id AS personId, post.id AS postId))
            WHERE personId IN (SELECT personId FROM candidate)
            GROUP BY personId
        )
        SELECT
            personId,
            personFirstName,
            personLastName,
            coalesce(commonPostCount, 0) - (coalesce(postCount, 0) - coalesce(commonPostCount, 0)) AS commonInterestScore,
            personGender,
            personCityName
        FROM candidate
        LEFT JOIN postCount USING (personId)
        LEFT JOIN commonPostCount USING (personId)
        ORDER BY commonInterestScore DESC, personId ASC
        LIMIT 10
    """
    return _execute(conn, "IC10", query, params)


def run_query11(conn):
    "IC11. Job referral"
    params = {"personId": 1131, "countryName": "Hungary", "workFromYear": 2011}
    query = f"""
        SELECT * EXCLUDE (friendId)
        FROM GRAPH_TABLE (snb
            MATCH (f:Person)-[w:workAt]->(company:Organisation)-[l:organisationIsLocatedIn]
                  ->(country:Place WHERE country.name = $countryName)
            WHERE w.workFrom < $workFromYear
            COLUMNS (
                f.id AS friendId,
                f.id AS personId,
                f.firstName AS personFirstName,
                f.lastName AS personLastName,
                company.name AS organizationName,
                w.workFrom AS organizationWorkFromYear))
        WHERE friendId IN ({FRIENDS_1_2})
        ORDER BY organizationWorkFromYear ASC, personId ASC, organizationName DESC
        LIMIT 10
    """
    return _execute(conn, "IC11", query, params)


def run_query12(conn):
    "IC12. Expert search"
    params = {"personId": 1131, "tagClassName": "Monarch"}
    query = """
        WITH classes AS (
            SELECT id AS tagClassId FROM Tagclass WHERE name = $tagClassName
            UNION
            SELECT tagClassId FROM GRAPH_TABLE (snb
                MATCH ANY SHORTEST (sub:Tagclass)-[s:isSubclassOf]->{1,30}(base:Tagclass WHERE base.name = $tagClassName)
                COLUMNS (sub.id AS tagClassId))
        ),
        tags AS (
            SELECT tagId
            FROM GRAPH_TABLE (snb
                MATCH (tag:Tag)-[h:hasType]->(tc:Tagclass)
                COLUMNS (tag.id AS tagId, tag.name AS tagName, tc.id AS tagClassId))
            WHERE tagClassId IN (SELECT tagClassId FROM classes) OR tagName = $tagClassName
        )
        SELECT
            personId,
            personFirstName,
            personLastName,
            list(DISTINCT tagName) AS tagNames,
            count(DISTINCT commentId) AS replyCount
        FROM GRAPH_TABLE (snb
            MATCH (person:Person WHERE person.id = $personId)-[k:knows]-(friend:Person)<-[c:commentHasCreator]-(comment:Comment)
                  -[r:replyOfPost]->(:Post)-[h:postHasTag]->(tag:Tag)
            COLUMNS (friend.id AS personId, friend.firstName AS personFirstName, friend.lastName AS personLastName,
                     comment.id AS commentId, tag.id AS tagId, tag.name AS tagName))
        WHERE tagId IN (SELECT tagId FROM tags)
        GROUP BY personId, personFirstName, personLastName
        ORDER BY replyCount DESC, personId ASC
        LIMIT 20
    """
    return _execute(conn, "IC12", query, params)


def run_query13(conn):
    "IC13. Single shortest path"
    params = {"person1Id": 1131, "person2Id": 19791209300775}
    query = """
        SELECT coalesce(min(len), -1) AS shortestPathLength
        FROM GRAPH_TABLE (snb
            MATCH p = ANY SHORTEST (person1:Person WHERE person1.id = $person1Id)-[k:knows]-{1,30}
                  (person2:Person WHERE person2.id = $person2Id)
            COLUMNS (path_length(p) AS len))
    """
    return _execute(conn, "IC13", query, params)


def run_query14(conn):
    "IC14. Trusted connection paths"
    params = {"person1Id": 1131, "person2Id": 19791209300775}
    query = """
        WITH RECURSIVE
        -- Each person's distance from person1
        distance AS (
            SELECT $person1Id::BIGINT AS personId, 0 AS distance
            UNION ALL
            SELECT personId, distance FROM GRAPH_TABLE (snb
                MATCH p = ANY SHORTEST (person1:Person WHERE person1.id = $person1Id)-[k:knows]-{1,30}(x:Person)
                WHERE x.id <> person1.id
                COLUMNS (x.id AS personId, path_length(p) AS distance))
        ),
        friendship AS (
            SELECT * FROM GRAPH_TABLE (snb MATCH (a:Person)-[k:knows]-(b:Person) COLUMNS (a.id AS a, b.id AS b))
        ),
        -- Walk back from person2, one step closer to person1 at a time: every shortest path
        path AS (
            SELECT [$person2Id::BIGINT] AS personIdsInPath, d.distance
            FROM distance d WHERE d.personId = $person2Id
            UNION ALL
            SELECT list_prepend(k.b, path.personIdsInPath), d.distance
            FROM path
            JOIN friendship k ON k.a = path.personIdsInPath[1]
            JOIN distance d ON d.personId = k.b AND d.distance = path.distance - 1
        ),
        step AS (
            SELECT personIdsInPath, personIdsInPath[i] AS x, personIdsInPath[i + 1] AS y
            FROM path, range(1, len(personIdsInPath)) t(i)
            WHERE path.distance = 0
        ),
        -- Replies between people on the paths: 1.0 for replies to posts, 0.5 for replies to comments
        reply AS (
            SELECT replierId, creatorId, sum(CASE WHEN isPost THEN 1.0 ELSE 0.5 END)::DOUBLE AS weight
            FROM GRAPH_TABLE (snb
                MATCH (replier:Person)<-[c1:commentHasCreator]-(:Comment)-[r:replyOf]->(message:Message)
                      -[c2:messageHasCreator]->(creator:Person)
                COLUMNS (replier.id AS replierId, creator.id AS creatorId, message.isPost AS isPost))
            WHERE replierId IN (SELECT x FROM step UNION SELECT y FROM step)
              AND creatorId IN (SELECT x FROM step UNION SELECT y FROM step)
            GROUP BY replierId, creatorId
        )
        SELECT
            personIdsInPath,
            sum(coalesce(r1.weight, 0) + coalesce(r2.weight, 0)) AS pathWeight
        FROM step
        LEFT JOIN reply r1 ON r1.replierId = step.x AND r1.creatorId = step.y
        LEFT JOIN reply r2 ON r2.replierId = step.y AND r2.creatorId = step.x
        GROUP BY personIdsInPath
        ORDER BY pathWeight DESC
    """
    return _execute(conn, "IC14", query, params)


QUERIES = {
    1: run_query1,
    2: run_query2,
    3: run_query3,
    4: run_query4,
    5: run_query5,
    6: run_query6,
    7: run_query7,
    8: run_query8,
    9: run_query9,
    10: run_query10,
    11: run_query11,
    12: run_query12,
    13: run_query13,
    14: run_query14,
}


if __name__ == "__main__":
    conn = connect()
    for n, func in QUERIES.items():
        print(f"IC{n}:", func(conn))
