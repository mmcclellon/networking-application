
import sqlite3
from .database import DB_PATH
from datetime import datetime, timezone


def get_connection(db_path=DB_PATH):
    connection = sqlite3.connect(db_path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def validate_id(value, name):
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


def validate_amount(value):
    # Prices are represented in cents
    if type(value) is not int or value <= 0:
        raise ValueError("Amount must be a positive integer in cents")


def init_auction_tables(db_path=DB_PATH):
    with get_connection(db_path) as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS auctions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                seller_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                starting_price INTEGER NOT NULL
                    CHECK (starting_price > 0),
                status TEXT NOT NULL DEFAULT 'OPEN'
                    CHECK (status IN ('OPEN', 'CLOSED')),
                created_at TEXT NOT NULL
                    DEFAULT CURRENT_TIMESTAMP
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS bids (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                auction_id INTEGER NOT NULL,
                bidder_id INTEGER NOT NULL,
                amount INTEGER NOT NULL CHECK (amount > 0),
                created_at TEXT NOT NULL
                    DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (auction_id)
                    REFERENCES auctions(id)
            )
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_bids_auction_amount
            ON bids (auction_id, amount DESC)
        """)


def create_auction(seller_id, title, starting_price, db_path=DB_PATH):
    validate_id(seller_id, "Seller ID")
    validate_amount(starting_price)

    if not isinstance(title, str) or not title.strip():
        raise ValueError("Auction title cannot be empty")

    # Generate the timestamp BEFORE inserting the auction
    created_at = datetime.now(timezone.utc).isoformat()

    with get_connection(db_path) as connection:
        cursor = connection.execute("""
            INSERT INTO auctions (
                seller_id,
                title,
                starting_price,
                created_at
            )
            VALUES (?, ?, ?, ?)
        """, (
            seller_id,
            title.strip(),
            starting_price,
            created_at
        ))

        return cursor.lastrowid


def list_auctions(db_path=DB_PATH):
    with get_connection(db_path) as connection:
        cursor = connection.execute("""
            SELECT
                a.id,
                a.seller_id,
                a.title,
                a.starting_price,
                a.status,
                a.created_at,
                COALESCE(MAX(b.amount), a.starting_price)
                    AS current_price
            FROM auctions AS a
            LEFT JOIN bids AS b
                ON a.id = b.auction_id
            GROUP BY a.id
            ORDER BY a.id DESC
        """)

        return [dict(row) for row in cursor.fetchall()]


def get_highest_bid(auction_id, db_path=DB_PATH):
    validate_id(auction_id, "Auction ID")

    with get_connection(db_path) as connection:
        auction = connection.execute("""
            SELECT id FROM auctions WHERE id = ?
        """, (auction_id,)).fetchone()

        if auction is None:
            raise ValueError("Auction does not exist")

        row = connection.execute("""
            SELECT MAX(amount) AS highest_bid
            FROM bids
            WHERE auction_id = ?
        """, (auction_id,)).fetchone()

        # None means nobody has placed a bid yet
        return row["highest_bid"]


def place_bid(auction_id, bidder_id, amount,
              db_path=DB_PATH):
    validate_id(auction_id, "Auction ID")
    validate_id(bidder_id, "Bidder ID")
    validate_amount(amount)

    connection = get_connection(db_path)

    try:
        # Protect the bid validation/insertion sequence
        # against simultaneous SQLite writers
        connection.execute("BEGIN IMMEDIATE")

        auction = connection.execute("""
            SELECT seller_id, starting_price, status
            FROM auctions
            WHERE id = ?
        """, (auction_id,)).fetchone()

        if auction is None:
            raise ValueError("Auction does not exist")

        if auction["status"] != "OPEN":
            raise ValueError("Auction is closed")

        if auction["seller_id"] == bidder_id:
            raise ValueError(
                "Seller cannot bid on their own auction"
            )

        result = connection.execute("""
            SELECT MAX(amount) AS highest_bid
            FROM bids
            WHERE auction_id = ?
        """, (auction_id,)).fetchone()

        highest = result["highest_bid"]

        current_price = (
            highest if highest is not None
            else auction["starting_price"]
        )

        if amount <= current_price:
            raise ValueError(
                "Bid must exceed the current price"
            )

        created_at = datetime.now(timezone.utc).isoformat()

        cursor = connection.execute("""
            INSERT INTO bids (
                auction_id,
                bidder_id,
                amount,
                created_at
            )
            VALUES (?, ?, ?, ?)
        """, (
            auction_id,
            bidder_id,
            amount,
            created_at
        ))

        connection.commit()
        return cursor.lastrowid

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()


def get_bid_history(auction_id, db_path=DB_PATH):
    validate_id(auction_id, "Auction ID")

    with get_connection(db_path) as connection:
        auction = connection.execute("""
            SELECT id FROM auctions WHERE id = ?
        """, (auction_id,)).fetchone()

        if auction is None:
            raise ValueError("Auction does not exist")

        cursor = connection.execute("""
            SELECT id, auction_id, bidder_id,
                   amount, created_at
            FROM bids
            WHERE auction_id = ?
            ORDER BY amount DESC, id ASC
        """, (auction_id,))

        return [dict(row) for row in cursor.fetchall()]


def close_auction(auction_id, seller_id, db_path=DB_PATH):
    validate_id(auction_id, "Auction ID")
    validate_id(seller_id, "Seller ID")

    with get_connection(db_path) as connection:
        cursor = connection.execute("""
            UPDATE auctions
            SET status = 'CLOSED'
            WHERE id = ?
              AND seller_id = ?
              AND status = 'OPEN'
        """, (auction_id, seller_id))

        if cursor.rowcount == 0:
            raise ValueError(
                "Auction not found, already closed, "
                "or user is not the seller"
            )

        return True
