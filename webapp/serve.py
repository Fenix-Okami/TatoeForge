"""Tiny local web app for browsing TatoeForge example sentences.

Serves a single-page UI plus a small JSON API backed by the same SQLite or
PostgreSQL database the ETL writes to. No web framework required (stdlib only).

Usage:
    python -m webapp.serve --config config.aiko.json          # Postgres via .env
    python -m webapp.serve --database-path tatoeba.db          # SQLite
    python -m webapp.serve --database-url postgresql://...      # explicit URL

Then open http://127.0.0.1:8000 in your browser.
"""

from __future__ import annotations

import argparse
import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from tatoeforge.utils.config import Config

logger = logging.getLogger("tatoeforge.webapp")

STATIC_DIR = Path(__file__).resolve().parent
INDEX_HTML = STATIC_DIR / "index.html"


def build_loader(config: Config):
    """Construct a SQLite or PostgreSQL loader from configuration (read-only use)."""
    db_type = config.database_type.lower()
    if db_type in ("postgres", "postgresql"):
        from tatoeforge.loaders.postgres_loader import PostgresLoader
        from tatoeforge.utils.env import resolve_database_url

        url = resolve_database_url(explicit=config.database_url, env_file=config.env_file)
        if url:
            return PostgresLoader.from_url(url)
        dbc = config.database_config
        return PostgresLoader(
            host=dbc.get("host", "localhost"),
            port=dbc.get("port", 5432),
            database=dbc.get("database", "tatoeba"),
            user=dbc.get("user", "postgres"),
            password=dbc.get("password", ""),
        )
    from tatoeforge.loaders.sqlite_loader import SQLiteLoader

    return SQLiteLoader(database_path=config.database_config.get("path", "tatoeba.db"))


def _count_sentences(languages) -> int:
    """Total sentence count across ``loader.list_languages()`` rows."""
    return sum(int(row.get("sentence_count", 0)) for row in languages)


def _first(params, name, default=None):
    """First value of a ``parse_qs`` query parameter, or ``default`` if absent."""
    return params.get(name, [default])[0]


def make_handler(loader):
    class Handler(BaseHTTPRequestHandler):
        server_version = "TatoeForge/0.1"

        def log_message(self, *args):  # quieter console
            return

        def _send_json(self, payload, status=200):
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self):
            try:
                body = INDEX_HTML.read_bytes()
            except FileNotFoundError:
                self.send_error(404, "index.html not found")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            params = parse_qs(parsed.query)
            try:
                if path in ("/", "/index.html"):
                    return self._send_html()
                if path == "/api/health":
                    return self._send_json(self._health())
                if path == "/api/languages":
                    return self._send_json(self._languages())
                if path == "/api/sentences":
                    return self._send_json(self._sentences(params))
                if path.startswith("/api/sentence/"):
                    sid = path.rsplit("/", 1)[-1]
                    return self._send_json(self._sentence_detail(int(sid)))
                self.send_error(404, "Not found")
            except Exception as exc:  # surface a clean error to the UI
                logger.exception("request failed")
                self._send_json({"error": str(exc)}, status=500)

        # --- API handlers ---
        def _health(self):
            try:
                langs = loader.list_languages()
                total = _count_sentences(langs)
                q = loader.query(
                    "SELECT MAX(quality_score) AS mx, "
                    "SUM(CASE WHEN quality_score > 0 THEN 1 ELSE 0 END) AS pos "
                    "FROM sentences"
                )
                mx = float(q.iloc[0]["mx"] or 0) if not q.empty else 0.0
                pos = int(q.iloc[0]["pos"] or 0) if not q.empty else 0
                out = {"ok": True, "languages": len(langs), "sentences": total,
                       "quality_max": round(mx, 2), "sentences_scored": pos}
                if total and pos == 0:
                    out["hint"] = ("Quality scores are all 0 - run:  "
                                   "tatoeforge refresh --config config.aiko.json")
                return out
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        def _languages(self):
            return {"languages": loader.list_languages()}

        def _sentences(self, params):
            language = _first(params, "lang")
            if not language:
                return {"error": "missing 'lang'"}
            limit = min(int(_first(params, "limit", "24")), 100)
            audio_only = _first(params, "audio", "0") in ("1", "true", "yes")
            min_quality = _first(params, "min_quality")
            rows = loader.get_random_sentences(
                language,
                limit=limit,
                min_quality=float(min_quality) if min_quality else None,
                require_audio=audio_only,
            )
            ids = [int(r["sentence_id"]) for r in rows]
            try:
                trans = loader.get_translations_for_sentences(ids, target_language="eng")
            except Exception:
                trans = {}
            for r in rows:
                r["has_audio"] = bool(r.get("audio_count"))
                tl = trans.get(int(r["sentence_id"]), [])
                r["translation_en"] = tl[0]["text"] if tl else None
            return {"language": language, "sentences": rows}

        def _sentence_detail(self, sentence_id):
            tokens = loader.get_tokens(sentence_id)
            audio = loader.get_audio_for_sentence(sentence_id)
            # optional English gloss for learners
            try:
                translations = loader.get_translations(sentence_id, target_language="eng")
            except Exception:
                translations = []
            gloss = translations[0]["text"] if translations else None
            return {
                "sentence_id": sentence_id,
                "tokens": tokens,
                "audio": audio,
                "translation_en": gloss,
            }

    return Handler


def main():
    parser = argparse.ArgumentParser(description="TatoeForge sentence browser")
    parser.add_argument("--config", help="Path to JSON configuration file")
    parser.add_argument("--database-path", help="SQLite database path")
    parser.add_argument("--database-url", help="PostgreSQL URL (implies postgres)")
    parser.add_argument("--env-file", help="Path to .env file (POSTGRES_URL)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    config = Config.from_file(args.config) if args.config else Config()
    if args.env_file:
        config.set("env_file", args.env_file)
    if args.database_path:
        config.set("database.type", "sqlite")
        config.set("database.path", args.database_path)
    if args.database_url:
        config.set("database.type", "postgres")
        config.set("database.url", args.database_url)

    loader = build_loader(config)

    # One-time connectivity/data check so problems are obvious at startup.
    try:
        langs = loader.list_languages()
        total = _count_sentences(langs)
        if total == 0:
            print("  [warning] Connected, but no sentences were found.", flush=True)
            print("            Load data first, e.g.  tatoeforge run --config config.aiko.json")
        else:
            print(f"  Database OK: {len(langs)} language(s), {total} sentences.", flush=True)
    except Exception as exc:
        print(f"  [warning] Could not query the database yet: {exc}", flush=True)
        print("            If tables are missing, run the ETL first (tatoeforge run).")

    httpd = ThreadingHTTPServer((args.host, args.port), make_handler(loader))
    url = f"http://{args.host}:{args.port}"
    print(f"\n  TatoeForge browser running at {url}")
    print("  Open that exact URL in your browser (do not open index.html directly).", flush=True)
    print("  Press Ctrl+C to stop.\n")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        httpd.shutdown()


if __name__ == "__main__":
    main()
