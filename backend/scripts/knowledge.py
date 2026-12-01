"""Trusted local knowledge administration; never prints credentials or documents."""
import argparse
import json

from app.db import init_db, connection, one
from app.knowledge_ingestion.jobs import index_state, process_one


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    grant = sub.add_parser("grant", help="Grant an existing user knowledge:manage using local server access")
    grant.add_argument("username")
    revoke = sub.add_parser("revoke", help="Revoke knowledge management permission")
    revoke.add_argument("username")
    sub.add_parser("state")
    sub.add_parser("work-once")
    args = parser.parse_args()
    init_db()
    if args.command in {"grant", "revoke"}:
        user = one("SELECT id FROM users WHERE username=?", (args.username,))
        if not user:
            raise SystemExit("User does not exist")
        with connection() as db:
            if args.command == "grant":
                db.execute("INSERT OR IGNORE INTO user_permissions VALUES(?,'knowledge:manage')", (user["id"],))
            else:
                db.execute("DELETE FROM user_permissions WHERE user_id=? AND scope='knowledge:manage'", (user["id"],))
        print("Knowledge management permission updated")
    elif args.command == "work-once":
        print(json.dumps({"handled": process_one()}))
    else:
        print(json.dumps(index_state(), ensure_ascii=False))


if __name__ == "__main__":
    main()
