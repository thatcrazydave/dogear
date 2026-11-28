import argparse
from functools import lru_cache
import os
from pathlib import Path
import sqlite3
from zipfile import BadZipFile

from flask import Flask, abort, g, jsonify, render_template, request, url_for
from werkzeug.exceptions import SecurityError

from catalog import (
    MAX_PAGE, MAX_QUERY, PAGE_SIZE, author_books, by_isbns, by_work_ids,
    check_catalog, get_book, open_catalog, popular_books, recommend_from_answers,
    related_work_ids, search_books,
)
from import_data import build_catalog


ROOT = Path(__file__).resolve().parent
DEFAULT_DATABASE = ROOT / "data" / "catalog.sqlite3"
SHELF_LIMIT = 48
QUIZ_LIMIT = 5
AUTHOR_CHOICES = {"any", "familiar", "new"}
DISCOVERY_CHOICES = {"balanced", "popular", "gems"}
CORS_ORIGIN = "https://dogear.madebyovo.me"


def create_app(database=DEFAULT_DATABASE):
    stats = check_catalog(database)
    app = Flask(__name__)
    extra_hosts = [host.strip() for host in os.environ.get("DOGEAR_TRUSTED_HOSTS", "").split(",") if host.strip()]
    app.config["TRUSTED_HOSTS"] = ["127.0.0.1", "localhost", "[::1]", *extra_hosts]
    app.jinja_env.globals["shelf_limit"] = SHELF_LIMIT

    def db():
        if "catalog" not in g:
            g.catalog = open_catalog(database)
        return g.catalog

    @app.teardown_appcontext
    def close_catalog(_error):
        connection = g.pop("catalog", None)
        if connection is not None:
            connection.close()

    @app.before_request
    def limit_query_string():
        if len(request.query_string) > 6144:
            abort(414)

    @app.after_request
    def response_headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' https://m.media-amazon.com; "
            "frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'"
        )
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.path.startswith("/api/"):
            response.vary.add("Origin")
            if request.headers.get("Origin") == CORS_ORIGIN:
                response.headers["Access-Control-Allow-Origin"] = CORS_ORIGIN
                response.headers["Access-Control-Allow-Methods"] = "GET, OPTIONS"
        return response

    @app.template_filter("number")
    def format_number(value):
        return f"{value:,}"

    @lru_cache(maxsize=512)
    def related(work_id):
        return related_work_ids(db(), work_id)

    @lru_cache(maxsize=1)
    def favorites():
        return popular_books(db())

    def query_arg(name, default=""):
        values = request.args.getlist(name)
        if len(values) > 1:
            abort(400)
        return values[0] if values else default

    def page_arg():
        page = query_arg("page", "1")
        if not page.isascii() or not page.isdecimal() or len(page) > 3:
            abort(400)
        page = int(page)
        if not 1 <= page <= MAX_PAGE:
            abort(404)
        return page

    def quiz_answers(required=False):
        isbns = list(dict.fromkeys(request.args.getlist("isbn")))
        author_choice = query_arg("author", "any")
        discovery_choice = query_arg("discovery", "balanced")
        if (
            len(isbns) > QUIZ_LIMIT
            or any(not 1 <= len(isbn) <= 32 for isbn in isbns)
            or author_choice not in AUTHOR_CHOICES
            or discovery_choice not in DISCOVERY_CHOICES
            or (required and not isbns)
        ):
            abort(400)
        books = by_isbns(db(), isbns)
        if len(books) != len(isbns):
            abort(400)
        return books, author_choice, discovery_choice

    @app.get("/")
    def home():
        return render_template("home.html", books=favorites(), stats=stats, nav="discover")

    @app.get("/quiz")
    def quiz():
        selected, author_choice, discovery_choice = quiz_answers()
        starters = []
        authors = set()
        for book in popular_books(db(), limit=120):
            if book["author_key"] and book["author_key"] not in authors:
                starters.append(book)
                authors.add(book["author_key"])
            if len(starters) == 8:
                break
        return render_template(
            "quiz.html", selected=selected, starters=starters,
            author_choice=author_choice, discovery_choice=discovery_choice, nav="quiz",
        )

    @app.get("/api/book-options")
    def book_options():
        query = query_arg("q").strip()
        if len(query) > MAX_QUERY:
            abort(400)
        if len(query) < 2:
            return jsonify([])
        books, _ = search_books(db(), query, 1)
        response = jsonify([
            {"isbn": book["isbn"], "title": book["title"], "author": book["author"]}
            for book in books[:8]
        ])
        response.headers["Cache-Control"] = "private, max-age=60"
        return response

    @app.get("/api/health")
    def health():
        return jsonify(status="ok", books=stats["book_count"])

    @app.get("/recommendations")
    def quiz_recommendations():
        selected, author_choice, discovery_choice = quiz_answers(required=True)
        books, reasons = recommend_from_answers(db(), selected, author_choice, discovery_choice)
        refine_args = {"author": author_choice, "discovery": discovery_choice, "isbn": [book["isbn"] for book in selected]}
        return render_template(
            "quiz_results.html", books=books, reasons=reasons, selected=selected,
            author_choice=author_choice, discovery_choice=discovery_choice,
            refine_url=url_for("quiz", **refine_args), nav="quiz",
        )

    @app.get("/search")
    def search():
        query = query_arg("q").strip()
        page = page_arg()
        if len(query) > MAX_QUERY:
            abort(400)
        books, has_next = search_books(db(), query, page) if query else ([], False)
        return render_template(
            "search.html", books=books, query=query, page=page, has_next=has_next, nav="discover"
        )

    @app.get("/popular")
    def popular():
        page = page_arg()
        books = popular_books(db(), PAGE_SIZE + 1, (page - 1) * PAGE_SIZE)
        return render_template(
            "popular.html", books=books[:PAGE_SIZE], page=page,
            has_next=len(books) > PAGE_SIZE and page < MAX_PAGE, nav="discover",
        )

    @app.get("/book/<isbn>")
    def book_detail(isbn):
        if len(isbn) > 32 or not (book := get_book(db(), isbn)):
            abort(404)
        books = by_work_ids(db(), related(book["work_id"])[:6])
        heading = "Readers also liked"
        explanation = "Books liked by readers who also rated this title highly."
        if not books:
            books = author_books(db(), book) if book["author"] else []
            heading = "More by this author"
            explanation = book["author"]
        if not books:
            books = popular_books(db(), exclude_work=book["work_id"])
            heading = "Reader favorites"
            explanation = "Highly rated books from across the catalog."
        return render_template(
            "book.html", book=book, books=books, heading=heading, explanation=explanation, nav="discover",
        )

    @app.get("/shelf")
    def shelf():
        return render_template("shelf.html", nav="shelf")

    @app.get("/shelf/cards")
    def shelf_cards():
        isbns = request.args.getlist("isbn")
        if len(isbns) > SHELF_LIMIT or any(not 1 <= len(isbn) <= 32 for isbn in isbns):
            abort(400)
        books = by_isbns(db(), list(dict.fromkeys(isbns)))
        saved = list(dict.fromkeys(book["work_id"] for book in books))
        scores = {}
        for work_id in saved[:5]:
            for rank, candidate in enumerate(related(work_id), 1):
                if candidate not in saved:
                    scores[candidate] = scores.get(candidate, 0) + 1 / (5 + rank)
        ranked = sorted(scores, key=lambda work_id: (-scores[work_id], work_id))
        suggested = by_work_ids(db(), ranked[:6])
        response = app.make_response(render_template("shelf_cards.html", books=books, suggested=suggested))
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(400)
    @app.errorhandler(404)
    @app.errorhandler(414)
    @app.errorhandler(500)
    def error_page(error):
        if isinstance(error, SecurityError):
            return "Bad request", 400
        messages = {
            400: ("Check your search", "Try a single search phrase of up to 120 characters."),
            404: ("Page not found", "Try finding the book by its title, author, or ISBN."),
            414: ("Search is too long", "Shorten your search and try again."),
            500: ("The catalog is unavailable", "Try again in a moment."),
        }
        heading, message = messages[error.code]
        return render_template("error.html", heading=heading, message=message), error.code

    return app


def main():
    parser = argparse.ArgumentParser(description="Import Book-Crossing data and serve Dogear locally.")
    parser.add_argument("--archive", type=Path, help="Path to the original Book-Crossing ZIP file")
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--rebuild", action="store_true", help="Replace the local search index")
    parser.add_argument("--import-only", action="store_true", help="Prepare the index without serving the app")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535.")

    if args.rebuild or not args.database.is_file():
        if args.archive is None:
            parser.error("Provide --archive /path/to/archive.zip to build the local search index.")
        print("Building the local search index…", flush=True)
        try:
            build_catalog(args.archive, args.database)
        except (OSError, ValueError, BadZipFile, sqlite3.Error) as error:
            parser.exit(1, f"Catalog import failed: {error}\n")

    try:
        app = create_app(args.database)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Cannot open the catalog: {error}\n")
    if args.import_only:
        print(f"Search index ready at {args.database}")
    else:
        app.run(host="127.0.0.1", port=args.port, debug=False)


if __name__ == "__main__":
    main()
