
import tempfile
import unittest
from pathlib import Path

from database.auctions import (
    init_auction_tables,
    create_auction,
    list_auctions,
    place_bid,
    get_highest_bid,
    get_bid_history,
    close_auction,
)


class TestAuctions(unittest.TestCase):

    def setUp(self):
        # Every test gets its own temporary database.
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"

        init_auction_tables(self.db_path)

        self.auction_id = create_auction(
            seller_id=1,
            title="Wireless Headphones",
            starting_price=5000,
            db_path=self.db_path
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_create_and_list(self):
        auctions = list_auctions(self.db_path)

        self.assertEqual(len(auctions), 1)
        self.assertEqual(
            auctions[0]["title"],
            "Wireless Headphones"
        )
        self.assertEqual(auctions[0]["current_price"], 5000)

    def test_valid_bid(self):
        place_bid(self.auction_id, 2, 7500, self.db_path)

        self.assertEqual(
            get_highest_bid(self.auction_id, self.db_path),
            7500
        )

    def test_lower_bid_rejected(self):
        place_bid(self.auction_id, 2, 7500, self.db_path)

        with self.assertRaises(ValueError):
            place_bid(
                self.auction_id, 3, 6000, self.db_path
            )

    def test_seller_cannot_bid(self):
        with self.assertRaises(ValueError):
            place_bid(
                self.auction_id, 1, 8000, self.db_path
            )

    def test_nonexistent_auction(self):
        with self.assertRaises(ValueError):
            place_bid(9999, 2, 10000, self.db_path)

    def test_bid_history(self):
        place_bid(self.auction_id, 2, 7500, self.db_path)
        place_bid(self.auction_id, 3, 9000, self.db_path)

        history = get_bid_history(
            self.auction_id, self.db_path
        )

        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["amount"], 9000)

    def test_closed_auction_rejects_bids(self):
        close_auction(self.auction_id, 1, self.db_path)

        with self.assertRaises(ValueError):
            place_bid(
                self.auction_id, 2, 8000, self.db_path
            )


if __name__ == "__main__":
    unittest.main()
