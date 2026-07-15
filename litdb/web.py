#!/usr/bin/env python3
"""
litdb Web API — FastAPI backend for literature database search.
Start with: python -m litdb.web
"""

import os
import sys
import json
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import FastAPI, Query, HTTPException
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from litdb import LiteratureDB
from typing import Optional

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'papers.db')
db = LiteratureDB(DB_PATH)

app = FastAPI(title="litdb API", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

# ─── API Routes ───────────────────────────────────────────────

@app.get("/api/search")
def search(
    q: str = Query(..., description="Search query"),
    journal: Optional[str] = Query(None, description="Journal name filter"),
    year_from: Optional[int] = Query(None, description="Start year"),
    year_to: Optional[int] = Query(None, description="End year"),
    limit: int = Query(30, ge=1, le=200),
    offset: int = Query(0, ge=0),
    sort: str = Query("relevance", pattern="^(relevance|year|volume|title)$"),
    search_type: str = Query("auto", description="Search type: auto, all, title, author, abstract, journal, doi"),
):
    """Multi-field search supporting CNKI-style search types."""
    try:
        results = db.search(
            query=q, journal=journal,
            year_from=year_from, year_to=year_to,
            limit=limit, offset=offset, sort=sort,
            search_type=search_type,
        )
        total = db.count(q, journal=journal, year_from=year_from, year_to=year_to, search_type=search_type)
        return {
            "query": q,
            "total": total,
            "limit": limit,
            "offset": offset,
            "results": results,
        }
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/api/paper/{paper_id}")
def get_paper(paper_id: int):
    """Get full paper details including authors."""
    paper = db.get_by_id(paper_id)
    if not paper:
        raise HTTPException(status_code=404, detail="Paper not found")
    return paper

@app.get("/api/stats")
def stats():
    """Database statistics."""
    return db.stats()

@app.get("/api/journals")
def list_journals(min_papers: int = Query(100, ge=0)):
    """List all journals with paper counts."""
    journals = db.list_journals(min_papers=min_papers)
    return {"journals": journals, "total": len(journals)}

# In-memory tree cache
_tree_cache = {"data": None, "json": None, "ts": 0}

@app.get("/api/tree")
def get_tree():
    """Return the full journal → year collection tree (memory-cached)."""
    global _tree_cache
    cache_ttl = 300  # 5 minutes
    
    if _tree_cache["json"] and time.time() - _tree_cache["ts"] < cache_ttl:
        return Response(content=_tree_cache["json"], media_type="application/json")
    
    conn = db._connect(read_only=True)
    try:
        rows = conn.execute("""
            SELECT c.id AS journal_id, c.name AS journal_name,
                   cy.id AS year_id, cy.name AS year_name,
                   COUNT(pc.paper_id) AS cnt
            FROM collections c
            JOIN collections cy ON cy.parent_id = c.id
            JOIN paper_collections pc ON pc.collection_id = cy.id
            WHERE c.parent_id IS NULL
            GROUP BY c.id, cy.id
            ORDER BY c.name, cy.name DESC
        """).fetchall()
    finally:
        conn.close()
    
    from collections import OrderedDict
    tree_map = OrderedDict()
    for row in rows:
        jid = row['journal_id']
        jname = row['journal_name'].strip()
        if jid not in tree_map:
            tree_map[jid] = {'id': jid, 'name': jname, 'count': 0, 'years': []}
        tree_map[jid]['years'].append({
            'id': row['year_id'],
            'name': row['year_name'].strip(),
            'count': row['cnt'],
        })
        tree_map[jid]['count'] += row['cnt']
    
    result = {"tree": list(tree_map.values()), "total_journals": len(tree_map)}
    json_str = json.dumps(result, ensure_ascii=False)
    _tree_cache = {"data": result, "json": json_str, "ts": time.time()}
    
    return Response(content=json_str, media_type="application/json")

@app.get("/api/collection/{collection_id}/papers")
def get_collection_papers(
    collection_id: int,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    sort: str = Query("volume", pattern="^(year|title|volume)$"),
):
    """Get papers in a specific collection (journal or year)."""
    conn = db._connect(read_only=True)
    try:
        # Get collection info
        col = conn.execute(
            "SELECT id, name FROM collections WHERE id = ?", (collection_id,)
        ).fetchone()
        if not col:
            raise HTTPException(status_code=404, detail="Collection not found")

        if sort == "year":
            order = "ORDER BY p.year DESC, p.title"
        elif sort == "title":
            order = "ORDER BY p.title"
        else:
            order = "ORDER BY CAST(p.volume AS INTEGER) DESC, CAST(p.issue AS INTEGER) DESC"

        # Check if this is a leaf (year) or parent (journal)
        has_children = conn.execute(
            "SELECT COUNT(*) FROM collections WHERE parent_id = ?", (collection_id,)
        ).fetchone()[0] > 0

        if has_children:
            # Journal level: get papers from all child years
            count_sql = """
                SELECT COUNT(DISTINCT p.id) FROM papers p
                JOIN paper_collections pc ON p.id = pc.paper_id
                WHERE pc.collection_id IN (
                    SELECT id FROM collections WHERE parent_id = ?
                )
            """
            papers_sql = f"""
                SELECT DISTINCT p.id, p.doi, p.title, p.abstract,
                       p.publication_title, p.year, p.volume, p.issue, p.pages
                FROM papers p
                JOIN paper_collections pc ON p.id = pc.paper_id
                WHERE pc.collection_id IN (
                    SELECT id FROM collections WHERE parent_id = ?
                )
                {order}
                LIMIT ? OFFSET ?
            """
            total = conn.execute(count_sql, (collection_id,)).fetchone()[0]
            rows = conn.execute(papers_sql, (collection_id, limit, offset)).fetchall()
        else:
            # Year level: direct query
            count_sql = """
                SELECT COUNT(*) FROM paper_collections WHERE collection_id = ?
            """
            papers_sql = f"""
                SELECT p.id, p.doi, p.title, p.abstract,
                       p.publication_title, p.year, p.volume, p.issue, p.pages
                FROM papers p
                JOIN paper_collections pc ON p.id = pc.paper_id
                WHERE pc.collection_id = ?
                {order}
                LIMIT ? OFFSET ?
            """
            total = conn.execute(count_sql, (collection_id,)).fetchone()[0]
            rows = conn.execute(papers_sql, (collection_id, limit, offset)).fetchall()

        return {
            "collection": {"id": col['id'], "name": col['name'].strip()},
            "total": total,
            "limit": limit,
            "offset": offset,
            "results": [dict(r) for r in rows],
        }
    finally:
        conn.close()

# ─── Update APIs ───────────────────────────────────────────────

LOG_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'logs', 'update_log.json')
LOCK_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'logs', 'update.lock')

def _load_logs():
    if os.path.exists(LOG_FILE):
        try:
            with open(LOG_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except:
            return []
    return []

@app.get("/api/update/logs")
def get_update_logs(limit: int = Query(20, ge=1, le=100)):
    """Get recent update logs."""
    logs = _load_logs()
    # Return most recent first
    logs = logs[-limit:][::-1]
    return {"logs": logs, "total": len(logs)}

@app.get("/api/update/status")
def get_update_status():
    """Check if an update is running."""
    is_running = os.path.exists(LOCK_FILE)
    # Check if the lock is stale (> 2 hours)
    if is_running:
        try:
            mtime = os.path.getmtime(LOCK_FILE)
            if time.time() - mtime > 7200:
                is_running = False
        except:
            pass
    return {"is_running": is_running}

@app.post("/api/update/trigger")
def trigger_update():
    """Manually trigger an incremental update."""
    import subprocess
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'daily_update.py')
    
    if not os.path.exists(script):
        raise HTTPException(status_code=500, detail="Update script not found")
    
    if os.path.exists(LOCK_FILE):
        try:
            mtime = os.path.getmtime(LOCK_FILE)
            if time.time() - mtime < 7200:
                return {"status": "skipped", "message": "Update already in progress"}
        except:
            pass
    
    try:
        subprocess.Popen(
            [sys.executable, script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0,
        )
        return {"status": "triggered", "message": "Update started"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# ─── Static Files ─────────────────────────────────────────────

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
if os.path.exists(STATIC_DIR):
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")

# ─── Main ─────────────────────────────────────────────────────

def main():
    import uvicorn
    print(f"Database: {DB_PATH}")
    print(f"Papers:   {db.stats()['total_papers']:,}")
    print(f"Starting server at http://127.0.0.1:8080")
    uvicorn.run(app, host="127.0.0.1", port=8080, log_level="info")

if __name__ == "__main__":
    main()