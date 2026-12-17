import json
import os
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

from picnic_skill.picnic import PicnicGateway, PicnicOperationError, PicnicSessionFile


DETAIL_LIMIT = 3
_STATUS = re.compile(r"[A-Z_]{1,32}\Z")


def _date(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _valid_text(value):
    return isinstance(value, str) and bool(value.strip())


def _valid_price(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def collect_history(client):
    summaries = client.get_deliveries()
    statuses = Counter()
    dated = []
    for delivery in summaries:
        status = getattr(delivery, "status", None)
        if not isinstance(status, str) or not _STATUS.fullmatch(status):
            status = "AUTRE_OU_ABSENT"
        statuses[status] += 1
        timestamp = _date(getattr(delivery, "creation_time", None))
        if timestamp is not None:
            dated.append((timestamp, delivery))

    dated.sort(key=lambda item: item[0], reverse=True)
    counts = Counter()
    examined = 0
    for _, summary in dated:
        delivery_id = getattr(summary, "delivery_id", None)
        if not _valid_text(delivery_id):
            continue
        delivery = client.get_delivery(delivery_id)
        examined += 1
        for order in getattr(delivery, "orders", None) or []:
            counts["orders"] += 1
            counts["orders_with_date"] += _date(
                getattr(order, "creation_time", None)
            ) is not None
            for line in getattr(order, "items", None) or []:
                counts["lines"] += 1
                counts["lines_with_id"] += _valid_text(getattr(line, "id", None))
                counts["lines_with_price"] += _valid_price(getattr(line, "price", None))
                counts["lines_with_display_price"] += _valid_price(
                    getattr(line, "display_price", None)
                )
                for article in getattr(line, "items", None) or []:
                    counts["articles"] += 1
                    for field in ("id", "name", "unit_quantity"):
                        counts[f"articles_with_{field}"] += _valid_text(
                            getattr(article, field, None)
                        )
                    counts["articles_with_price"] += _valid_price(
                        getattr(article, "price", None)
                    )
        if examined >= DETAIL_LIMIT:
            break

    return {
        "delivery_count": len(summaries),
        "statuses": dict(statuses),
        "deliveries_with_dated_creation": len(dated),
        "oldest_creation_month_utc": dated[-1][0].strftime("%Y-%m") if dated else None,
        "newest_creation_month_utc": dated[0][0].strftime("%Y-%m") if dated else None,
        "details_examined": examined,
        "details_limit": DETAIL_LIMIT,
        "fields": {
            key: counts[key]
            for key in (
                "orders",
                "orders_with_date",
                "lines",
                "lines_with_id",
                "lines_with_price",
                "lines_with_display_price",
                "articles",
                "articles_with_id",
                "articles_with_name",
                "articles_with_unit_quantity",
                "articles_with_price",
            )
        },
    }


def main():
    path = Path(os.environ.get("PICNIC_SESSION_FILE", "/data/picnic-session.json"))
    gateway = PicnicGateway(PicnicSessionFile(path), country_code="FR")
    try:
        result = gateway._run(collect_history)
    except (PicnicOperationError, ValidationError):
        print(
            "Diagnostic impossible : vérifiez la session Picnic et la connexion, "
            "puis réessayez sans partager les données de session.",
            file=sys.stderr,
        )
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
