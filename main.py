from __future__ import annotations

import argparse
import csv
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests
from rapidfuzz import fuzz

API_SEARCH = "https://api.torob.com/v4/base-product/search/"
API_SELLERS = "https://api.torob.com/v4/base-product/sellers/"
TOROB_ROOT = "https://torob.com"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "fa-IR,fa;q=0.9,en-US;q=0.8,en;q=0.7",
}
DIGIT_TRANSLATION = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
    "01234567890123456789",
)
HEADER_ALIASES = {
    "product_id": {"product_id", "id", "شناسه محصول", "کد محصول", "شناسه"},
    "product_name": {"product_name", "name", "title", "نام محصول", "عنوان محصول", "نام"},
    "search_query": {
        "search_query", "search_term", "query", "torob_query",
        "عبارت جستجو", "عبارت جست‌وجو", "عبارت جست و جو",
    },
}


class TorobAccessBlockedError(RuntimeError):
    """Raised when Torob refuses or rate-limits API access."""

    def __init__(self, message: str, partial_result: dict[str, Any] | None = None):
        super().__init__(message)
        self.partial_result = partial_result


def normalize_text(value: Any) -> str:
    text = str(value or "").translate(DIGIT_TRANSLATION)
    text = (
        text.replace("ي", "ی")
        .replace("ى", "ی")
        .replace("ك", "ک")
        .replace("ة", "ه")
        .replace("ۀ", "ه")
        .replace("\u200c", " ")
        .replace("\u200f", " ")
        .replace("\ufeff", " ")
    )
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return " ".join(text.casefold().split())


def parse_number(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        number = int(value)
        return number if number > 0 else None

    text = str(value).translate(DIGIT_TRANSLATION).replace(",", "").replace("٫", "")
    match = re.search(r"\d+", text)
    if not match:
        return None
    number = int(match.group())
    return number if number > 0 else None


def parse_seller_count(value: Any) -> int | None:
    if value is None:
        return None
    numbers = re.findall(r"\d+", str(value).translate(DIGIT_TRANSLATION))
    return int(numbers[0]) if numbers else None


def similarity(query: str, title: str) -> int:
    q = normalize_text(query)
    t = normalize_text(title)
    if not q or not t:
        return 0
    partial = fuzz.partial_ratio(q, t)
    token_set = fuzz.token_set_ratio(q, t)
    return round((partial * 0.55) + (token_set * 0.45))


def get_json(url: str, params: dict[str, Any], retries: int = 3) -> dict[str, Any]:
    last_error: Exception | None = None

    for attempt in range(retries):
        try:
            response = requests.get(
                url,
                params=params,
                headers=HEADERS,
                timeout=(10, 30),
            )
            if response.status_code in (403, 429, 490):
                raise TorobAccessBlockedError(
                    f"ترب دسترسی را محدود یا رد کرد (HTTP {response.status_code}). "
                    "برای جلوگیری از ارسال درخواست‌های بی‌فایده، پردازش متوقف شد."
                )
            if response.status_code in (500, 502, 503, 504):
                raise requests.HTTPError(
                    f"Torob returned HTTP {response.status_code}",
                    response=response,
                )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("ساختار پاسخ ترب غیرمنتظره است.")
            return payload
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            if attempt < retries - 1:
                time.sleep(2 ** attempt)

    raise RuntimeError(f"خطا در ارتباط با ترب: {last_error}") from last_error


def search_torob(query: str, size: int) -> list[dict[str, Any]]:
    payload = get_json(
        API_SEARCH,
        {
            "q": query,
            "page": 0,
            "size": size,
            "sort": "-supply",
            "source": "torob_search",
        },
    )
    results = payload.get("results", [])
    if not isinstance(results, list):
        return []
    return [item for item in results if isinstance(item, dict) and not item.get("is_adv")]


def count_sellers(prk: str, card_text: Any) -> int | None:
    count = parse_seller_count(card_text)
    if count is not None:
        return count

    if not prk:
        return None

    payload = get_json(
        API_SELLERS,
        {"prk": prk, "list_type": "products_info"},
    )
    results = payload.get("results", [])
    if isinstance(payload.get("count"), int):
        return payload["count"]
    return len(results) if isinstance(results, list) else None


def torob_product_url(item: dict[str, Any]) -> str:
    prk = str(item.get("random_key") or item.get("prk") or "").strip()
    if prk:
        return f"{TOROB_ROOT}/p/{prk}/"

    relative = item.get("web_client_absolute_url")
    if relative:
        return urljoin(TOROB_ROOT, str(relative))
    return ""


def choose_best_match(query: str, items: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, int, int | None]:
    candidates: list[tuple[int, int, int, dict[str, Any]]] = []

    for item in items:
        title = item.get("name1") or item.get("name2") or ""
        score = similarity(query, title)
        seller_count = parse_seller_count(item.get("shop_text")) or 0
        price = parse_number(item.get("price")) or 10**30
        candidates.append((score, seller_count, -price, item))

    if not candidates:
        return None, 0, None

    candidates.sort(key=lambda row: (row[0], row[1], row[2]), reverse=True)
    best = candidates[0]
    second_score = candidates[1][0] if len(candidates) > 1 else None
    return best[3], best[0], second_score


def read_input(path: Path, query_column: str | None) -> tuple[list[dict[str, str]], str | None]:
    if not path.exists():
        raise FileNotFoundError(f"فایل ورودی پیدا نشد: {path}")

    last_error: Exception | None = None
    content = None
    for encoding in ("utf-8-sig", "cp1256"):
        try:
            content = path.read_text(encoding=encoding)
            break
        except UnicodeDecodeError as exc:
            last_error = exc

    if content is None:
        raise ValueError(f"امکان خواندن CSV وجود ندارد: {last_error}")

    sample = content[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel

    reader = csv.DictReader(content.splitlines(), dialect=dialect)
    if not reader.fieldnames:
        raise ValueError("فایل CSV باید ردیف عنوان ستون‌ها داشته باشد.")

    original_headers = reader.fieldnames
    normalized_headers = {
        normalize_text(header).replace(" ", "_"): header
        for header in original_headers
        if header is not None
    }

    selected_query_column = query_column
    if selected_query_column and selected_query_column not in original_headers:
        key = normalize_text(selected_query_column).replace(" ", "_")
        selected_query_column = normalized_headers.get(key)
        if not selected_query_column:
            raise ValueError(f"ستون جست‌وجو پیدا نشد: {query_column}")

    if not selected_query_column:
        for alias in HEADER_ALIASES["search_query"]:
            key = normalize_text(alias).replace(" ", "_")
            if key in normalized_headers:
                selected_query_column = normalized_headers[key]
                break

    if not selected_query_column:
        for alias in HEADER_ALIASES["product_name"]:
            key = normalize_text(alias).replace(" ", "_")
            if key in normalized_headers:
                selected_query_column = normalized_headers[key]
                break

    if not selected_query_column and len(original_headers) == 1:
        selected_query_column = original_headers[0]

    if not selected_query_column:
        raise ValueError(
            "ستون عبارت جست‌وجو مشخص نیست. از search_query یا product_name استفاده کن."
        )

    rows = [dict(row) for row in reader if row]
    return rows, selected_query_column


def find_column(row: dict[str, str], aliases: set[str]) -> str:
    normalized = {normalize_text(key).replace(" ", "_"): key for key in row}
    for alias in aliases:
        key = normalize_text(alias).replace(" ", "_")
        if key in normalized:
            return normalized[key]
    return ""


def process_row(
    row: dict[str, str],
    query_column: str,
    size: int,
    min_score: int,
) -> dict[str, Any]:
    id_column = find_column(row, HEADER_ALIASES["product_id"])
    name_column = find_column(row, HEADER_ALIASES["product_name"])

    product_id = (row.get(id_column) or "").strip() if id_column else ""
    product_name = (row.get(name_column) or "").strip() if name_column else ""
    query = (row.get(query_column) or "").strip()
    if not product_name:
        product_name = query

    base = {
        "product_id": product_id,
        "product_name": product_name,
        "search_query": query,
        "torob_title": "",
        "min_price_toman": "",
        "seller_count": "",
        "torob_url": "",
        "match_score": 0,
        "match_status": "",
        "error": "",
    }

    if not query:
        base["match_status"] = "عبارت جست‌وجو خالی است"
        return base

    try:
        items = search_torob(query, size)
        best, score, second_score = choose_best_match(query, items)

        if best is None:
            base["match_status"] = "نتیجه‌ای پیدا نشد"
            return base

        title = str(best.get("name1") or best.get("name2") or "").strip()
        prk = str(best.get("random_key") or best.get("prk") or "").strip()
        price = parse_number(best.get("price"))

        base.update({
            "torob_title": title,
            "min_price_toman": price if price is not None else "",
            "seller_count": "",
            "torob_url": torob_product_url(best),
            "match_score": score,
        })

        if score < min_score:
            base["match_status"] = "تطبیق ضعیف - بررسی دستی"
        elif second_score is not None and second_score >= score - 4:
            base["match_status"] = "چند نتیجه مشابه - بررسی دستی"
        else:
            base["match_status"] = "تطبیق مناسب"

        if price is None:
            base["match_status"] += "؛ قیمت ثبت نشده"

        try:
            sellers = count_sellers(prk, best.get("shop_text"))
            base["seller_count"] = sellers if sellers is not None else ""
        except TorobAccessBlockedError as exc:
            base["match_status"] += "؛ دریافت تعداد فروشندگان متوقف شد"
            base["error"] = str(exc)
            raise TorobAccessBlockedError(str(exc), partial_result=base) from exc

        return base

    except TorobAccessBlockedError:
        raise
    except Exception as exc:
        base["match_status"] = "خطا"
        base["error"] = str(exc)
        return base


def make_base_result(row: dict[str, str], query_column: str) -> dict[str, Any]:
    id_column = find_column(row, HEADER_ALIASES["product_id"])
    name_column = find_column(row, HEADER_ALIASES["product_name"])
    product_id = (row.get(id_column) or "").strip() if id_column else ""
    product_name = (row.get(name_column) or "").strip() if name_column else ""
    query = (row.get(query_column) or "").strip()
    if not product_name:
        product_name = query
    return {
        "product_id": product_id,
        "product_name": product_name,
        "search_query": query,
        "torob_title": "",
        "min_price_toman": "",
        "seller_count": "",
        "torob_url": "",
        "match_score": 0,
        "match_status": "",
        "error": "",
    }


def result_key(row: dict[str, Any]) -> tuple[str, str]:
    product_id = str(row.get("product_id") or "").strip()
    query = normalize_text(row.get("search_query") or row.get("product_name") or "")
    return product_id, query


def is_completed_result(row: dict[str, Any]) -> bool:
    status = str(row.get("match_status") or "").strip()
    error = str(row.get("error") or "").strip()
    return bool(status) and not error and status != "خطا"


def load_existing_output(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    last_error: Exception | None = None
    for encoding in ("utf-8-sig", "cp1256"):
        try:
            with path.open("r", newline="", encoding=encoding) as file:
                return [dict(row) for row in csv.DictReader(file)]
        except UnicodeDecodeError as exc:
            last_error = exc
    raise ValueError(f"امکان خواندن خروجی قبلی وجود ندارد: {last_error}")


def write_output(path: Path, rows: list[dict[str, Any]]) -> None:
    fields = [
        "product_id",
        "product_name",
        "search_query",
        "torob_title",
        "min_price_toman",
        "seller_count",
        "torob_url",
        "match_score",
        "match_status",
        "error",
    ]
    rows.sort(
        key=lambda item: (
            item["seller_count"] == "",
            -(int(item["seller_count"]) if item["seller_count"] != "" else -1),
        )
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    with temporary_path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    temporary_path.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="جست‌وجوی محصولات در ترب و استخراج کمترین قیمت و تعداد فروشندگان"
    )
    parser.add_argument("input", help="مسیر فایل CSV محصولات")
    parser.add_argument("-o", "--output", default="torob_results.csv", help="مسیر CSV خروجی")
    parser.add_argument("--query-column", help="نام ستون عبارت جست‌وجو")
    parser.add_argument("--size", type=int, default=24, help="تعداد نتایج بررسی‌شده برای هر عبارت (پیش‌فرض: 24)")
    parser.add_argument("--min-score", type=int, default=75, help="حداقل امتیاز تطبیق برای علامت‌گذاری نتیجه مناسب")
    parser.add_argument("--delay", type=float, default=2.0, help="فاصله درخواست‌ها بر حسب ثانیه (پیش‌فرض: 2)")
    parser.add_argument(
        "--resume",
        action="store_true",
        help="نتایج کامل فایل خروجی قبلی را نگه دار و فقط ردیف‌های خطادار/باقی‌مانده را دوباره بررسی کن",
    )
    args = parser.parse_args()

    if not 1 <= args.size <= 50:
        parser.error("--size باید بین 1 و 50 باشد.")
    if not 0 <= args.min_score <= 100:
        parser.error("--min-score باید بین 0 و 100 باشد.")
    if args.delay < 0:
        parser.error("--delay نمی‌تواند منفی باشد.")

    input_path = Path(args.input)
    output_path = Path(args.output)

    try:
        rows, query_column = read_input(input_path, args.query_column)
    except Exception as exc:
        print(f"خطا: {exc}", file=sys.stderr)
        return 1

    if not rows:
        print("فایل ورودی هیچ محصولی ندارد.")
        return 0

    print(f"{len(rows)} محصول خوانده شد. ستون جست‌وجو: {query_column}")

    previous_by_key: dict[tuple[str, str], dict[str, str]] = {}
    if args.resume:
        try:
            previous_rows = load_existing_output(output_path)
        except Exception as exc:
            print(f"خطا در خواندن خروجی قبلی: {exc}", file=sys.stderr)
            return 1
        for previous in previous_rows:
            key = result_key(previous)
            if key != ("", ""):
                previous_by_key[key] = previous
        print(f"{len(previous_rows)} ردیف از خروجی قبلی خوانده شد؛ نتایج کامل حفظ می‌شوند.")

    output_rows: list[dict[str, Any]] = []
    if args.resume:
        for input_row in rows:
            previous = previous_by_key.get(result_key(make_base_result(input_row, query_column)))
            if previous and is_completed_result(previous):
                output_rows.append(dict(previous))

    cache: dict[str, dict[str, Any]] = {}
    stopped_by_torob = False
    processed_now = 0

    for index, row in enumerate(rows, start=1):
        query = (row.get(query_column) or "").strip()
        cache_key = normalize_text(query)
        key = result_key(make_base_result(row, query_column))

        previous = previous_by_key.get(key)
        if args.resume and previous and is_completed_result(previous):
            if cache_key:
                cache[cache_key] = dict(previous)
            print(f"[{index}/{len(rows)}] {query or '(بدون عبارت)'} -> نتیجه قبلی حفظ شد")
            continue

        if cache_key and cache_key in cache:
            result = dict(cache[cache_key])
            base = make_base_result(row, query_column)
            result["product_id"] = base["product_id"]
            result["product_name"] = base["product_name"]
            result["search_query"] = query
        else:
            try:
                result = process_row(row, query_column, args.size, args.min_score)
            except TorobAccessBlockedError as exc:
                result = exc.partial_result or make_base_result(row, query_column)
                if not result.get("match_status"):
                    result["match_status"] = "توقف به‌دلیل محدودیت دسترسی ترب"
                result["error"] = str(exc)
                output_rows.append(result)
                try:
                    write_output(output_path, output_rows)
                except OSError as write_exc:
                    print(f"خطا در ذخیره خروجی موقت: {write_exc}", file=sys.stderr)
                    return 1
                print(f"[{index}/{len(rows)}] {query or '(بدون عبارت)'} -> محدودیت دسترسی ترب")
                print("پردازش متوقف شد؛ نتایج تا این لحظه ذخیره شدند.")
                stopped_by_torob = True
                break
            if cache_key:
                cache[cache_key] = dict(result)

        output_rows.append(result)
        processed_now += 1
        try:
            write_output(output_path, output_rows)
        except OSError as exc:
            print(f"خطا در ذخیره خروجی موقت: {exc}", file=sys.stderr)
            return 1

        print(
            f"[{index}/{len(rows)}] {query or '(بدون عبارت)'}"
            f" -> {result['match_status']}"
        )
        if index < len(rows) and args.delay:
            time.sleep(args.delay)

    try:
        write_output(output_path, output_rows)
    except OSError as exc:
        print(f"خطا در ذخیره خروجی: {exc}", file=sys.stderr)
        return 1

    matched = sum(1 for row in output_rows if row.get("torob_title"))
    print(f"\nنتیجه‌دار: {matched} از {len(output_rows)} ردیف خروجی.")
    print(f"در این اجرا پردازش/ثبت شد: {processed_now} ردیف.")
    print(f"فایل خروجی: {output_path.resolve()}")
    if stopped_by_torob:
        print("برای ادامه بعد از رفع محدودیت ترب، همین دستور را با --resume دوباره اجرا کن.")
    else:
        print("قیمت‌ها بر حسب تومان هستند. موارد نیازمند بررسی را قبل از تغییر قیمت کنترل کن.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
