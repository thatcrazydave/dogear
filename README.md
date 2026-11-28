# Dogear

A book discovery app built with Python, Flask, SQLite, and the supplied Book-Crossing dataset.

## Run it

From this directory, install the Python dependencies and start the app:

```sh
uv sync
uv run python app.py --archive /path/to/archive.zip
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The first run builds a local SQLite search index in `data/catalog.sqlite3`. Later runs can use `uv run python app.py`. Use `--rebuild --archive /path/to/archive.zip` to refresh the index.

If you prefer a virtual environment without `uv`, install Flask 3.1 with pip and run `python app.py --archive /path/to/archive.zip`.

## Hosting

The Python app runs on the VPS with Gunicorn and the generated SQLite catalog. Netlify serves the files in `static/` and proxies page and API requests to `https://api.dogear.madebyovo.me` using `netlify.toml`. The public site is `https://dogear.madebyovo.me`.

The archive and generated catalog are intentionally absent from Git. On a new server, build the catalog from your copy of the archive or transfer `data/catalog.sqlite3` from a trusted installation. Install the pinned production dependencies with `pip install --require-hashes -r deploy/requirements.txt`. The `deploy/dogear.service` unit runs the app on `127.0.0.1:8018`; the reverse proxy must provide HTTPS for `api.dogear.madebyovo.me`. The API allows browser requests from `https://dogear.madebyovo.me`.

## How recommendations work

- Search uses SQLite full-text search over titles, authors, and ISBNs. An exact ISBN also opens its edition.
- **For you** asks which books you enjoyed, whether you want familiar or new authors, and whether to lean toward reader favorites or less-known books. It combines readers who liked your chosen books, applies your two choices, and keeps the list varied across authors. You can change your answers from the results page.
- Popular books are ranked by an average score pulled toward the global average when a book has few ratings.
- On a book page, reader-based suggestions come from books rated at least 8/10 by the same readers. Candidates need at least two shared readers and ten positive ratings. A confidence adjustment keeps very rare books from dominating.
- When a book has too little reader history, the page shows other books by its author or popular books.
- The shelf is stored on your device. Recommendations combine signals from its five most recently saved books.

The archive's `0` ratings are unscored interactions. They are excluded from the 1–10 score calculations. Ratings for editions with the same normalized title and author are combined at the work level. Book pages still retain the requested ISBN's metadata. The dataset was collected in 2004, so cover links and publication metadata can be incomplete.

Run the tests with `uv run python -m unittest -v`.
