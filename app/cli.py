"""Server-side commands. Run inside the container, for example:

    docker compose exec app python -m app.cli set-password
"""
import getpass
import sys

from . import auth, db


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        print("Commands: set-password, end-sessions")
        return 0
    db.pool.open(wait=True, timeout=30)
    db.migrate()
    cmd = argv[0]
    if cmd == "set-password":
        first = getpass.getpass("New Workshop password (at least 10 characters): ")
        again = getpass.getpass("Same password again: ")
        if first != again:
            print("The two passwords differ. Nothing changed.")
            return 1
        try:
            auth.set_password(first)
        except ValueError as e:
            print(e)
            return 1
        print("Password set.")
        return 0
    if cmd == "end-sessions":
        auth.end_all_sessions()
        print("All browser sessions are signed out.")
        return 0
    print(f"Unknown command {cmd}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
