# *****************************************************************************
# Copyright (c) 2024-2025 by the authors, see LICENSE
#
# This program is free software; you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free Software
# Foundation; either version 2 of the License, or (at your option) any later
# version.
#
# This program is distributed in the hope that it will be useful, but WITHOUT
# ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
# FOR A PARTICULAR PURPOSE.  See the GNU General Public License for more
# details.
#
# You should have received a copy of the GNU General Public License along with
# this program; if not, write to the Free Software Foundation, Inc.,
# 59 Temple Place, Suite 330, Boston, MA  02111-1307  USA
#
# Module authors:
#   Alexander Zaft <a.zaft@fz-juelich.de>
#   Georg Brandl <g.brandl@fz-juelich.de>
#
# *****************************************************************************


# ruff: noqa: ANN201  -- pytest test functions don't need -> None

"""Tests for caching of remote schema files."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import requests

from secop_check import Catastrophe, Diagnostic, schema

if TYPE_CHECKING:
    from collections.abc import Iterator

URI = 'https://example.invalid/schema/repo.yaml'


class FakeSession:
    """Stands in for requests.Session; records every requested URI."""

    def __init__(self) -> None:
        self.requested: list[str] = []
        self.timeouts: list[object] = []
        self.text = 'v1'
        self.status = 200
        self.fail: requests.RequestException | None = None
        self.delay = 0.0
        self.now = 1000.0

    def get(self, uri: str, timeout: object) -> requests.Response:
        self.requested.append(uri)
        self.timeouts.append(timeout)
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            raise self.fail
        resp = requests.Response()
        resp.status_code = self.status
        resp.url = uri
        resp._content = self.text.encode()  # noqa: SLF001
        resp.encoding = 'utf-8'
        return resp


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeSession]:
    sess = FakeSession()
    monkeypatch.setattr(schema, '_session', sess)
    monkeypatch.setattr(schema, '_clock', lambda: sess.now)
    schema.clear_remote_cache()
    yield sess
    schema.clear_remote_cache()


def read() -> str:
    with schema.requests_open(URI) as f:
        return f.read()


def test_uses_configured_timeout(session: FakeSession):
    read()
    assert session.timeouts == [schema.REMOTE_TIMEOUT]


def test_reuses_fresh_copy(session: FakeSession):
    assert read() == 'v1'
    session.text = 'v2'
    session.now += schema.REMOTE_CACHE_TTL - 1
    assert read() == 'v1'
    assert session.requested == [URI]


def test_refetches_after_ttl(session: FakeSession):
    read()
    session.text = 'v2'
    session.now += schema.REMOTE_CACHE_TTL
    assert read() == 'v2'
    assert session.requested == [URI, URI]


def test_stale_copy_used_when_fetch_fails(session: FakeSession):
    read()
    session.now += schema.REMOTE_CACHE_TTL
    session.fail = requests.ConnectTimeout('timed out')
    assert read() == 'v1'
    assert session.requested == [URI, URI]


def test_stale_copy_used_when_rate_limited(session: FakeSession):
    read()
    session.now += schema.REMOTE_CACHE_TTL
    session.status = 429
    assert read() == 'v1'


def test_failure_without_copy_raises(session: FakeSession):
    session.fail = requests.ConnectTimeout('timed out')
    with pytest.raises(requests.ConnectTimeout):
        read()


def test_http_error_not_cached(session: FakeSession):
    session.status = 429
    for _ in range(2):
        with pytest.raises(requests.HTTPError):
            read()
    assert session.requested == [URI, URI]


def test_clear_forces_refetch(session: FakeSession):
    read()
    session.text = 'v2'
    schema.clear_remote_cache()
    assert read() == 'v2'


def test_concurrent_loads_share_one_fetch(session: FakeSession):
    session.delay = 0.1
    results: list[str] = []
    threads = [threading.Thread(target=lambda: results.append(read()))
               for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == ['v1'] * 5
    assert session.requested == [URI]


def _load_failure() -> Diagnostic:
    """Load the repository at URI, which fails; return its diagnostic."""
    loader = schema.Loader(Path(), output='none')
    with pytest.raises(Catastrophe):
        loader.load_repo(URI)
    return loader.get_diags()[-1]


@pytest.mark.parametrize('fail', [
    requests.ReadTimeout('read timed out'),
    requests.ConnectTimeout('connect timed out'),
    requests.ConnectionError('connection refused'),
])
def test_network_errors_are_retryable(
        session: FakeSession, fail: requests.RequestException):
    session.fail = fail
    assert _load_failure().retryable


@pytest.mark.parametrize(('status', 'retryable'), [
    (408, True), (429, True), (500, True), (503, True),
    (401, False), (403, False), (404, False),
])
def test_http_errors_are_retryable_only_when_temporary(
        session: FakeSession, status: int, retryable: bool):  # noqa: FBT001
    session.status = status
    diag = _load_failure()
    assert str(status) in diag.msg
    assert diag.retryable is retryable


def test_invalid_yaml_is_not_retryable(session: FakeSession):
    session.text = '[unclosed'
    assert not _load_failure().retryable
