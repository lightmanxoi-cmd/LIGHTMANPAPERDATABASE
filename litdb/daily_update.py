#!/usr/bin/env python3
"""
LitDB Daily Incremental Update — 每日增量更新
- 遍历数据库中所有期刊，为每个期刊查询最新论文
- 记录更新日志到 logs/update_log.json
- 支持手动触发和定时任务调用
"""

import sys, os, time, json, re, sqlite3, traceback
from datetime import datetime, timezone, timedelta
from collections import OrderedDict

import requests

# ─── Config ──────────────────────────────────────────────────
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(SCRIPT_DIR)
DB = os.path.join(PROJECT_DIR, 'papers.db')
LOG_DIR = os.path.join(PROJECT_DIR, 'logs')
LOG_FILE = os.path.join(LOG_DIR, 'update_log.json')
LOCK_FILE = os.path.join(LOG_DIR, 'update.lock')

CROSSREF_WORKS = "https://api.crossref.org/works"
RATE_LIMIT = 0.12  # seconds between API calls
MAX_RETRIES = 3
RETRY_DELAY = 5
CURRENT_YEAR = 2026

# Ensure log directory exists
os.makedirs(LOG_DIR, exist_ok=True)

# ─── Logging ─────────────────────────────────────────────────
_batch_log = []  # in-memory batch log for current run

def log(msg):
    """Print and buffer log message."""
    ts = datetime.now().strftime('%H:%M:%S')
    line = f"[{ts}] {msg}"
    print(line)
    _batch_log.append(line)

def current_timestamp():
    """ISO 8601 timestamp in Asia/Shanghai timezone."""
    tz = timezone(timedelta(hours=8))
    return datetime.now(tz).isoformat()

# ─── Lock ────────────────────────────────────────────────────
def acquire_lock():
    """Try to acquire update lock. Returns True if acquired."""
    if os.path.exists(LOCK_FILE):
        # Check if lock is stale (> 2 hours)
        try:
            mtime = os.path.getmtime(LOCK_FILE)
            if time.time() - mtime > 7200:
                log("Stale lock detected, removing...")
                os.remove(LOCK_FILE)
            else:
                return False
        except:
            return False
    with open(LOCK_FILE, 'w') as f:
        f.write(str(os.getpid()))
    return True

def release_lock():
    """Release update lock."""
    try:
        if os.path.exists(LOCK_FILE):
            os.remove(LOCK_FILE)
    except:
        pass

# ─── Log Persistence ─────────────────────────────────────────
def load_logs():
    """Load existing update logs."""
    if os.path.exists(LOG_FILE):
        try:
            with open(LOG_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except:
            return []
    return []

def save_logs(logs):
    """Save update logs, keeping last 100 entries."""
    logs = logs[-100:]
    with open(LOG_FILE, 'w', encoding='utf-8') as f:
        json.dump(logs, f, ensure_ascii=False, indent=2)

def append_run_log(run_info):
    """Append a run log entry."""
    logs = load_logs()
    logs.append(run_info)
    save_logs(logs)

# ─── Crossref API ────────────────────────────────────────────
def clean_html(text):
    """Remove HTML tags from text."""
    if not text:
        return ''
    return re.sub(r'<[^>]+>', '', text).replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>')

def fetch_crossref_page(issn, year, cursor="*", rows=1000):
    """Fetch one page from Crossref API."""
    url = f"{CROSSREF_WORKS}?filter=issn:{issn},from-pub-date:{year}-01-01,until-pub-date:{year}-12-31&rows={rows}&cursor={cursor}"
    
    for attempt in range(MAX_RETRIES):
        try:
            resp = requests.get(url, timeout=30, headers={
                'User-Agent': 'LitDB/1.0 (mailto:literature@example.com)',
                'Accept': 'application/json',
            })
            if resp.status_code == 429:
                time.sleep(RETRY_DELAY * (attempt + 1))
                continue
            elif resp.status_code != 200:
                time.sleep(2)
                continue
            
            data = resp.json()
            msg = data.get('message', {})
            items = msg.get('items', [])
            total = msg.get('total-results', 0)
            next_cursor = msg.get('next-cursor', None)
            return items, total, next_cursor
        except Exception as e:
            time.sleep(2)
            continue
    
    return [], 0, None

def parse_crossref_item(item):
    """Parse a Crossref work item into paper fields."""
    try:
        doi = item.get('DOI', '')
        if not doi:
            return None
        
        title_list = item.get('title', [''])
        title = title_list[0] if title_list else ''
        abstract = clean_html(item.get('abstract', ''))
        container = item.get('container-title', [''])
        pub_title = container[0] if container else ''
        issn_list = item.get('ISSN', [])
        issn = issn_list[0] if issn_list else ''
        volume = item.get('volume', '')
        issue = item.get('issue', '')
        page = item.get('page', '')
        publisher = item.get('publisher', '')
        pub_date = item.get('published-print', {}) or item.get('published-online', {}) or {}
        date_parts = pub_date.get('date-parts', [[0]])
        year = date_parts[0][0] if date_parts and date_parts[0] else 0
        url = item.get('URL', '')
        resource = item.get('resource', {})
        primary_url = resource.get('primary', {}).get('URL', url)
        authors = []
        for author in item.get('author', []):
            family = author.get('family', '')
            given = author.get('given', '')
            if family:
                authors.append((family, given))
        language = item.get('language', '')
        short_container = item.get('short-container-title', [''])
        journal_abbr = short_container[0] if short_container else ''
        
        return {
            'doi': doi, 'title': title, 'abstract': abstract,
            'publication_title': pub_title, 'issn': issn,
            'volume': str(volume) if volume else '',
            'issue': str(issue) if issue else '',
            'pages': str(page) if page else '',
            'publisher': publisher, 'year': int(year) if year else 0,
            'url': primary_url, 'journal_abbr': journal_abbr,
            'language': language, 'authors': authors,
        }
    except Exception:
        return None

# ─── Abstract Filling ────────────────────────────────────────
PUBMED_ESEARCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
PUBMED_EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
EUROPEPMC_SEARCH = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
CROSSREF_WORK = "https://api.crossref.org/works"

def fetch_pubmed_abstract(doi):
    """Fetch abstract from PubMed by DOI."""
    try:
        params = {
            'db': 'pubmed', 'term': f'{doi}[doi]', 'retmax': 1,
            'retmode': 'json', 'sort': 'relevance',
        }
        resp = requests.get(PUBMED_ESEARCH, params=params, timeout=15,
            headers={'User-Agent': 'LitDB/1.0 (mailto:literature@example.com)'})
        if resp.status_code != 200:
            return None
        data = resp.json()
        ids = data.get('esearchresult', {}).get('idlist', [])
        if not ids:
            return None

        params2 = {
            'db': 'pubmed', 'id': ids[0], 'retmode': 'xml',
            'rettype': 'abstract',
        }
        resp2 = requests.get(PUBMED_EFETCH, params=params2, timeout=15,
            headers={'User-Agent': 'LitDB/1.0 (mailto:literature@example.com)'})
        if resp2.status_code != 200:
            return None

        import xml.etree.ElementTree as ET
        root = ET.fromstring(resp2.text)
        abstracts = []
        for ab in root.iter('AbstractText'):
            label = ab.get('Label', '')
            text = ab.text or ''
            text = ' '.join(ab.itertext()) if not text else text
            if label:
                abstracts.append(f"{label}: {text}")
            else:
                abstracts.append(text)
        return ' '.join(abstracts) if abstracts else None
    except Exception:
        return None

def fetch_europepmc_abstract(doi):
    """Fetch abstract from Europe PMC by DOI."""
    try:
        params = {
            'query': f'doi:{doi}', 'format': 'json',
            'resultType': 'core', 'pageSize': 1,
        }
        resp = requests.get(EUROPEPMC_SEARCH, params=params, timeout=15,
            headers={'User-Agent': 'LitDB/1.0 (mailto:literature@example.com)'})
        if resp.status_code != 200:
            return None
        data = resp.json()
        results = data.get('resultList', {}).get('result', [])
        if not results:
            return None
        abstract = results[0].get('abstractText', '')
        return clean_html(abstract) if abstract else None
    except Exception:
        return None

def fetch_crossref_abstract(doi):
    """Fetch individual paper abstract from Crossref by DOI."""
    try:
        url = f"{CROSSREF_WORK}/{doi}"
        resp = requests.get(url, timeout=15, headers={
            'User-Agent': 'LitDB/1.0 (mailto:literature@example.com)',
            'Accept': 'application/json',
        })
        if resp.status_code != 200:
            return None
        data = resp.json()
        msg = data.get('message', {})
        abstract = msg.get('abstract', '')
        return clean_html(abstract) if abstract else None
    except Exception:
        return None

def fill_abstracts_for_new_papers(conn, paper_ids):
    """
    Multi-source abstract filling for newly imported papers.
    Order: PubMed → Europe PMC → Crossref (individual DOI lookup)
    Returns: number of abstracts filled.
    """
    if not paper_ids:
        return 0
    
    # Get papers without abstracts
    placeholders = ','.join('?' * len(paper_ids))
    rows = conn.execute(f"""
        SELECT id, doi, publication_title
        FROM papers
        WHERE id IN ({placeholders}) AND (abstract IS NULL OR abstract = '')
    """, paper_ids).fetchall()
    
    if not rows:
        return 0
    
    filled = 0
    total = len(rows)
    
    for i, row in enumerate(rows):
        paper_id = row['id']
        doi = row['doi']
        pub_title = row['publication_title'] or ''
        
        if not doi:
            continue
        
        # Determine strategy based on journal
        abstract = None
        source = None
        
        # Strategy 1: PubMed (for Nature, Science, medical journals)
        if 'nature' in pub_title.lower() or 'science' in pub_title.lower() or 'cell' in pub_title.lower() or 'lancet' in pub_title.lower():
            abstract = fetch_pubmed_abstract(doi)
            source = 'PubMed'
        
        # Strategy 2: Europe PMC (for Science, etc.)
        if not abstract:
            abstract = fetch_europepmc_abstract(doi)
            source = 'EuropePMC'
        
        # Strategy 3: Crossref individual DOI
        if not abstract:
            abstract = fetch_crossref_abstract(doi)
            source = 'Crossref'
        
        if abstract and len(abstract.strip()) > 20:
            conn.execute(
                "UPDATE papers SET abstract = ? WHERE id = ?",
                (abstract.strip(), paper_id)
            )
            filled += 1
        
        # Rate limit between requests
        if (i + 1) % 5 == 0:
            time.sleep(0.2)
    
    if filled > 0:
        conn.commit()
    
    return filled

# ─── Database Helpers ────────────────────────────────────────
def get_all_journals(conn):
    """Get all journals from the database with their ISSNs."""
    cur = conn.cursor()
    # Get all top-level collections with their ISSNs
    journals = cur.execute("""
        SELECT c.id, c.name,
               (SELECT p.issn FROM papers p
                JOIN paper_collections pc ON p.id = pc.paper_id
                WHERE pc.collection_id IN (
                    SELECT cy.id FROM collections cy WHERE cy.parent_id = c.id
                ) AND p.issn != ''
                LIMIT 1) as issn,
               (SELECT MAX(CAST(cy.name AS INTEGER)) FROM collections cy
                WHERE cy.parent_id = c.id) as max_year
        FROM collections c
        WHERE c.parent_id IS NULL
        ORDER BY c.name
    """).fetchall()
    
    result = []
    for row in journals:
        jname = row[1].strip() if row[1] else ''
        issn = row[2] if row[2] else ''
        max_year = row[3] if row[3] else 0
        result.append({
            'id': row[0],
            'name': jname,
            'issn': issn,
            'max_year': max_year,
        })
    return result

def find_collection_id(conn, journal_name, year):
    """Find or create collection for journal/year."""
    cur = conn.cursor()
    
    # Find journal collection
    journal_col = cur.execute(
        "SELECT id FROM collections WHERE name = ? AND parent_id IS NULL",
        (journal_name,)
    ).fetchone()
    
    if not journal_col:
        cur.execute(
            "INSERT INTO collections (name, parent_id) VALUES (?, NULL)",
            (journal_name,)
        )
        journal_id = cur.lastrowid
    else:
        journal_id = journal_col[0]
    
    # Find or create year collection
    year_str = str(year)
    year_col = cur.execute(
        "SELECT id FROM collections WHERE name = ? AND parent_id = ?",
        (year_str, journal_id)
    ).fetchone()
    
    if not year_col:
        cur.execute(
            "INSERT INTO collections (name, parent_id) VALUES (?, ?)",
            (year_str, journal_id)
        )
        year_id = cur.lastrowid
    else:
        year_id = year_col[0]
    
    conn.commit()
    return year_id

def import_paper(cur, paper, collection_map):
    """Import a single paper and return (paper_id, is_new)."""
    # Build authors_text
    authors_text = '; '.join(f"{last} {first}" for last, first in paper['authors'])
    
    cur.execute("""
        INSERT OR IGNORE INTO papers 
        (doi, title, abstract, publication_title, issn, volume, issue, pages, 
         publisher, year, url, journal_abbr, language, authors_text)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        paper['doi'], paper['title'], paper['abstract'],
        paper['publication_title'], paper['issn'], paper['volume'],
        paper['issue'], paper['pages'], paper['publisher'],
        paper['year'], paper['url'], paper['journal_abbr'],
        paper['language'], authors_text,
    ))
    
    if cur.rowcount == 0:
        return None, False  # already exists
    
    paper_id = cur.lastrowid
    
    # Insert authors
    for idx, (last_name, first_name) in enumerate(paper['authors']):
        cur.execute("""
            INSERT OR IGNORE INTO authors (last_name, first_name)
            VALUES (?, ?)
        """, (last_name, first_name))
        
        author_id = cur.execute("""
            SELECT id FROM authors WHERE last_name = ? AND first_name = ?
        """, (last_name, first_name)).fetchone()
        
        if author_id:
            cur.execute("""
                INSERT OR IGNORE INTO paper_authors (paper_id, author_id, order_index)
                VALUES (?, ?, ?)
            """, (paper_id, author_id[0], idx))
    
    # Link to collection
    year_str = str(paper['year'])
    key = (paper['publication_title'].strip(), year_str)
    if key in collection_map:
        col_id = collection_map[key]
        cur.execute("""
            INSERT OR IGNORE INTO paper_collections (paper_id, collection_id)
            VALUES (?, ?)
        """, (paper_id, col_id))
    
    return paper_id, True

# ─── Main Update Logic ───────────────────────────────────────
def run_update():
    """Run the daily incremental update for all journals."""
    global _batch_log
    _batch_log = []
    
    run_start = datetime.now()
    run_info = {
        'timestamp': current_timestamp(),
        'status': 'running',
        'journals_checked': 0,
        'journals_updated': 0,
        'total_new_papers': 0,
        'total_skipped': 0,
        'abstracts_filled': 0,
        'errors': [],
        'details': [],
        'duration_seconds': 0,
        'log': [],
    }
    
    if not acquire_lock():
        log("Another update is already running, exiting.")
        run_info['status'] = 'skipped'
        run_info['log'] = _batch_log.copy()
        run_info['duration_seconds'] = (datetime.now() - run_start).total_seconds()
        append_run_log(run_info)
        return run_info
    
    log("=" * 60)
    log("LitDB Daily Incremental Update")
    log(f"Started at: {run_info['timestamp']}")
    log("=" * 60)
    
    conn = None
    try:
        conn = sqlite3.connect(DB)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=OFF")
        conn.execute("PRAGMA busy_timeout=120000")
        
        journals = get_all_journals(conn)
        log(f"\nFound {len(journals)} journals in database")
        
        journals_with_issn = [j for j in journals if j['issn']]
        journals_without_issn = [j for j in journals if not j['issn']]
        
        if journals_without_issn:
            log(f"Warning: {len(journals_without_issn)} journals without ISSN, skipping:")
            for j in journals_without_issn:
                log(f"  - {j['name']}")
        
        # Process journals with ISSN
        new_paper_ids = []  # Track new paper IDs for abstract filling
        
        for j in journals_with_issn:
            jname = j['name']
            issn = j['issn']
            max_year = j['max_year']
            
            run_info['journals_checked'] += 1
            
            # Determine which years to check: most recent year in DB + current year
            years_to_check = set()
            if max_year > 0:
                years_to_check.add(max_year)
                # Also check if there's a gap between max_year and current year
                for y in range(max_year + 1, CURRENT_YEAR + 1):
                    years_to_check.add(y)
            else:
                years_to_check.add(CURRENT_YEAR)
            
            if not years_to_check:
                continue
            
            journal_new = 0
            journal_skipped = 0
            journal_detail = {
                'journal': jname,
                'issn': issn,
                'years_checked': sorted(years_to_check),
                'new_papers': 0,
                'skipped': 0,
            }
            
            collection_map = {}
            
            for year in sorted(years_to_check):
                # Ensure year collection exists
                year_id = find_collection_id(conn, jname, year)
                collection_map[(jname, year_str := str(year))] = year_id
                
                # Get existing DOIs for this journal
                existing_dois = set()
                doi_rows = conn.execute("""
                    SELECT DISTINCT p.doi FROM papers p
                    WHERE p.publication_title = ? AND p.doi != ''
                """, (jname,)).fetchall()
                for r in doi_rows:
                    existing_dois.add(r[0])
                
                cursor = "*"
                page = 0
                year_new = 0
                
                while cursor:
                    time.sleep(RATE_LIMIT)
                    items, total, next_cursor = fetch_crossref_page(issn, year, cursor)
                    
                    if not items:
                        break
                    
                    if page == 0 and total == 0:
                        break
                    
                    cur = conn.cursor()
                    for item in items:
                        parsed = parse_crossref_item(item)
                        if parsed and parsed['doi'] not in existing_dois:
                            paper_id, is_new = import_paper(cur, parsed, collection_map)
                            if is_new:
                                year_new += 1
                                existing_dois.add(parsed['doi'])
                                new_paper_ids.append(paper_id)
                            else:
                                journal_skipped += 1
                        elif parsed:
                            journal_skipped += 1
                    
                    conn.commit()
                    cursor = next_cursor
                    page += 1
                
                if year_new > 0:
                    log(f"  {jname} [{year}]: +{year_new} new papers")
                    journal_new += year_new
            
            journal_detail['new_papers'] = journal_new
            journal_detail['skipped'] = journal_skipped
            run_info['details'].append(journal_detail)
            run_info['total_new_papers'] += journal_new
            run_info['total_skipped'] += journal_skipped
            
            if journal_new > 0:
                run_info['journals_updated'] += 1
        
        # Rebuild FTS5 index if new papers were added
        if run_info['total_new_papers'] > 0:
            log(f"\nRebuilding FTS5 index...")
            conn.execute("INSERT INTO papers_fts(papers_fts) VALUES('rebuild')")
            conn.commit()
            log("FTS5 index rebuilt.")
        
        # Fill abstracts for newly imported papers using multi-source lookup
        if new_paper_ids:
            log(f"\nFilling abstracts for {len(new_paper_ids)} new papers...")
            filled = fill_abstracts_for_new_papers(conn, new_paper_ids)
            run_info['abstracts_filled'] = filled
            log(f"Abstracts filled: {filled}")
        
        run_info['status'] = 'completed'
        
    except Exception as e:
        log(f"ERROR: {e}")
        log(traceback.format_exc())
        run_info['status'] = 'failed'
        run_info['errors'].append(str(e))
    finally:
        if conn:
            conn.close()
        release_lock()
    
    run_info['duration_seconds'] = round((datetime.now() - run_start).total_seconds(), 1)
    run_info['log'] = _batch_log.copy()
    
    log(f"\nUpdate finished: {run_info['status']}")
    log(f"Duration: {run_info['duration_seconds']}s")
    log(f"Journals checked: {run_info['journals_checked']}")
    log(f"Journals updated: {run_info['journals_updated']}")
    log(f"New papers: {run_info['total_new_papers']}")
    log(f"Abstracts filled: {run_info['abstracts_filled']}")
    log(f"Skipped: {run_info['total_skipped']}")
    
    append_run_log(run_info)
    return run_info


if __name__ == "__main__":
    run_update()