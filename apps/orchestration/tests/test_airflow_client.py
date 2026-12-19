"""Airflow REST client: JWT from /auth/token, deterministic run IDs, 409 = already started, retries on 5xx only."""

import pytest
import requests

from apps.orchestration.airflow import AirflowClient, AirflowError

CFG = {"base_url": "http://airflow:8080/", "username": "be", "password": "pw", "ingest_dag_id": "cct_ingest",
       "connect_timeout": 3, "read_timeout": 7, "retries": 2, "backoff_seconds": 1, "max_backoff_seconds": 5}


class Resp:
    def __init__(self, status, body=None):
        self.status_code, self._body, self.text = status, body or {}, str(body)

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def request(self, method, url, headers=None, timeout=None, **kw):
        self.calls.append({"method": method, "url": url, "headers": headers, "timeout": timeout, **kw})
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def make(answers):
    sleeps = []
    s = FakeSession(answers)
    return AirflowClient(CFG, session=s, sleep=sleeps.append), s, sleeps


def test_trigger_logs_in_then_posts_run_with_conf_and_timeouts():
    c, s, _ = make([Resp(201, {"access_token": "jwt"}), Resp(200, {"state": "queued"})])
    r = c.trigger("cct_ingest", "cct_ingest__b1", {"batch_id": "b1"})
    assert r.created and r.state == "queued"
    login, run = s.calls
    assert login["url"] == "http://airflow:8080/auth/token" and login["json"] == {"username": "be", "password": "pw"}
    assert run["url"] == "http://airflow:8080/api/v2/dags/cct_ingest/dagRuns"
    assert run["json"] == {"dag_run_id": "cct_ingest__b1", "logical_date": None, "conf": {"batch_id": "b1"}}
    assert run["headers"]["Authorization"] == "Bearer jwt" and run["timeout"] == (3, 7)


def test_existing_run_is_not_an_error():
    c, _, _ = make([Resp(201, {"access_token": "jwt"}), Resp(409, {"detail": "exists"})])
    assert c.trigger("cct_ingest", "r", {}).created is False


def test_expired_token_is_fetched_again_once():
    c, s, _ = make([Resp(201, {"access_token": "old"}), Resp(401), Resp(201, {"access_token": "new"}), Resp(200, {})])
    assert c.trigger("cct_ingest", "r", {}).created
    assert s.calls[-1]["headers"]["Authorization"] == "Bearer new"


def test_retries_5xx_and_connection_errors_with_backoff_then_gives_up():
    c, s, sleeps = make([Resp(201, {"access_token": "jwt"}), Resp(503), requests.ConnectionError("down"), Resp(502)])
    with pytest.raises(AirflowError):
        c.trigger("cct_ingest", "r", {})
    assert len(s.calls) == 4 and sleeps == [1, 2]


def test_4xx_is_not_retried():
    c, s, _ = make([Resp(201, {"access_token": "jwt"}), Resp(404, {"detail": "no dag"})])
    with pytest.raises(AirflowError):
        c.trigger("cct_ingest", "r", {})
    assert len(s.calls) == 2


def test_login_refused():
    c, _, _ = make([Resp(403, {})])
    with pytest.raises(AirflowError, match="refused the login"):
        c.trigger("cct_ingest", "r", {})
