"""Standalone and container migrator; use exactly the application startup path."""
import database


def main():
    database.init_db()


if __name__ == '__main__':
    main()
