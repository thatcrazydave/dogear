from contextlib import closing
from heapq import nlargest
from math import sqrt
from pathlib import Path
import re
import sqlite3
import unicodedata

from import_data import SCHEMA_VERSION, TERMS


PAGE_SIZE = 24
MAX_PAGE = 200
MAX_QUERY = 120
CARD_COLUMNS = """
    b.isbn, b.title, b.author, b.year, b.publisher, b.cover_url, w.id AS work_id,
    w.rating_count, w.average_rating, w.author_key
"""
CARD_SOURCE = "FROM works w JOIN books b ON b.id = w.display_book_id"


def open_catalog(path):
    db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro")
    db.row_factory = sqlite3.Row
    return db


def check_catalog(path):
    with closing(open_catalog(path)) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION:
            raise ValueError("The search index needs to be rebuilt. Run with --rebuild and --archive.")
        return dict(db.execute("SELECT * FROM catalog_stats").fetchone())


def get_book(db, isbn):
    return db.execute(
        f"SELECT {CARD_COLUMNS} FROM books b JOIN works w ON b.work_id = w.id WHERE b.isbn = ?",
        (isbn,),
    ).fetchone()


def search_books(db, query, page):
    query = unicodedata.normalize("NFKC", query)
    digits = re.sub(r"[-\s]", "", re.sub(r"^ISBN(?:-1[03])?\s*:?\s*", "", query, flags=re.I))
    if re.fullmatch(r"[0-9]{9}[0-9Xx]|[0-9]{13}", digits):
        exact = db.execute(
            f"""
            SELECT {CARD_COLUMNS} FROM books b JOIN works w ON b.work_id = w.id
            WHERE b.isbn = ? COLLATE NOCASE ORDER BY b.isbn = ? DESC, b.rating_count DESC, b.id
            """,
            (digits, digits),
        ).fetchall()
        if exact:
            return (exact if page == 1 else []), False

    terms = TERMS.findall(query)
    if not terms:
        return [], False
    expression = " AND ".join(f'"{term}"*' for term in terms)
    results = db.execute(
        f"""
        SELECT {CARD_COLUMNS} FROM book_search
        JOIN books b ON b.id = book_search.rowid JOIN works w ON w.id = b.work_id
        WHERE book_search MATCH ? AND b.id = w.display_book_id
        ORDER BY CASE WHEN b.title = ? COLLATE NOCASE THEN 0 ELSE 1 END,
                 w.rating_count DESC, bm25(book_search, 3.0, 2.0, 5.0), b.id
        LIMIT ? OFFSET ?
        """,
        (expression, query.strip(), PAGE_SIZE + 1, (page - 1) * PAGE_SIZE),
    ).fetchall()
    return results[:PAGE_SIZE], len(results) > PAGE_SIZE and page < MAX_PAGE


def popular_books(db, limit=6, offset=0, exclude_work=0):
    return db.execute(
        f"""
        SELECT {CARD_COLUMNS} {CARD_SOURCE}
        WHERE w.rating_count > 0 AND w.id != ?
        ORDER BY w.popularity DESC, w.rating_count DESC, w.id
        LIMIT ? OFFSET ?
        """,
        (exclude_work, limit, offset),
    ).fetchall()


def related_work_ids(db, work_id, limit=12):
    rows = db.execute(
        """
        SELECT candidate.work_id, COUNT(*) AS shared, w.fan_count
        FROM likes seed
        JOIN likes candidate ON candidate.user_id = seed.user_id AND candidate.work_id != seed.work_id
        JOIN works w ON w.id = candidate.work_id
        WHERE seed.work_id = ?
        GROUP BY candidate.work_id
        HAVING COUNT(*) >= 2 AND w.fan_count >= 10
        """,
        (work_id,),
    )
    # The seed's fan count is constant across candidates, so it cannot change their order.
    def order(row):
        shared = row["shared"]
        similarity = shared / sqrt(row["fan_count"] + 50) * shared / (shared + 5)
        return similarity, shared, -row["work_id"]

    return tuple(row["work_id"] for row in nlargest(limit, rows, key=order))


def author_books(db, book, limit=6):
    return db.execute(
        f"""
        SELECT {CARD_COLUMNS} {CARD_SOURCE}
        WHERE w.author_key = ? AND w.id != ?
        ORDER BY w.popularity DESC, w.id LIMIT ?
        """,
        (book["author_key"], book["work_id"], limit),
    ).fetchall()


def by_work_ids(db, work_ids):
    if not work_ids:
        return []
    markers = ", ".join("?" for _ in work_ids)
    rows = db.execute(f"SELECT {CARD_COLUMNS} {CARD_SOURCE} WHERE w.id IN ({markers})", work_ids)
    by_id = {row["work_id"]: row for row in rows}
    return [by_id[work_id] for work_id in work_ids if work_id in by_id]


def by_isbns(db, isbns):
    if not isbns:
        return []
    markers = ", ".join("?" for _ in isbns)
    rows = db.execute(
        f"""
        SELECT {CARD_COLUMNS} FROM books b JOIN works w ON w.id = b.work_id
        WHERE b.isbn IN ({markers})
        """,
        isbns,
    )
    by_isbn = {row["isbn"]: row for row in rows}
    return [by_isbn[isbn] for isbn in isbns if isbn in by_isbn]


def recommend_from_answers(db, seed_books, author_choice, discovery_choice, limit=12):
    seed_ids = tuple(dict.fromkeys(book["work_id"] for book in seed_books))
    seed_authors = {book["author_key"] for book in seed_books if book["author_key"]}
    markers = ", ".join("?" for _ in seed_ids)
    rows = db.execute(
        f"""
        SELECT candidate.work_id, COUNT(*) AS shared, COUNT(DISTINCT seed.work_id) AS sources,
               w.fan_count, w.rating_count, w.author_key
        FROM likes seed
        JOIN likes candidate ON candidate.user_id = seed.user_id
        JOIN works w ON w.id = candidate.work_id
        WHERE seed.work_id IN ({markers}) AND candidate.work_id NOT IN ({markers})
        GROUP BY candidate.work_id
        HAVING COUNT(DISTINCT candidate.user_id) >= 2 AND w.fan_count >= 10
        """,
        seed_ids + seed_ids,
    )

    def allowed(author):
        if author_choice == "familiar":
            return author in seed_authors
        if author_choice == "new":
            return bool(author) and author not in seed_authors
        return True

    def score(row):
        shared = row["shared"]
        value = shared / sqrt(row["fan_count"] + 50) * shared / (shared + 5)
        value *= 1 + 0.2 * (row["sources"] - 1)
        if discovery_choice == "popular":
            value *= 1 + min(row["rating_count"], 300) / 40
        elif discovery_choice == "gems":
            value /= 1 + row["rating_count"] / 40
        return value

    ranked = nlargest(
        limit * 8,
        (row for row in rows if allowed(row["author_key"])),
        key=lambda row: (score(row), row["shared"], -row["work_id"]),
    )
    selected = []
    author_counts = {}
    for row in ranked:
        author = row["author_key"]
        if author_choice != "familiar" and author_counts.get(author, 0) >= 2:
            continue
        selected.append(row["work_id"])
        author_counts[author] = author_counts.get(author, 0) + 1
        if len(selected) == limit:
            break
    reasons = {work_id: "Readers with similar taste liked this" for work_id in selected}
    if len(selected) < limit:
        filters = ["w.average_rating >= 7"]
        params = []
        if seed_ids or selected:
            excluded = seed_ids + tuple(selected)
            filters.append(f"w.id NOT IN ({', '.join('?' for _ in excluded)})")
            params.extend(excluded)
        if author_choice == "familiar" and not seed_authors:
            return by_work_ids(db, selected), reasons
        if author_choice != "any" and seed_authors:
            author_markers = ", ".join("?" for _ in seed_authors)
            operator = "IN" if author_choice == "familiar" else "NOT IN"
            filters.append(f"w.author_key {operator} ({author_markers})")
            params.extend(sorted(seed_authors))
        if author_choice == "new":
            filters.append("w.author_key != ''")
        if discovery_choice == "popular":
            filters.append("w.rating_count >= 30")
        if discovery_choice == "gems":
            filters.append("w.rating_count BETWEEN 10 AND 50")
        extras = db.execute(
            f"""
            SELECT w.id, w.author_key FROM works w
            WHERE {' AND '.join(filters)}
            ORDER BY w.popularity DESC, w.rating_count DESC, w.id LIMIT ?
            """,
            (*params, max(100, limit * 20)),
        ).fetchall()
        for row in extras:
            if len(selected) == limit:
                break
            author = row["author_key"]
            if author_choice != "familiar" and author_counts.get(author, 0) >= 2:
                continue
            selected.append(row["id"])
            author_counts[author] = author_counts.get(author, 0) + 1
            reasons[row["id"]] = (
                "More by an author you like" if author_choice == "familiar" else
                "A well-liked find from the catalog"
            )
    return by_work_ids(db, selected), reasons
