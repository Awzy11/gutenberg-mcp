import csv
import io
import threading

import httpx
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("gutenberg")

GUTENBERG_BASE = "https://www.gutenberg.org"
CATALOG_URL = f"{GUTENBERG_BASE}/cache/epub/feeds/pg_catalog.csv"
BYTES_PER_WORD = 6  # rough estimate: avg English word ~5 chars + space

# gutendex.com (the previous backend) now sits behind a Cloudflare JS
# challenge and can't be reached by a plain HTTP client. Project Gutenberg's
# own /ebooks/search endpoint is disallowed by robots.txt for crawlers, so
# search is built from PG's own sanctioned bulk catalog feed instead
# (https://www.gutenberg.org/cache/epub/feeds/pg_catalog.csv), which every
# self-hosted Gutendex instance is built from too.
_catalog: list[dict] | None = None
_catalog_lock = threading.Lock()


def _load_catalog() -> list[dict]:
    global _catalog
    with _catalog_lock:
        if _catalog is None:
            response = httpx.get(CATALOG_URL, timeout=60.0, follow_redirects=True)
            response.raise_for_status()
            reader = csv.DictReader(io.StringIO(response.text))
            _catalog = list(reader)
    return _catalog


def _text_url(book_id: int) -> str:
    return f"{GUTENBERG_BASE}/cache/epub/{book_id}/pg{book_id}.txt"


def _format_book_list(rows: list[dict]) -> str:
    lines = []
    for row in rows[:10]:
        lines.append(f"  ID {row['Text#']}: {row['Title'].splitlines()[0]} — {row['Authors']}")
    return f"Found {len(rows)} books. Top results:\n" + "\n".join(lines)


@mcp.tool()
def search_books(query: str = "", author: str = "") -> str:
    """Search Project Gutenberg books by title and/or author name.

    Args:
        query: Book title or keywords to search for
        author: Author name to filter by
    """
    if not query and not author:
        return "Please provide a query or author name."

    catalog = _load_catalog()
    query_lower = query.lower()
    author_lower = author.lower()

    matches = [
        row
        for row in catalog
        if (not query_lower or query_lower in row["Title"].lower())
        and (not author_lower or author_lower in row["Authors"].lower())
    ]
    if not matches:
        return f"No books found for query={query!r} author={author!r}."
    return _format_book_list(matches)


@mcp.tool()
def search_books_by_subject(subject: str) -> str:
    """Search Project Gutenberg books by subject or topic.

    Args:
        subject: Topic or subject to search for (e.g. 'leadership', 'ancient Rome', 'adventure')
    """
    catalog = _load_catalog()
    subject_lower = subject.lower()
    matches = [row for row in catalog if subject_lower in row["Subjects"].lower()]

    if not matches:
        return f"No books found on '{subject}'."

    lines = []
    for row in matches[:10]:
        subjects = "; ".join(row["Subjects"].split("; ")[:3])
        lines.append(
            f"  ID {row['Text#']}: {row['Title'].splitlines()[0]} — {row['Authors']}\n    Subjects: {subjects}"
        )
    return f"Found {len(matches)} books on '{subject}'. Top results:\n" + "\n".join(lines)


@mcp.tool()
def get_book_info(book_id: int) -> str:
    """Get metadata for a Gutenberg book, including approximate word count.
    Use this before get_book_text to decide how much text to pull and from where.

    Args:
        book_id: The Project Gutenberg book ID
    """
    catalog = _load_catalog()
    row = next((r for r in catalog if r["Text#"] == str(book_id)), None)
    if row is None:
        return f"Book {book_id} not found in the Project Gutenberg catalog."

    text_url = _text_url(book_id)
    word_count_str = "Could not estimate (content-length unavailable)"
    try:
        # Request identity encoding — gzip responses omit content-length on HEAD.
        head = httpx.head(
            text_url, timeout=10.0, follow_redirects=True, headers={"Accept-Encoding": "identity"}
        )
        if head.status_code == 200:
            total_bytes = int(head.headers.get("content-length", 0))
            if total_bytes > 0:
                estimated_words = total_bytes // BYTES_PER_WORD
                word_count_str = f"~{estimated_words:,} words (based on {total_bytes:,} byte file)"
        else:
            word_count_str = "Not available (no plain text format)"
    except Exception as e:
        word_count_str = f"Could not estimate ({e})"

    return f"""Title: {row["Title"].splitlines()[0]}
Author(s): {row["Authors"]}
Gutenberg ID: {book_id}
Issued: {row["Issued"]}
Approximate word count: {word_count_str}
Subjects: {row["Subjects"]}
Bookshelves: {row["Bookshelves"]}

To fetch text: use get_book_text(book_id={book_id}, start_word=0, word_count=<how many words you want>)"""


@mcp.tool()
def get_book_text(book_id: int, start_word: int = 0, word_count: int = 3000) -> str:
    """Fetch a section of a book's plain text from Project Gutenberg.

    Use get_book_info first to check the approximate word count, then call this
    with start_word and word_count to pull exactly the slice you need.

    Args:
        book_id: The Project Gutenberg book ID
        start_word: Word position to start from (0 = beginning of book)
        word_count: Number of words to return (default 3,000 — roughly 10-12 pages)
    """
    text_url = _text_url(book_id)

    # Use HTTP Range request to only download the bytes we need instead of the full file.
    # Add 3x buffer since byte-to-word ratio varies (headers, blank lines, etc.)
    end_byte = (start_word + word_count) * BYTES_PER_WORD * 3
    headers = {"Range": f"bytes=0-{end_byte}"}
    r = httpx.get(text_url, timeout=30.0, follow_redirects=True, headers=headers)
    if r.status_code == 404:
        return f"No plain text format available for book {book_id} at {text_url}."
    if r.status_code not in (200, 206):
        r.raise_for_status()

    words = r.text.split()
    total_downloaded = len(words)

    if start_word >= total_downloaded:
        return (
            f"start_word {start_word:,} exceeds the downloaded range ({total_downloaded:,} words). "
            f"Use get_book_info for the full word count, then reduce start_word."
        )

    end_word = min(start_word + word_count, total_downloaded)
    section = " ".join(words[start_word:end_word])

    return f"""Book ID: {book_id}
Section: words {start_word:,}–{end_word:,}
---
{section}"""


if __name__ == "__main__":
    mcp.run(transport="stdio")
