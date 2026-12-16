import json
import logging
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

import requests
from python_picnic_api2 import (
    Picnic2FAError,
    Picnic2FARequired,
    PicnicAPI,
    PicnicAuthError,
)
from python_picnic_api2.exceptions import PicnicAPIError, PicnicParseError

MAX_SEARCH_RESULTS = 3
MAX_FILTERED_SEARCH_RESULTS = 10
SEARCH_DIAGNOSTIC_RESULT_LIMIT = 3
_SEARCH_DIAGNOSTIC_ENV = "PICNIC_LOG_SEARCH_RESULTS"
_PRODUCT_DIAGNOSTIC_ID_ENV = "PICNIC_LOG_PRODUCT_DETAILS_ID"
_LOGGER = logging.getLogger(__name__)


class PicnicOperationError(Exception):
    pass


class PicnicSessionUnavailable(PicnicOperationError):
    pass


class PicnicProductUnavailable(PicnicOperationError):
    pass


class PicnicProductChanged(PicnicOperationError):
    pass


def configure_request_timeout(session, timeout=(1, 2)):
    original_request = session.request

    def request_with_timeout(method, url, **kwargs):
        kwargs.setdefault("timeout", timeout)
        return original_request(method, url, **kwargs)

    session.request = request_with_timeout


def _log_search_diagnostic(source, result_index, data):
    _LOGGER.warning(
        "PICNIC_SEARCH_DIAGNOSTIC %s",
        json.dumps(
            {"source": source, "result_index": result_index, "data": data},
            ensure_ascii=False,
            default=str,
        ),
    )


@dataclass(frozen=True)
class ProductSnapshot:
    product_id: str
    name: str
    brand: str | None
    format: str | None
    price_cents: int | None


@dataclass(frozen=True)
class PicnicSession:
    auth_token: str
    device_id: str


class PicnicSessionFile:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()

    def load(self):
        with self._lock:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                auth_token = data["auth_token"]
                device_id = data["device_id"]
            except FileNotFoundError:
                return None
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise PicnicSessionUnavailable(
                    "The stored Picnic session could not be read"
                ) from error
            if not isinstance(auth_token, str) or not auth_token:
                raise PicnicSessionUnavailable("The stored Picnic session is invalid")
            if not isinstance(device_id, str) or not device_id:
                raise PicnicSessionUnavailable("The stored Picnic session is invalid")
            os.chmod(self.path, 0o600)
            return PicnicSession(auth_token=auth_token, device_id=device_id)

    def save(self, session: PicnicSession):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        payload = json.dumps(
            {"auth_token": session.auth_token, "device_id": session.device_id},
            separators=(",", ":"),
        )
        with self._lock:
            handle, temporary_path = tempfile.mkstemp(
                prefix=".picnic-session-", dir=self.path.parent
            )
            try:
                os.chmod(temporary_path, 0o600)
                with os.fdopen(handle, "w", encoding="utf-8") as file:
                    file.write(payload)
                    file.flush()
                    os.fsync(file.fileno())
                os.replace(temporary_path, self.path)
                os.chmod(self.path, 0o600)
            except OSError as error:
                try:
                    os.unlink(temporary_path)
                except FileNotFoundError:
                    pass
                raise PicnicSessionUnavailable(
                    "The Picnic session could not be stored securely"
                ) from error


class PicnicGateway:
    def __init__(
        self, session_file: PicnicSessionFile, country_code="FR", client_factory=None
    ):
        self.session_file = session_file
        self.country_code = country_code
        self.client_factory = client_factory or PicnicAPI
        self._lock = threading.RLock()

    def search(self, search_term: str, max_results=MAX_SEARCH_RESULTS):
        if (
            isinstance(max_results, bool)
            or not isinstance(max_results, int)
            or not 1 <= max_results <= MAX_FILTERED_SEARCH_RESULTS
        ):
            raise ValueError("Invalid Picnic search result limit")

        def operation(client):
            results = client.search(search_term).items
            if not results:
                return []
            diagnostics_enabled = os.environ.get(_SEARCH_DIAGNOSTIC_ENV) == "1"
            products = []
            seen_ids = set()
            for result_index, result in enumerate(results, start=1):
                diagnostic_index = (
                    result_index
                    if diagnostics_enabled
                    and result_index <= SEARCH_DIAGNOSTIC_RESULT_LIMIT
                    else None
                )
                if diagnostic_index is not None:
                    _log_search_diagnostic(
                        "search",
                        diagnostic_index,
                        {
                            "id": getattr(result, "id", None),
                            "name": getattr(result, "name", None),
                            "display_price": getattr(
                                result, "display_price", None
                            ),
                            "unit_quantity": getattr(
                                result, "unit_quantity", None
                            ),
                            "unit_quantity_sub": getattr(
                                result, "unit_quantity_sub", None
                            ),
                            "sole_article_id": getattr(
                                result, "sole_article_id", None
                            ),
                            "decorators": getattr(result, "decorators", None),
                            "raw": getattr(result, "raw", None),
                        },
                    )
                if len(products) >= max_results:
                    break
                product_id = getattr(result, "id", None)
                if (
                    not isinstance(product_id, str)
                    or not product_id
                    or product_id != product_id.strip()
                ):
                    _LOGGER.warning("Picnic search result has no valid identifier")
                    continue
                if product_id in seen_ids:
                    continue
                seen_ids.add(product_id)
                name = getattr(result, "name", None)
                format_value = getattr(result, "unit_quantity", None)
                price = getattr(result, "display_price", None)
                price_ranges = getattr(result, "price_ranges", None)
                if (
                    isinstance(name, str)
                    and name.strip()
                    and isinstance(format_value, str)
                    and format_value.strip()
                    and isinstance(price, int)
                    and not isinstance(price, bool)
                    and price >= 0
                    and not price_ranges
                ):
                    product = ProductSnapshot(
                        product_id=product_id,
                        name=name.strip(),
                        brand=None,
                        format=format_value.strip(),
                        price_cents=price,
                    )
                else:
                    try:
                        product = self._read_article(
                            client, product_id, diagnostic_index
                        )
                    except PicnicProductUnavailable:
                        _LOGGER.warning("Picnic search result could not be verified")
                        continue
                    if (
                        price_ranges
                        or product.price_cents is None
                        or product.format is None
                    ):
                        _LOGGER.warning(
                            "Picnic search result has an ambiguous price or format"
                        )
                        continue
                if product_id == os.environ.get(_PRODUCT_DIAGNOSTIC_ID_ENV):
                    self._log_product_details(client, product_id)
                products.append(product)
            return products

        return self._run(operation)

    @staticmethod
    def _log_product_details(client, product_id):
        try:
            article = client.get_article(product_id)
        except (
            Picnic2FAError,
            Picnic2FARequired,
            PicnicAPIError,
            PicnicAuthError,
            PicnicParseError,
            requests.RequestException,
            OSError,
        ):
            _LOGGER.warning("Picnic product details diagnostic failed")
            return
        if article is None or getattr(article, "id", None) != product_id:
            _LOGGER.warning("Picnic product details diagnostic returned another article")
            return
        _LOGGER.warning(
            "PICNIC_PRODUCT_DETAILS_DIAGNOSTIC %s",
            json.dumps(
                {
                    "id": product_id,
                    "name": getattr(article, "name", None),
                    "product_name": getattr(article, "product_name", None),
                    "producer": getattr(article, "producer", None),
                    "description": getattr(article, "description", None),
                    "highlights": getattr(article, "highlights", None),
                },
                ensure_ascii=False,
            ),
        )

    def lookup(self, search_term: str):
        products = self.search(search_term)
        return products[0] if products else None

    def get_article(self, product_id: str):
        return self._run(lambda client: self._read_article(client, product_id))

    def verify_current(self, expected: ProductSnapshot):
        def operation(client):
            current = self._read_article(client, expected.product_id)
            if (
                expected.price_cents is None
                or expected.format is None
                or current.price_cents != expected.price_cents
                or current.format != expected.format
            ):
                raise PicnicProductChanged()
            return current

        return self._run(operation)

    def _run(self, operation):
        with self._lock:
            session = self.session_file.load()
            if session is None:
                raise PicnicSessionUnavailable("Picnic is not authenticated")
            client = self.client_factory(
                country_code=self.country_code,
                auth_token=session.auth_token,
                device_id=session.device_id,
            )
            configure_request_timeout(client.session)
            try:
                return operation(client)
            except (
                Picnic2FAError,
                Picnic2FARequired,
                PicnicAPIError,
                PicnicAuthError,
                PicnicParseError,
                requests.RequestException,
                OSError,
            ) as error:
                raise PicnicOperationError("Picnic request failed") from error
            finally:
                self.session_file.save(
                    PicnicSession(
                        auth_token=client.session.auth_token or session.auth_token,
                        device_id=client.device_id,
                    )
                )

    @staticmethod
    def _read_article(client, product_id, diagnostic_index=None):
        article = client.get_article(product_id)
        if diagnostic_index is not None:
            _log_search_diagnostic(
                "article",
                diagnostic_index,
                {
                    "id": getattr(article, "id", None),
                    "name": getattr(article, "name", None),
                    "product_name": getattr(article, "product_name", None),
                    "producer": getattr(article, "producer", None),
                    "unit_quantity": getattr(article, "unit_quantity", None),
                    "price": getattr(article, "price", None),
                    "original_price": getattr(article, "original_price", None),
                    "bundle_variant_ids": getattr(
                        article, "bundle_variant_ids", None
                    ),
                },
            )
        if article is None or getattr(article, "id", None) != product_id:
            raise PicnicProductUnavailable()
        if getattr(article, "bundle_variant_ids", None):
            raise PicnicProductUnavailable()
        name = getattr(article, "name", None)
        if not isinstance(name, str) or not name.strip():
            raise PicnicProductUnavailable()
        price = getattr(article, "price", None)
        if isinstance(price, bool) or not isinstance(price, int) or price < 0:
            price = None
        brand = getattr(article, "producer", None)
        format_value = getattr(article, "unit_quantity", None)
        return ProductSnapshot(
            product_id=product_id,
            name=name.strip(),
            brand=brand.strip() if isinstance(brand, str) and brand.strip() else None,
            format=(
                format_value.strip()
                if isinstance(format_value, str) and format_value.strip()
                else None
            ),
            price_cents=price,
        )
