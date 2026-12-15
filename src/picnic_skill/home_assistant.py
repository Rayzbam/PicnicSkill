import threading
from urllib.parse import urlsplit

import requests


class HomeAssistantServiceError(Exception):
    pass


class HomeAssistantPicnicAdder:
    def __init__(self, base_url, token, config_entry_id, http=None):
        parsed_url = urlsplit(base_url)
        if (
            parsed_url.scheme != "https"
            or not parsed_url.hostname
            or parsed_url.username
            or parsed_url.password
            or parsed_url.path not in ("", "/")
            or parsed_url.query
            or parsed_url.fragment
        ):
            raise ValueError("HOME_ASSISTANT_URL must be a clean HTTPS URL")
        if not token or not config_entry_id:
            raise ValueError(
                "Home Assistant token and Picnic config entry ID are required"
            )
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.config_entry_id = config_entry_id
        self.http = http or requests.Session()
        self._lock = threading.Lock()

    def add_product(self, product_id, quantity):
        with self._lock:
            try:
                response = self.http.post(
                    f"{self.base_url}/api/services/picnic/add_product",
                    headers={"Authorization": f"Bearer {self.token}"},
                    json={
                        "config_entry_id": self.config_entry_id,
                        "product_id": product_id,
                        "amount": quantity,
                    },
                    timeout=(1, 2),
                    allow_redirects=False,
                )
            except requests.RequestException as error:
                raise HomeAssistantServiceError(
                    "Home Assistant service request failed"
                ) from error
        if not 200 <= response.status_code < 300:
            raise HomeAssistantServiceError(
                f"Home Assistant returned HTTP {response.status_code}"
            )
