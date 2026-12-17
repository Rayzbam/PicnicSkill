import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

from pydantic import ValidationError

from picnic_skill.diagnose_order_history import _date, _valid_price, _valid_text
from picnic_skill.picnic import PicnicGateway, PicnicOperationError, PicnicSessionFile


DELIVERY_LIMIT = 10
SEARCH_LIMIT = 5


def _quantity(article):
    quantities = [
        getattr(decorator, "quantity", None)
        for decorator in (getattr(article, "decorators", None) or [])
        if getattr(decorator, "type", None) == "QUANTITY"
    ]
    if len(quantities) != 1:
        return None
    quantity = quantities[0]
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
        return None
    return quantity


def collect_products(client, include_examples=False):
    summaries = client.get_deliveries()
    completed = []
    seen_deliveries = set()
    for delivery in summaries:
        date = _date(getattr(delivery, "creation_time", None))
        delivery_id = getattr(delivery, "delivery_id", None)
        if (
            getattr(delivery, "status", None) == "COMPLETED"
            and date is not None
            and _valid_text(delivery_id)
        ):
            completed.append((date, delivery_id))
    completed.sort(key=lambda entry: entry[0], reverse=True)

    counts = Counter()
    candidates = []
    seen_names = set()
    for _, delivery_id in completed:
        if delivery_id in seen_deliveries:
            continue
        seen_deliveries.add(delivery_id)
        delivery = client.get_delivery(delivery_id)
        counts["deliveries_examined"] += 1
        for order in getattr(delivery, "orders", None) or []:
            if getattr(order, "status", None) in ("CANCELLED", "CANCELED"):
                counts["cancelled_orders_skipped"] += 1
                continue
            order_date = _date(getattr(order, "creation_time", None))
            for line in getattr(order, "items", None) or []:
                articles = getattr(line, "items", None) or []
                for article in articles:
                    name = getattr(article, "name", None)
                    if not _valid_text(name) or name.strip().casefold() in seen_names:
                        continue
                    seen_names.add(name.strip().casefold())
                    candidates.append(
                        (name.strip(), line, article, order_date, len(articles))
                    )
        if counts["deliveries_examined"] >= DELIVERY_LIMIT:
            break

    examples = []
    multiple_quantity = [
        candidate
        for candidate in candidates
        if (_quantity(candidate[2]) or 0) > 1 and candidate[4] == 1
    ][:2]
    prioritized = {id(candidate[2]) for candidate in multiple_quantity}
    selection = multiple_quantity + [
        candidate for candidate in candidates if id(candidate[2]) not in prioritized
    ]
    for name, line, article, order_date, line_article_count in selection[:SEARCH_LIMIT]:
        results = client.search(name).items
        counts["products_searched"] += 1
        article_id = getattr(article, "id", None)
        line_id = getattr(line, "id", None)
        article_match = False
        line_match = False
        for result in results:
            result_id = getattr(result, "id", None)
            if not _valid_text(result_id):
                continue
            article_match |= _valid_text(article_id) and article_id == result_id
            line_match |= _valid_text(line_id) and line_id == result_id
        counts["article_id_found_in_search"] += article_match
        counts["line_id_found_in_search"] += line_match

        quantity = _quantity(article)
        article_price = getattr(article, "price", None)
        line_price = getattr(line, "price", None)
        display_price = getattr(line, "display_price", None)
        if quantity is not None:
            counts["products_with_explicit_quantity"] += 1
        if (
            line_article_count == 1
            and quantity is not None
            and _valid_price(article_price)
            and _valid_price(line_price)
        ):
            counts["comparable_single_article_lines"] += 1
            counts["line_price_equals_article_price"] += line_price == article_price
            counts["line_price_equals_quantity_times_article_price"] += (
                line_price == quantity * article_price
            )
            if quantity > 1:
                counts["comparable_multi_quantity_lines"] += 1
                counts["multi_quantity_line_equals_unit_times_quantity"] += (
                    line_price == quantity * article_price
                )
        if include_examples:
            examples.append(
                {
                    "name": name,
                    "order_date_utc": (
                        order_date.date().isoformat() if order_date else None
                    ),
                    "format": getattr(article, "unit_quantity", None),
                    "quantity": quantity,
                    "articles_in_line": line_article_count,
                    "article_price_cents": (
                        article_price if _valid_price(article_price) else None
                    ),
                    "line_price_cents": line_price if _valid_price(line_price) else None,
                    "line_display_price_cents": (
                        display_price if _valid_price(display_price) else None
                    ),
                    "article_id_found_in_search": bool(article_match),
                    "line_id_found_in_search": bool(line_match),
                }
            )

    report = {
        "delivery_limit": DELIVERY_LIMIT,
        "deliveries_examined": counts["deliveries_examined"],
        "cancelled_orders_skipped": counts["cancelled_orders_skipped"],
        "search_limit": SEARCH_LIMIT,
        "products_searched": counts["products_searched"],
        "article_id_found_in_search": counts["article_id_found_in_search"],
        "line_id_found_in_search": counts["line_id_found_in_search"],
        "products_with_explicit_quantity": counts["products_with_explicit_quantity"],
        "comparable_single_article_lines": counts["comparable_single_article_lines"],
        "line_price_equals_article_price": counts["line_price_equals_article_price"],
        "line_price_equals_quantity_times_article_price": counts[
            "line_price_equals_quantity_times_article_price"
        ],
        "comparable_multi_quantity_lines": counts["comparable_multi_quantity_lines"],
        "multi_quantity_line_equals_unit_times_quantity": counts[
            "multi_quantity_line_equals_unit_times_quantity"
        ],
    }
    if include_examples:
        report["private_examples"] = examples
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Comparer des articles commandés aux résultats de recherche Picnic."
    )
    parser.add_argument(
        "--examples",
        action="store_true",
        help="Afficher localement des exemples d'achats privés ; ne pas partager sans vérification.",
    )
    args = parser.parse_args(argv)
    if args.examples:
        print("Attention : les exemples contiennent des achats personnels.", file=sys.stderr)
    path = Path(os.environ.get("PICNIC_SESSION_FILE", "/data/picnic-session.json"))
    gateway = PicnicGateway(PicnicSessionFile(path), country_code="FR")
    try:
        report = gateway._run(
            lambda client: collect_products(client, include_examples=args.examples)
        )
    except (PicnicOperationError, ValidationError):
        print(
            "Diagnostic impossible : vérifiez la session Picnic et la connexion, "
            "sans partager les données de session.",
            file=sys.stderr,
        )
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
