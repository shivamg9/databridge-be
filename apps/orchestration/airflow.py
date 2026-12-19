"""Airflow 3 REST client: starts a DAG run with a deterministic run ID, so a repeated call never starts a second run.

Auth (Airflow 3 public API): POST {base}/auth/token with username and password returns a JWT access token, sent as
`Authorization: Bearer`. The token is cached and fetched again once on a 401. Timeouts and retries come from settings
(AIRFLOW_*). Retries cover connection errors and 5xx only; a 409 means the run already exists, which is success.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

import requests
from django.conf import settings

log = logging.getLogger(__name__)


class AirflowError(Exception):
    pass


@dataclass
class TriggerResult:
    run_id: str
    created: bool  # False: the run already existed (repeat trigger refused by Airflow)
    state: str | None = None


class AirflowClient:
    def __init__(self, cfg: dict | None = None, session: requests.Session | None = None, sleep=time.sleep):
        self.cfg = cfg or settings.AIRFLOW
        self.session = session or requests.Session()
        self.sleep = sleep
        self._token: str | None = None
        self._lock = threading.Lock()

    @property
    def _timeout(self) -> tuple[int, int]:
        return (self.cfg["connect_timeout"], self.cfg["read_timeout"])

    def _url(self, path: str) -> str:
        return self.cfg["base_url"].rstrip("/") + path

    def _fetch_token(self) -> str:
        r = self._send("POST", "/auth/token", json={"username": self.cfg["username"], "password": self.cfg["password"]}, auth=False)
        if r.status_code not in (200, 201):
            raise AirflowError(f"Airflow refused the login ({r.status_code}).")
        token = r.json().get("access_token")
        if not token:
            raise AirflowError("Airflow returned no access token.")
        return token

    def _token_value(self, refresh: bool = False) -> str:
        with self._lock:
            if refresh or not self._token:
                self._token = self._fetch_token()
            return self._token

    def _send(self, method: str, path: str, *, auth: bool = True, **kwargs) -> requests.Response:
        attempts = max(1, self.cfg["retries"] + 1)
        delay = self.cfg["backoff_seconds"]
        last: Exception | None = None
        for attempt in range(1, attempts + 1):
            headers = {"Accept": "application/json"}
            if auth:
                headers["Authorization"] = f"Bearer {self._token_value()}"
            try:
                r = self.session.request(method, self._url(path), headers=headers, timeout=self._timeout, **kwargs)
            except requests.RequestException as e:
                last = e
                log.warning("Airflow %s %s failed (attempt %s/%s): %s", method, path, attempt, attempts, type(e).__name__)
            else:
                if auth and r.status_code == 401:
                    self._token_value(refresh=True)  # expired token: fetch once more, then retry
                    headers["Authorization"] = f"Bearer {self._token_value()}"
                    r = self.session.request(method, self._url(path), headers=headers, timeout=self._timeout, **kwargs)
                if r.status_code < 500:
                    return r
                last = AirflowError(f"Airflow answered {r.status_code}.")
                log.warning("Airflow %s %s answered %s (attempt %s/%s)", method, path, r.status_code, attempt, attempts)
            if attempt < attempts:
                self.sleep(min(delay, self.cfg["max_backoff_seconds"]))
                delay *= 2
        raise AirflowError(f"Airflow could not be reached: {last}")

    def trigger(self, dag_id: str, run_id: str, conf: dict) -> TriggerResult:
        r = self._send("POST", f"/api/v2/dags/{dag_id}/dagRuns", json={"dag_run_id": run_id, "logical_date": None, "conf": conf})
        if r.status_code in (200, 201):
            return TriggerResult(run_id=run_id, created=True, state=r.json().get("state"))
        if r.status_code == 409:
            return TriggerResult(run_id=run_id, created=False)
        raise AirflowError(f"Airflow refused to start {dag_id} ({r.status_code}): {r.text[:300]}")


def ingest_run_id(batch_id) -> str:
    return f"{settings.AIRFLOW['ingest_dag_id']}__{batch_id}"


_client: AirflowClient | None = None


def client() -> AirflowClient:
    global _client
    if _client is None:
        _client = AirflowClient()
    return _client
