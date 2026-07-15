#!/usr/bin/env python3
"""
litdb CLI — command-line search tool for the literature database.
Usage:
    litdb search "reinforcement learning robotics"
    litdb search "grasping" --journal "Science Robotics" --year 2023
    litdb lookup 10.1126/scirobotics.abc1234
    litdb stats
    litdb list-journals
"""

import argparse
import sys
import os
import json
import time

# Add parent dir to path for direct script execution
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from litdb import LiteratureDB

DEFAULT_DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'papers.db')


def format_paper(paper: dict, show_abstract: bool = False) -> str:
    """Format a single paper for display."""
    lines = [
        f"[{paper.get('id','?')}] {paper.get('title','Untitled')}",
        f"  DOI: {paper.get('doi','N/A')}",
        f"  Journal: {paper.get('publication_title','?')} ({paper.get('year','?')}) "
        f"Vol.{paper.get('volume','?')} Issue.{paper.get('issue','?')} pp.{paper.get('pages','?')}",
    ]
    if show_abstract and paper.get('abstract'):
        ab = paper['abstract'][:300]
        if len(paper['abstract']) > 300:
            ab += '...'
        lines.append(f"  Abstract: {ab}")
    return '\n'.join(lines)


def cmd_search(args):
    db = LiteratureDB(args.db)
    t0 = time.time()
    results = db.search(
        query=args.query,
        journal=args.journal,
        year_from=args.year_from,
        year_to=args.year_to,
        limit=args.limit,
        offset=args.offset,
        sort=args.sort
    )
    elapsed = time.time() - t0

    # Count total (without limit)
    total = db.count(
        args.query,
        journal=args.journal,
        year_from=args.year_from,
        year_to=args.year_to
    )

    print(f"Found {total:,} results ({elapsed*1000:.0f}ms), showing {len(results)}", flush=True)
    print("-" * 70)

    for i, paper in enumerate(results, 1):
        print(f"\n{args.offset + i}. {format_paper(paper, show_abstract=args.abstract)}")

    if args.output:
        if args.output.endswith('.json'):
            db.export_json(results, args.output)
        elif args.output.endswith('.csv'):
            db.export_csv(results, args.output)
        print(f"\nResults saved to {args.output}")


def cmd_lookup(args):
    db = LiteratureDB(args.db)
    paper = db.get_by_doi(args.doi)
    if not paper:
        print(f"Paper not found: {args.doi}")
        sys.exit(1)

    print(format_paper(paper, show_abstract=True))
    print(f"\nAuthors ({len(paper.get('authors', []))}):")
    for a in paper.get('authors', []):
        print(f"  {a['first_name']} {a['last_name']}")


def cmd_stats(args):
    db = LiteratureDB(args.db)
    s = db.stats()
    print("Database Statistics")
    print("=" * 40)
    print(f"  Total papers:      {s['total_papers']:,}")
    print(f"  Total authors:     {s['total_authors']:,}")
    print(f"  Total collections: {s['total_collections']:,}")
    print(f"  Year range:        {s['year_range'][0]} - {s['year_range'][1]}")
    print(f"  Database size:     {s['db_size_mb']} MB")


def cmd_list_journals(args):
    db = LiteratureDB(args.db)
    journals = db.list_journals(min_papers=args.min_papers)
    print(f"{'Journal':<60} {'Papers':>8}")
    print("-" * 70)
    for j in journals:
        print(f"{j['publication_title']:<60} {j['cnt']:>8,}")


def main():
    parser = argparse.ArgumentParser(
        description='litdb — Literature Database Search Tool',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  litdb search "reinforcement learning robot"
  litdb search "SLAM" --journal "IEEE Transactions on Robotics" --year 2022
  litdb lookup 10.1126/scirobotics.adg1234
  litdb stats
  litdb list-journals
        """
    )
    parser.add_argument('--db', default=DEFAULT_DB, help='Path to database file')

    sub = parser.add_subparsers(dest='command', help='Subcommands')

    # search
    p_search = sub.add_parser('search', help='Full-text search')
    p_search.add_argument('query', help='Search query (supports AND, OR, NOT, *)')
    p_search.add_argument('-j', '--journal', help='Filter by journal name')
    p_search.add_argument('--year-from', type=int, help='Start year')
    p_search.add_argument('--year-to', type=int, help='End year')
    p_search.add_argument('-y', '--year', type=int, help='Single year (shortcut for --year-from & --year-to)')
    p_search.add_argument('-l', '--limit', type=int, default=20, help='Max results')
    p_search.add_argument('-o', '--offset', type=int, default=0, help='Offset for pagination')
    p_search.add_argument('-s', '--sort', default='relevance', choices=['relevance', 'year'])
    p_search.add_argument('-a', '--abstract', action='store_true', help='Show abstract in output')
    p_search.add_argument('--output', help='Export results to JSON or CSV file')

    # lookup
    p_lookup = sub.add_parser('lookup', help='Look up paper by DOI')
    p_lookup.add_argument('doi', help='DOI identifier')

    # stats
    sub.add_parser('stats', help='Show database statistics')

    # list-journals
    p_list = sub.add_parser('list-journals', help='List all journals')
    p_list.add_argument('-m', '--min-papers', type=int, default=100, help='Minimum paper count')

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(1)

    # Handle --year shortcut
    if hasattr(args, 'year') and args.year:
        if args.year_from is None:
            args.year_from = args.year
        if args.year_to is None:
            args.year_to = args.year

    if args.command == 'search':
        cmd_search(args)
    elif args.command == 'lookup':
        cmd_lookup(args)
    elif args.command == 'stats':
        cmd_stats(args)
    elif args.command == 'list-journals':
        cmd_list_journals(args)


if __name__ == '__main__':
    main()