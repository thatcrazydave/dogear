import csv
from contextlib import closing
from io import StringIO
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from app import create_app
from catalog import by_isbns, open_catalog, recommend_from_answers, related_work_ids, search_books
from import_data import BOOK_COLUMNS, RATING_COLUMNS, build_catalog


def csv_content(header, rows):
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(header)
    writer.writerows(rows)
    return output.getvalue()


class BookAppTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.archive = root / "books.zip"
        self.database = root / "catalog.sqlite3"
        book_rows = [
            ("0000000001", "Book One", "A. Writer", "2000", "Test Press", "", "", ""),
            ("0000000002", "Book One", "A Writer", "2001", "Test Press", "", "", ""),
            ("0000000003", "Book Two", "B Writer", "2002", "Test Press", "", "", ""),
            ("0000000004", "Other Story", "B Writer", "2003", "Test Press", "", "", ""),
            ("0000000005", "Untouched", "C Writer", "0", "Test Press", "", "", ""),
        ]
        rating_rows = [
            (user, "0000000001", 9) for user in range(1, 13)
        ] + [
            (user, "0000000003", 8) for user in range(1, 13)
        ] + [
            (user, "0000000004", 8) for user in range(1, 93)
        ] + [
            (1, "0000000002", 7),
            (1, "0000000005", 0),
            (1, "1111111111", 10),
        ]
        with ZipFile(self.archive, "w") as archive:
            archive.writestr("Books.csv", csv_content(BOOK_COLUMNS, book_rows))
            archive.writestr("Ratings.csv", csv_content(RATING_COLUMNS, rating_rows))
        build_catalog(self.archive, self.database)
        self.app = create_app(self.database)
        self.client = self.app.test_client()

    def test_import_joins_and_groups_editions(self):
        with closing(open_catalog(self.database)) as db:
            stats = tuple(db.execute("SELECT * FROM catalog_stats").fetchone())
            self.assertEqual(stats, (5, 117))
            rows = db.execute(
                "SELECT rating_count, average_rating, fan_count FROM works "
                "WHERE display_book_id = 1"
            ).fetchone()
            self.assertEqual(tuple(rows), (12, 9.0, 12))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM likes").fetchone()[0], 116)
            self.assertIsNone(db.execute("SELECT year FROM books WHERE isbn='0000000005'").fetchone()[0])

    def test_search_recommendations_and_routes(self):
        with closing(open_catalog(self.database)) as db:
            results, more = search_books(db, "Book One", 1)
            self.assertEqual([book["isbn"] for book in results], ["0000000001"])
            self.assertFalse(more)
            self.assertEqual(related_work_ids(db, results[0]["work_id"]), (2, 3))
            self.assertEqual(search_books(db, '" OR (', 1)[0], [])
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertIn(b"Book Two", self.client.get("/book/0000000001").data)
        self.assertEqual(self.client.get("/search?q=Book+One").status_code, 200)
        self.assertEqual(self.client.get("/search?q=0000000002").status_code, 200)
        self.assertEqual(self.client.get("/shelf/cards?isbn=0000000001").status_code, 200)
        self.assertEqual(self.client.get("/search?q=x&q=y").status_code, 400)
        self.assertEqual(self.client.get("/book/not-found").status_code, 404)

    def test_quiz_uses_each_answer_and_validates_input(self):
        with closing(open_catalog(self.database)) as db:
            seed = by_isbns(db, ["0000000001"])
            balanced, _ = recommend_from_answers(db, seed, "any", "balanced", 2)
            popular, _ = recommend_from_answers(db, seed, "any", "popular", 2)
            gems, _ = recommend_from_answers(db, seed, "any", "gems", 2)
            familiar, _ = recommend_from_answers(db, seed, "familiar", "balanced", 2)
            new, _ = recommend_from_answers(db, seed, "new", "balanced", 2)
            self.assertEqual([book["isbn"] for book in balanced], ["0000000003", "0000000004"])
            self.assertEqual([book["isbn"] for book in popular], ["0000000004", "0000000003"])
            self.assertEqual([book["isbn"] for book in gems], ["0000000003", "0000000004"])
            self.assertEqual(familiar, [])
            self.assertEqual([book["isbn"] for book in new], ["0000000003", "0000000004"])

        self.assertEqual(self.client.get("/quiz").status_code, 200)
        self.assertIn(b"Book One", self.client.get("/quiz?isbn=0000000001").data)
        options = self.client.get("/api/book-options?q=Book+One")
        self.assertEqual(options.status_code, 200)
        self.assertEqual(options.json[0]["isbn"], "0000000001")
        self.assertEqual(self.client.get("/api/book-options?q=x").json, [])
        self.assertEqual(self.client.get("/api/book-options?q=%22+OR+%28").status_code, 200)
        self.assertEqual(self.client.get("/api/book-options?q=a&q=b").status_code, 400)
        self.assertEqual(self.client.get("/api/book-options?q=" + "x" * 121).status_code, 400)
        results = self.client.get("/recommendations?isbn=0000000001&author=new&discovery=popular")
        self.assertEqual(results.status_code, 200)
        self.assertIn(b"Other Story", results.data)
        self.assertNotIn(b"More by an author you like", results.data)
        for path in (
            "/recommendations",
            "/recommendations?isbn=9999999999",
            "/recommendations?isbn=0000000001&author=all",
            "/recommendations?isbn=0000000001&author=new&author=any",
        ):
            self.assertEqual(self.client.get(path).status_code, 400)

    def test_failed_import_preserves_existing_catalog(self):
        bad_archive = Path(self.directory.name) / "bad.zip"
        with ZipFile(bad_archive, "w") as archive:
            archive.writestr("Books.csv", "wrong,headers\n")
            archive.writestr("Ratings.csv", csv_content(RATING_COLUMNS, []))
        with self.assertRaises(ValueError):
            build_catalog(bad_archive, self.database)
        with closing(open_catalog(self.database)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM books").fetchone()[0], 5)

    def test_public_host_and_cors(self):
        with patch.dict("os.environ", {"DOGEAR_TRUSTED_HOSTS": "dogear-api.madebyovo.me,dogear.madebyovo.me"}):
            client = create_app(self.database).test_client()
        allowed = client.get(
            "/api/book-options?q=Book",
            headers={"Host": "dogear-api.madebyovo.me", "Origin": "https://dogear.madebyovo.me"},
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.headers["Access-Control-Allow-Origin"], "https://dogear.madebyovo.me")
        self.assertEqual(allowed.headers["Vary"], "Origin")
        preflight = client.options(
            "/api/book-options",
            headers={"Host": "dogear-api.madebyovo.me", "Origin": "https://dogear.madebyovo.me"},
        )
        self.assertEqual(preflight.status_code, 200)
        self.assertEqual(preflight.headers["Access-Control-Allow-Methods"], "GET, OPTIONS")
        other_origin = client.get(
            "/api/book-options?q=Book",
            headers={"Host": "dogear-api.madebyovo.me", "Origin": "https://example.com"},
        )
        self.assertNotIn("Access-Control-Allow-Origin", other_origin.headers)
        self.assertEqual(other_origin.headers["Vary"], "Origin")
        self.assertEqual(client.get("/api/health", headers={"Host": "dogear-api.madebyovo.me"}).json,
                         {"status": "ok", "books": 5})
        self.assertEqual(client.get("/api/health", headers={"Host": "example.com"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
