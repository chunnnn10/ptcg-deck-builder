"""Standalone and container migrator; use database.init_db and its verified bundle (001–009+)."""
import database


def main():
    database.init_db()


if __name__ == '__main__':
    main()
