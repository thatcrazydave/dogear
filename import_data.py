import csv
from html import unescape
from io import TextIOWrapper
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
import unicodedata
from urllib.parse import urlsplit
from zipfile import ZipFile


BOOK_COLUMNS = (
    "ISBN", "Book-Title", "Book-Author", "Year-Of-Publication", "Publisher",
    "Image-URL-S", "Image-URL-M", "Image-URL-L",
)
RATING_COLUMNS = ("User-ID", "ISBN", "Book-Rating")
SCHEMA_VERSION = 1
COVER_PATH = re.compile(r"/images/P/[A-Za-z0-9_.-]{1,76}\.jpg", re.IGNORECASE)
TERMS = re.compile(r"[^\W_]+")

SCHEMA = """
CREATE TABLE works (
    id INTEGER PRIMARY KEY,
    author_key TEXT NOT NULL,
    display_book_id INTEGER,
    rating_count INTEGER NOT NULL DEFAULT 0,
    average_rating REAL,
    fan_count INTEGER NOT NULL DEFAULT 0,
    popularity REAL
);
CREATE TABLE books (
    id INTEGER PRIMARY KEY,
    isbn TEXT NOT NULL UNIQUE,
    work_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    author TEXT NOT NULL,
    year INTEGER,
    publisher TEXT NOT NULL,
    cover_url TEXT,
    rating_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE likes (
    work_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (work_id, user_id)
) WITHOUT ROWID;
CREATE TABLE catalog_stats (
    book_count INTEGER NOT NULL,
    explicit_rating_count INTEGER NOT NULL
);
CREATE TEMP TABLE input_ratings (user_id INTEGER NOT NULL, isbn TEXT NOT NULL, score INTEGER NOT NULL);
"""

BUILD_INDEXES = """
CREATE TEMP TABLE matched AS
    SELECT b.id AS book_id, b.work_id, r.user_id, r.score
    FROM input_ratings r JOIN books b ON b.isbn = r.isbn;
DROP TABLE input_ratings;
CREATE TEMP TABLE edition_totals AS
    SELECT book_id, COUNT(*) AS count FROM matched GROUP BY book_id;
UPDATE books SET rating_count = t.count FROM edition_totals t WHERE books.id = t.book_id;
DROP TABLE edition_totals;
CREATE INDEX editions_by_work ON books(work_id, rating_count DESC, id);
CREATE INDEX isbn_catalog_search ON books(isbn COLLATE NOCASE);
UPDATE works SET display_book_id = (
    SELECT id FROM books WHERE work_id = works.id ORDER BY rating_count DESC, id LIMIT 1
);

INSERT INTO catalog_stats
    SELECT (SELECT COUNT(*) FROM books), COUNT(*) FROM matched;
-- A reader who rated multiple editions contributes one score per work.
CREATE TEMP TABLE work_scores AS
    SELECT work_id, user_id, MAX(score) AS score FROM matched GROUP BY work_id, user_id;
DROP TABLE matched;
CREATE TEMP TABLE work_totals AS
    SELECT work_id, COUNT(*) AS count, AVG(score) AS average, SUM(score >= 8) AS fans,
           (SUM(score) + 20 * (SELECT AVG(score) FROM work_scores)) / (COUNT(*) + 20) AS popularity
    FROM work_scores GROUP BY work_id;
UPDATE works
    SET rating_count = t.count, average_rating = t.average, fan_count = t.fans, popularity = t.popularity
    FROM work_totals t WHERE works.id = t.work_id;
DROP TABLE work_totals;
INSERT INTO likes SELECT work_id, user_id FROM work_scores WHERE score >= 8;
DROP TABLE work_scores;
CREATE INDEX likes_by_reader ON likes(user_id, work_id);
CREATE INDEX works_by_author ON works(author_key, popularity DESC, id);
CREATE INDEX popular_works ON works(popularity DESC, rating_count DESC, id) WHERE rating_count > 0;

CREATE VIRTUAL TABLE book_search USING fts5(
    title, author, isbn, content='books', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2', prefix='2 3'
);
INSERT INTO book_search(book_search) VALUES ('rebuild');
ANALYZE;
"""


def clean(value):
    return " ".join(unescape(value).split())


def author_key(value):
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    unaccented = "".join(character for character in decomposed if not unicodedata.combining(character))
    return " ".join(TERMS.findall(unaccented))


def cover_url(value):
    try:
        url = urlsplit(value.strip())
    except ValueError:
        return None
    if (
        url.scheme in {"http", "https"}
        and url.netloc in {"images.amazon.com", "m.media-amazon.com"}
        and COVER_PATH.fullmatch(url.path)
    ):
        return f"https://m.media-amazon.com{url.path}"
    return None


def read_csv(archive, name, columns, max_size):
    matches = [entry for entry in archive.infolist() if entry.filename == name]
    if len(matches) != 1 or not 0 < matches[0].file_size <= max_size:
        raise ValueError(f"{name} must appear once and be within its expected size limit.")
    with archive.open(matches[0]) as stream, TextIOWrapper(stream, encoding="utf-8-sig", newline="") as text:
        reader = csv.reader(text, strict=True)
        if tuple(next(reader, ())) != columns:
            raise ValueError(f"{name} has unexpected column headers.")
        for row in reader:
            if len(row) != len(columns):
                raise ValueError(f"{name} has an invalid row at line {reader.line_num}.")
            yield row


def books(archive, work_ids):
    for isbn, title, author, year, publisher, small, medium, large in read_csv(
        archive, "Books.csv", BOOK_COLUMNS, 150_000_000
    ):
        title, author = clean(title), clean(author)
        if not isbn.strip() or not title:
            raise ValueError("The catalog has a book with a missing ISBN or title.")
        author_name = author_key(author)
        work_key = (author_key(title) or title, author_name or isbn)
        work_id = work_ids.setdefault(work_key, len(work_ids) + 1)
        valid_year = int(year) if re.fullmatch(r"[0-9]{4}", year.strip()) else None
        urls = [cover_url(value) for value in (large, medium, small)]
        publisher = "" if publisher.startswith(("http://", "https://")) else clean(publisher)
        yield isbn, work_id, title, author, valid_year or None, publisher, next(filter(None, urls), None)


def ratings(archive):
    for user, isbn, score in read_csv(archive, "Ratings.csv", RATING_COLUMNS, 75_000_000):
        user, score = int(user), int(score)
        if user <= 0 or not 0 <= score <= 10:
            raise ValueError("Ratings.csv has an invalid user ID or score.")
        if score:
            yield user, isbn, score


def build_catalog(source, destination):
    destination = Path(destination).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    work_ids = {}
    with TemporaryDirectory(prefix=".catalog-build-", dir=destination.parent) as directory:
        temporary = Path(directory) / "catalog.sqlite3"
        db = sqlite3.connect(temporary)
        try:
            db.executescript(SCHEMA)
            with ZipFile(source) as archive:
                if len(archive.infolist()) > 32:
                    raise ValueError("The dataset archive contains too many entries.")
                db.executemany(
                    "INSERT INTO books(isbn, work_id, title, author, year, publisher, cover_url) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    books(archive, work_ids),
                )
                if not work_ids:
                    raise ValueError("Books.csv contains no catalog records.")
                db.executemany(
                    "INSERT INTO works(id, author_key) VALUES (?, ?)",
                    ((identifier, key[1]) for key, identifier in work_ids.items()),
                )
                db.executemany("INSERT INTO input_ratings VALUES (?, ?, ?)", ratings(archive))
            db.executescript(BUILD_INDEXES)
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            db.commit()
        finally:
            db.close()
        # Only replace the serving index after the complete build has committed.
        temporary.replace(destination)
