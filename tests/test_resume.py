from __future__ import annotations

import csv
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import main as checker


class FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self.payload = payload or {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise checker.requests.HTTPError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        return self.payload


class ResumeAndCheckpointTests(unittest.TestCase):
    def write_input(self, path: Path) -> None:
        path.write_text(
            "product_id,product_name,search_query\n"
            "1001,Test product one,query one\n"
            "1002,Test product two,query two\n",
            encoding="utf-8-sig",
        )

    def read_output(self, path: Path) -> list[dict[str, str]]:
        with path.open("r", newline="", encoding="utf-8-sig") as file:
            return list(csv.DictReader(file))

    def run_cli(self, input_path: Path, output_path: Path, responses, resume=False) -> int:
        argv = [
            "main.py",
            str(input_path),
            "--output",
            str(output_path),
            "--delay",
            "0",
        ]
        if resume:
            argv.append("--resume")

        with patch.object(sys, "argv", argv), patch.object(
            checker.requests, "get", side_effect=responses
        ), redirect_stdout(io.StringIO()):
            return checker.main()

    def test_http_490_stops_immediately_and_saves_checkpoint(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            input_path = root / "products.csv"
            output_path = root / "results.csv"
            self.write_input(input_path)

            responses = [FakeResponse(490)]
            result = self.run_cli(input_path, output_path, responses)

            rows = self.read_output(output_path)
            self.assertEqual(result, 0)
            self.assertEqual(len(responses), 1)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["match_status"], "توقف به‌دلیل محدودیت دسترسی ترب")
            self.assertIn("490", rows[0]["error"])

    def test_resume_keeps_successes_even_when_first_pending_row_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            input_path = root / "products.csv"
            output_path = root / "results.csv"
            self.write_input(input_path)

            checker.write_output(
                output_path,
                [
                    {
                        "product_id": "1002",
                        "product_name": "Test product two",
                        "search_query": "query two",
                        "torob_title": "Matched product two",
                        "min_price_toman": "250000",
                        "seller_count": "3",
                        "torob_url": "https://torob.com/p/example/",
                        "match_score": "100",
                        "match_status": "تطبیق مناسب",
                        "error": "",
                    }
                ],
            )

            responses = [FakeResponse(490)]
            result = self.run_cli(input_path, output_path, responses, resume=True)

            rows = self.read_output(output_path)
            by_id = {row["product_id"]: row for row in rows}
            self.assertEqual(result, 0)
            self.assertEqual(set(by_id), {"1001", "1002"})
            self.assertEqual(by_id["1002"]["torob_title"], "Matched product two")
            self.assertEqual(by_id["1001"]["match_status"], "توقف به‌دلیل محدودیت دسترسی ترب")

    def test_seller_endpoint_block_keeps_search_match_and_price(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            input_path = root / "products.csv"
            output_path = root / "results.csv"
            input_path.write_text(
                "product_id,product_name,search_query\n"
                "1001,query one,query one\n",
                encoding="utf-8-sig",
            )

            search_response = FakeResponse(
                200,
                {
                    "results": [
                        {
                            "name1": "query one",
                            "price": "123450",
                            "random_key": "test-key",
                            "shop_text": "",
                        }
                    ]
                },
            )
            responses = [search_response, FakeResponse(490)]
            result = self.run_cli(input_path, output_path, responses)

            rows = self.read_output(output_path)
            self.assertEqual(result, 0)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["torob_title"], "query one")
            self.assertEqual(rows[0]["min_price_toman"], "123450")
            self.assertEqual(rows[0]["torob_url"], "https://torob.com/p/test-key/")
            self.assertEqual(rows[0]["seller_count"], "")
            self.assertIn("490", rows[0]["error"])


if __name__ == "__main__":
    unittest.main()
