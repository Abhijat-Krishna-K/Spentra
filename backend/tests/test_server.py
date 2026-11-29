import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import Store, make_handler, validate_state  # noqa: E402


def ledger():
    return {
        "owner": "Abhijat",
        "groups": [{"id": "friends", "name": "Friends", "members": ["Asha"]}],
        "receipts": [{
            "id": "one", "merchant": "Cafe", "date": "2026-11-27",
            "items": [{"id": "tea", "name": "Tea", "amount": 2000}],
            "total": 6000, "category": "Food & drink",
            "shares": [{"name": "Abhijat", "amount": 2000}, {"name": "Asha", "amount": 4000}],
            "groupId": "friends", "intent": None, "createdAt": "2026-11-27T12:00:00Z",
        }],
    }


class BackendTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "ledger.db"
        self.store = Store(self.path)
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.store))
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.http.server_port}/api/state"

    def tearDown(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, method="GET", payload=None):
        body = json.dumps(payload).encode() if payload is not None else None
        req = Request(self.url, data=body, method=method, headers={"Content-Type": "application/json"})
        try:
            with urlopen(req, timeout=5) as response:
                return response.status, json.load(response)
        except HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)

    def test_store_roundtrip_and_conflict_do_not_overwrite(self):
        self.assertEqual(self.request()[1]["state"], None)
        state = ledger()
        self.assertEqual(self.request("PUT", {"state": state, "revision": 0})[1]["revision"], 1)
        self.assertEqual(self.request("PUT", {"state": ledger(), "revision": 0})[0], 409)
        self.assertEqual(self.request()[1], {"revision": 1, "state": state})
        self.assertEqual(Store(self.path).read()["state"], state)

    def test_invalid_money_or_split_is_rejected(self):
        bad = ledger()
        bad["receipts"][0]["shares"][0]["amount"] = 1999
        self.assertEqual(self.request("PUT", {"state": bad, "revision": 0})[0], 400)
        bad["receipts"][0]["shares"][0]["amount"] = 2000.0
        self.assertEqual(self.request("PUT", {"state": bad, "revision": 0})[0], 400)
        self.assertEqual(self.request()[1]["revision"], 0)

    def test_invalid_date_and_duplicate_names_are_rejected(self):
        bad = ledger()
        bad["receipts"][0]["date"] = "2026-02-30"
        with self.assertRaises(ValueError):
            validate_state(bad)
        bad = ledger()
        bad["groups"][0]["members"] = ["Abhijat"]
        with self.assertRaises(ValueError):
            validate_state(bad)


if __name__ == "__main__":
    unittest.main()
