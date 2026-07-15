#!/usr/bin/env python3
"""
litdb — lightweight literature database for high-performance search across 900K+ papers.
Usage:
    from litdb import LiteratureDB
    db = LiteratureDB("papers.db")
    results = db.search("robot grasping", limit=20)
    paper = db.get_by_doi("10.1126/scirobotics.abc1234")
"""

import sqlite3
import json
import os
import time
from typing import Optional

DEFAULT_DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'papers.db')


class LiteratureDB:
    """High-performance literature database with FTS5 full-text search."""

    def __init__(self, db_path: str = DEFAULT_DB):
        self.db_path = db_path
        if not os.path.exists(db_path):
            raise FileNotFoundError(f"Database not found: {db_path}")

    def _connect(self, read_only: bool = True) -> sqlite3.Connection:
        mode = 'ro' if read_only else 'rw'
        uri = f'file:{self.db_path}?mode={mode}'
        conn = sqlite3.connect(uri, uri=True, timeout=30)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.row_factory = sqlite3.Row
        return conn

    # ─── Core Search ───────────────────────────────────────────

    # DOI pattern: 10.XXXX/XXXX...
    _DOI_PATTERN = __import__('re').compile(r'^10\.\d{4,}/')

    def _build_fts_query(self, user_query: str, search_type: str) -> str:
        """
        Build an FTS5 query string based on search type.
        
        search_type values:
          - 'all': search across all FTS5 columns
          - 'title': search only in title column
          - 'author': search only in authors_text column
          - 'abstract': search only in abstract column
          - 'journal': search only in publication_title column
          - 'doi': search only in doi column
        """
        # Escape special FTS5 characters but keep user's boolean operators
        q = user_query.strip()
        
        # Map search_type to FTS5 column prefix
        column_map = {
            'title': 'title',
            'author': 'authors_text',
            'abstract': 'abstract',
            'journal': 'publication_title',
            'doi': 'doi',
        }
        
        if search_type in column_map:
            col = column_map[search_type]
            # For author search, support both "LastName FirstName" and "FirstName LastName" order
            if search_type == 'author':
                # Split and search both orders
                parts = q.split()
                if len(parts) >= 2:
                    # Build query that matches both orderings
                    terms = ' AND '.join(f'{col}:{self._escape_fts5(p)}' for p in parts)
                    # Also try reverse order
                    return f'({terms})'
                else:
                    return f'{col}:{self._escape_fts5(q)}*'
            elif search_type == 'doi':
                # DOI search: prefix match
                return f'{col}:{self._escape_fts5(q)}*'
            else:
                # Single column search with prefix support
                # Split into terms, each gets prefix wildcard
                terms = q.split()
                if len(terms) == 1:
                    return f'{col}:{self._escape_fts5(terms[0])}*'
                else:
                    return ' AND '.join(f'{col}:{self._escape_fts5(t)}*' for t in terms)
        else:
            # 'all': search across all columns
            terms = q.split()
            if len(terms) == 1:
                t = self._escape_fts5(terms[0])
                return f'{{title abstract publication_title authors_text doi}} : {t}*'
            else:
                t = ' AND '.join(self._escape_fts5(t) for t in terms)
                return f'{{title abstract publication_title authors_text doi}} : ({t})'
    
    @staticmethod
    def _escape_fts5(term: str) -> str:
        """Escape special FTS5 characters in a search term."""
        # FTS5 special chars: + - * " ( ) : ^ ~
        # But we want to preserve * for prefix matching
        # Also handle boolean operators (AND, OR, NOT)
        upper = term.upper()
        if upper in ('AND', 'OR', 'NOT'):
            return term
        # Remove existing wildcards at start and escape
        term = term.strip('*"')
        # Escape special chars except *
        for ch in '+-():"^~':
            term = term.replace(ch, '')
        return f'"{term}"'
    
    def _detect_search_type(self, query: str) -> str:
        """Auto-detect the most appropriate search type from query."""
        # Check if it looks like a DOI
        if self._DOI_PATTERN.match(query.strip()):
            return 'doi'
        return 'all'

    def search(
        self,
        query: str,
        journal: Optional[str] = None,
        year_from: Optional[int] = None,
        year_to: Optional[int] = None,
        limit: int = 50,
        offset: int = 0,
        sort: str = "relevance",
        search_type: str = "auto",
    ) -> list[dict]:
        """
        Multi-field search supporting CNKI-style search types.

        Args:
            query: Search query string.
            journal: Optional journal name filter (LIKE match)
            year_from: Optional start year filter
            year_to: Optional end year filter
            limit: Max results (default 50)
            offset: Pagination offset
            sort: "relevance" (default), "year" (newest first), "volume" (by volume/issue desc),
                  or "title" (alphabetical). Collection-style "volume"/"title" align with
                  /api/collection/{id}/papers so the front-end sort selector is shared.
            search_type: "auto" (default), "all", "title", "author", "abstract", 
                         "journal", "doi"

        Returns:
            List of dicts with keys: id, doi, title, abstract, publication_title,
            year, volume, issue, pages, authors_text, rank
        """
        conn = self._connect(read_only=True)
        try:
            # Auto-detect search type
            if search_type == 'auto':
                search_type = self._detect_search_type(query)
            
            # Build FTS5 query
            fts_query = self._build_fts_query(query, search_type)
            
            where = ["papers_fts MATCH ?"]
            params = [fts_query]

            if journal:
                where.append("papers.publication_title LIKE ?")
                params.append(f"%{journal}%")
            if year_from is not None:
                where.append("papers.year >= ?")
                params.append(year_from)
            if year_to is not None:
                where.append("papers.year <= ?")
                params.append(year_to)

            if sort == "relevance":
                order = "ORDER BY rank"
            elif sort == "year":
                order = "ORDER BY papers.year DESC"
            elif sort == "volume":
                # CAST 必要：volume 是 TEXT，含字母值（如 "Suppl"）会归 0；NULL 排在末尾
                order = "ORDER BY CAST(papers.volume AS INTEGER) DESC, CAST(papers.issue AS INTEGER) DESC"
            elif sort == "title":
                order = "ORDER BY papers.title"
            else:
                order = "ORDER BY rank"
            limit_clause = f"LIMIT {int(limit)} OFFSET {int(offset)}" if limit > 0 else ""

            sql = f"""
                SELECT papers.id, papers.doi, papers.title, papers.abstract,
                       papers.publication_title, papers.year, papers.volume,
                       papers.issue, papers.pages, papers.issn,
                       papers.journal_abbr, papers.authors_text, rank
                FROM papers_fts
                JOIN papers ON papers_fts.rowid = papers.id
                WHERE {' AND '.join(where)}
                {order}
                {limit_clause}
            """
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def count(self, query: str, **filters) -> int:
        """Return total count for a search query."""
        conn = self._connect(read_only=True)
        try:
            search_type = filters.get('search_type', 'auto')
            if search_type == 'auto':
                search_type = self._detect_search_type(query)
            
            fts_query = self._build_fts_query(query, search_type)
            
            where = ["papers_fts MATCH ?"]
            params = [fts_query]
            if filters.get('journal'):
                where.append("papers.publication_title LIKE ?")
                params.append(f"%{filters['journal']}%")
            if filters.get('year_from') is not None:
                where.append("papers.year >= ?")
                params.append(filters['year_from'])
            if filters.get('year_to') is not None:
                where.append("papers.year <= ?")
                params.append(filters['year_to'])

            sql = f"""
                SELECT COUNT(*) FROM papers_fts
                JOIN papers ON papers_fts.rowid = papers.id
                WHERE {' AND '.join(where)}
            """
            return conn.execute(sql, params).fetchone()[0]
        finally:
            conn.close()

    # ─── Lookup ────────────────────────────────────────────────

    def get_by_doi(self, doi: str) -> Optional[dict]:
        """Look up a single paper by DOI."""
        conn = self._connect(read_only=True)
        try:
            row = conn.execute(
                "SELECT * FROM papers WHERE doi = ?", (doi,)
            ).fetchone()
            if row:
                d = dict(row)
                d['authors'] = self._get_authors(conn, d['id'])
                return d
            return None
        finally:
            conn.close()

    def get_by_id(self, paper_id: int) -> Optional[dict]:
        """Look up a single paper by internal ID."""
        conn = self._connect(read_only=True)
        try:
            row = conn.execute(
                "SELECT * FROM papers WHERE id = ?", (paper_id,)
            ).fetchone()
            if row:
                d = dict(row)
                d['authors'] = self._get_authors(conn, d['id'])
                return d
            return None
        finally:
            conn.close()

    def _get_authors(self, conn: sqlite3.Connection, paper_id: int) -> list[dict]:
        rows = conn.execute("""
            SELECT a.last_name, a.first_name, a.id
            FROM paper_authors pa
            JOIN authors a ON pa.author_id = a.id
            WHERE pa.paper_id = ?
            ORDER BY pa.order_index
        """, (paper_id,)).fetchall()
        return [dict(r) for r in rows]

    # ─── Query ─────────────────────────────────────────────────

    def query(
        self,
        journal: Optional[str] = None,
        year_range: Optional[tuple] = None,
        keywords: Optional[str] = None,
        doi: Optional[str] = None,
        author: Optional[str] = None,
        limit: int = 50,
        offset: int = 0
    ) -> list[dict]:
        """
        Structured query with multiple filters.

        Args:
            journal: Journal name (LIKE match)
            year_range: (start_year, end_year) tuple
            keywords: Optional FTS5 search string
            doi: Exact DOI match
            author: Author name (LIKE match on last_name)
        """
        conn = self._connect(read_only=True)
        try:
            if doi:
                return [self.get_by_doi(doi)] if self.get_by_doi(doi) else []

            if keywords:
                return self.search(
                    query=keywords, journal=journal,
                    year_from=year_range[0] if year_range else None,
                    year_to=year_range[1] if year_range else None,
                    limit=limit, offset=offset
                )

            where = ["1=1"]
            params = []
            if journal:
                where.append("papers.publication_title LIKE ?")
                params.append(f"%{journal}%")
            if year_range:
                where.append("papers.year BETWEEN ? AND ?")
                params.extend(year_range)
            if author:
                where.append("""EXISTS (
                    SELECT 1 FROM paper_authors pa
                    JOIN authors a ON pa.author_id = a.id
                    WHERE pa.paper_id = papers.id AND a.last_name LIKE ?
                )""")
                params.append(f"%{author}%")

            sql = f"""
                SELECT papers.id, papers.doi, papers.title, papers.abstract,
                       papers.publication_title, papers.year, papers.volume,
                       papers.issue, papers.pages
                FROM papers
                WHERE {' AND '.join(where)}
                ORDER BY papers.year DESC
                LIMIT {int(limit)} OFFSET {int(offset)}
            """
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    # ─── Stats ─────────────────────────────────────────────────

    def list_journals(self, min_papers: int = 100) -> list[dict]:
        """List all journals with paper counts."""
        conn = self._connect(read_only=True)
        try:
            rows = conn.execute("""
                SELECT publication_title, COUNT(*) as cnt
                FROM papers
                GROUP BY publication_title
                HAVING cnt >= ?
                ORDER BY cnt DESC
            """, (min_papers,)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def stats(self) -> dict:
        """Return database statistics."""
        conn = self._connect(read_only=True)
        try:
            return {
                'total_papers': conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0],
                'total_authors': conn.execute("SELECT COUNT(*) FROM authors").fetchone()[0],
                'total_collections': conn.execute("SELECT COUNT(*) FROM collections").fetchone()[0],
                'year_range': conn.execute(
                    "SELECT MIN(year), MAX(year) FROM papers WHERE year > 0"
                ).fetchone(),
                'db_size_mb': round(os.path.getsize(self.db_path) / (1024 * 1024), 1),
            }
        finally:
            conn.close()

    # ─── Export ────────────────────────────────────────────────

    def export_json(self, results: list[dict], filepath: str):
        """Export search results to JSON file."""
        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(results, f, ensure_ascii=False, indent=2)

    def export_csv(self, results: list[dict], filepath: str):
        """Export search results to CSV file."""
        import csv
        if not results:
            return
        with open(filepath, 'w', encoding='utf-8-sig', newline='') as f:
            fields = ['id', 'doi', 'title', 'publication_title', 'year', 'volume', 'issue', 'pages', 'abstract']
            writer = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
            writer.writeheader()
            writer.writerows(results)


# Convenience function
def connect(db_path: str = DEFAULT_DB) -> LiteratureDB:
    """Create a LiteratureDB instance."""
    return LiteratureDB(db_path)