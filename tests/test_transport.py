import asyncio
import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from unittest.mock import AsyncMock, MagicMock, Mock, call, patch

import httpx
import pytest
from httpx import Request, Response

from httpx_retries import Retry, RetryTransport
from httpx_retries.transport import _retry_operation, _retry_operation_async


def status_codes(
    codes: list[tuple[int, str | None]],
) -> Generator[tuple[int, str | None], None, None]:
    """Yields the given status codes, and then the last status code indefinitely."""
    yield from codes
    while True:
        yield codes[-1]


async def astatus_codes(
    codes: list[tuple[int, str | None]],
) -> AsyncGenerator[tuple[int, str | None], None]:
    """Yields the given status codes, and then the last status code indefinitely."""
    for code in codes:
        yield code

    while True:
        yield codes[-1]


def create_response(request: Request, status_code: int, retry_after: str | None = None) -> Response:
    """Helper to create a response with the given status code and retry-after header"""
    headers = {"Retry-After": retry_after} if retry_after else {}
    return Response(status_code=status_code, request=request, headers=headers)


StatusCodeTuple = tuple[int, str | None]
StatusCodeSequence = Generator[StatusCodeTuple, None, None]
AsyncStatusCodeSequence = AsyncGenerator[StatusCodeTuple, None]
MockResponse = tuple[MagicMock, dict[str, StatusCodeSequence | None]]
AsyncMockResponse = tuple[AsyncMock, dict[str, AsyncStatusCodeSequence | None]]


@pytest.fixture
def mock_responses(mock_sleep: MagicMock) -> Generator[MockResponse, None, None]:
    """Returns a mock for sleep and response sequences for sync requests"""
    status_code_sequences: dict[str, StatusCodeSequence | None] = {}

    def handle_request(request: Request) -> Response:
        if request.url in status_code_sequences:
            status_code_gen = status_code_sequences[str(request.url)]
            if status_code_gen is not None:
                status_code, retry_after = next(status_code_gen)
                return create_response(request, status_code, retry_after)
        return create_response(request, 200)

    with patch("httpx.HTTPTransport.handle_request") as mock_handle:
        mock_handle.side_effect = handle_request
        yield mock_sleep, status_code_sequences


@pytest.fixture
def mock_async_responses(
    mock_asleep: AsyncMock,
) -> Generator[AsyncMockResponse, None, None]:
    """Returns a mock for sleep and response sequences for async requests"""
    status_code_sequences: dict[str, AsyncStatusCodeSequence | None] = {}

    async def handle_async_request(request: Request) -> Response:
        if request.url in status_code_sequences:
            status_code_gen = status_code_sequences[str(request.url)]
            if status_code_gen is not None:
                status_code, retry_after = await status_code_gen.__anext__()
                return create_response(request, status_code, retry_after)
        return create_response(request, 200)

    with patch("httpx.AsyncHTTPTransport.handle_async_request") as mock_handle:
        mock_handle.side_effect = handle_async_request
        yield mock_asleep, status_code_sequences


class MockHTTPTransport(httpx.HTTPTransport):
    def handle_request(self, request: Request) -> Response:
        return create_response(request, 200)


class MockAsyncHTTPTransport(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request: Request) -> Response:
        return create_response(request, 200)


class MockTransport(httpx.BaseTransport):
    def handle_request(self, request: Request) -> Response:
        return create_response(request, 200)


class MockAsyncTransport(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request: Request) -> Response:
        return create_response(request, 200)


class TrackingByteStream(httpx.SyncByteStream):
    def __init__(self) -> None:
        self.close_count = 0

    def __iter__(self) -> Generator[bytes, None, None]:
        yield b"response body"

    def close(self) -> None:
        self.close_count += 1


class TrackingAsyncByteStream(httpx.AsyncByteStream):
    def __init__(self) -> None:
        self.close_count = 0

    async def __aiter__(self) -> AsyncGenerator[bytes, None]:
        yield b"response body"

    async def aclose(self) -> None:
        await asyncio.sleep(0)
        self.close_count += 1


def test_successful_request(mock_responses: MockResponse) -> None:
    mock_sleep, _ = mock_responses
    transport = RetryTransport()

    with httpx.Client(transport=transport) as client:
        response = client.get("https://example.com")

    assert response.status_code == 200
    assert mock_sleep.call_count == 0


def test_successful_request_logs(mock_responses: MockResponse, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    mock_sleep, _ = mock_responses
    transport = RetryTransport()

    with httpx.Client(transport=transport) as client:
        response = client.get("https://example.com")

    assert response.status_code == 200
    assert mock_sleep.call_count == 0
    assert "handle_request started request=<Request('GET', 'https://example.com')>" in caplog.text
    assert (
        "handle_request finished request=<Request('GET', 'https://example.com')> response=<Response [200 OK]>"
        in caplog.text
    )


def test_failed_request(mock_responses: MockResponse) -> None:
    mock_sleep, status_code_sequences = mock_responses
    status_code_sequences["https://example.com/fail"] = status_codes([(429, None)])
    transport = RetryTransport()

    with httpx.Client(transport=transport) as client:
        response = client.get("https://example.com/fail")

    assert response.status_code == 429
    assert mock_sleep.call_count == 10


def test_unretryable_status_code(mock_responses: MockResponse) -> None:
    mock_sleep, status_code_sequences = mock_responses
    status_code_sequences["https://example.com/fail"] = status_codes([(403, None), (200, None)])
    transport = RetryTransport()

    with httpx.Client(transport=transport) as client:
        response = client.get("https://example.com/fail")
        assert response.status_code == 403

    assert mock_sleep.call_count == 0


@pytest.mark.parametrize("retry", [Retry(allowed_methods=[]), Retry(status_forcelist=[])])
def test_empty_retry_filters(mock_responses: MockResponse, retry: Retry) -> None:
    mock_sleep, status_code_sequences = mock_responses
    url = "https://example.com/busy"
    status_code_sequences[url] = status_codes([(503, None), (200, None)])

    with httpx.Client(transport=RetryTransport(retry=retry)) as client:
        assert client.get(url).status_code == 503

    mock_sleep.assert_not_called()


def test_unretryable_method(mock_responses: MockResponse) -> None:
    mock_sleep, status_code_sequences = mock_responses
    status_code_sequences["https://example.com/fail"] = status_codes([(429, None), (200, None)])
    transport = RetryTransport()

    with httpx.Client(transport=transport) as client:
        response = client.post("https://example.com/fail")
        assert response.status_code == 429

    assert mock_sleep.call_count == 0


def test_non_standard_method_passes_through(mock_responses: MockResponse) -> None:
    mock_sleep, status_code_sequences = mock_responses
    status_code_sequences["https://example.com/dav"] = status_codes([(207, None)])
    transport = RetryTransport()

    with httpx.Client(transport=transport) as client:
        response = client.request("PROPFIND", "https://example.com/dav")
        assert response.status_code == 207

    assert mock_sleep.call_count == 0


@pytest.mark.asyncio
async def test_async_non_standard_method_passes_through(
    mock_async_responses: AsyncMockResponse,
) -> None:
    mock_asleep, status_code_sequences = mock_async_responses
    status_code_sequences["https://example.com/dav"] = astatus_codes([(207, None)])
    transport = RetryTransport()

    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.request("PROPFIND", "https://example.com/dav")
        assert response.status_code == 207

    assert mock_asleep.call_count == 0


def test_unretryable_exception(mock_responses: MockResponse) -> None:
    mock_sleep, _ = mock_responses
    transport = RetryTransport()

    with patch(
        "httpx.HTTPTransport.handle_request",
        side_effect=httpx.ProxyError("Proxy error"),
    ):
        with httpx.Client(transport=transport) as client:
            with pytest.raises(httpx.ProxyError, match="Proxy error"):
                client.get("https://example.com")

    assert mock_sleep.call_count == 0


@pytest.mark.asyncio
async def test_async_unretryable_exception(
    mock_async_responses: AsyncMockResponse,
) -> None:
    mock_asleep, _ = mock_async_responses
    transport = RetryTransport()

    with patch(
        "httpx.AsyncHTTPTransport.handle_async_request",
        side_effect=httpx.ProxyError("Proxy error"),
    ):
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(httpx.ProxyError, match="Proxy error"):
                await client.get("https://example.com")

    assert mock_asleep.call_count == 0


def test_retryable_exception(mock_responses: MockResponse) -> None:
    mock_sleep, _ = mock_responses
    transport = RetryTransport()

    with patch("httpx.HTTPTransport.handle_request", side_effect=httpx.ReadTimeout("Timeout!")):
        with httpx.Client(transport=transport) as client:
            with pytest.raises(httpx.ReadTimeout, match="Timeout!"):
                client.get("https://example.com")

    assert mock_sleep.call_count == 10


def test_retryable_exception_custom_exception(mock_responses: MockResponse) -> None:
    mock_sleep, _ = mock_responses
    transport = RetryTransport(retry=Retry(retry_on_exceptions=[ValueError]))

    with patch("httpx.HTTPTransport.handle_request", side_effect=ValueError("oops")):
        with httpx.Client(transport=transport) as client:
            with pytest.raises(ValueError, match="oops"):
                client.get("https://example.com")

    assert mock_sleep.call_count == 10


@pytest.mark.parametrize("status_code", Retry.RETRYABLE_STATUS_CODES)
def test_retry_operation_always_closes_response(status_code: int) -> None:
    responses = []

    def send_method(request: httpx.Request) -> httpx.Response:
        response = Mock(spec=httpx.Response)
        response.status_code = status_code
        response.headers = httpx.Headers()
        response.extensions = {}
        response.close = Mock()

        responses.append(response)
        return response

    _retry_operation(request=httpx.Request("GET", "https://example.com"), send_method=send_method, retry=Retry())

    assert all(r.close.called for r in responses[:-1])


@pytest.mark.asyncio
async def test_async_retryable_exception(
    mock_async_responses: AsyncMockResponse,
) -> None:
    mock_asleep, _ = mock_async_responses
    transport = RetryTransport()

    with patch(
        "httpx.AsyncHTTPTransport.handle_async_request",
        side_effect=httpx.ReadTimeout("oops"),
    ):
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(httpx.ReadTimeout, match="oops"):
                await client.get("https://example.com")

    assert mock_asleep.call_count == 10


@pytest.mark.asyncio
async def test_async_retryable_exception_custom_exception(
    mock_async_responses: AsyncMockResponse,
) -> None:
    mock_asleep, _ = mock_async_responses
    transport = RetryTransport(retry=Retry(retry_on_exceptions=[ValueError]))

    with patch(
        "httpx.AsyncHTTPTransport.handle_async_request",
        side_effect=ValueError("Timeout!"),
    ):
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(ValueError, match="Timeout!"):
                await client.get("https://example.com")

    assert mock_asleep.call_count == 10


@pytest.mark.asyncio
async def test_successful_async_request_logs(
    mock_async_responses: AsyncMockResponse, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    mock_asleep, _ = mock_async_responses
    transport = RetryTransport()

    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.get("https://example.com")

    assert response.status_code == 200
    assert mock_asleep.call_count == 0
    assert "handle_async_request started request=<Request('GET', 'https://example.com')>" in caplog.text
    assert (
        "handle_async_request finished request=<Request('GET', 'https://example.com')> response=<Response [200 OK]>"
        in caplog.text
    )


def test_custom_retryable_exception(mock_responses: MockResponse) -> None:
    mock_sleep, _ = mock_responses

    retry = Retry(retry_on_exceptions=[httpx.ProxyError])
    transport = RetryTransport(retry=retry)

    with patch(
        "httpx.HTTPTransport.handle_request",
        side_effect=httpx.ProxyError("Proxy error"),
    ):
        with httpx.Client(transport=transport) as client:
            with pytest.raises(httpx.ProxyError, match="Proxy error"):
                client.get("https://example.com")

    assert mock_sleep.call_count == 10

    # Verify other exceptions are not retried
    transport = RetryTransport(retry=retry)
    with patch("httpx.HTTPTransport.handle_request", side_effect=httpx.ReadTimeout("Timeout!")):
        with httpx.Client(transport=transport) as client:
            with pytest.raises(httpx.ReadTimeout, match="Timeout!"):
                client.get("https://example.com")

    assert mock_sleep.call_count == 10  # Count shouldn't increase


def test_retries_reset_for_new_request(mock_responses: MockResponse) -> None:
    mock_sleep, status_code_sequences = mock_responses
    status_code_sequences["https://example.com/fail"] = status_codes([(429, None)])
    status_code_sequences["https://example.com/fail2"] = status_codes([(429, None)])
    transport = RetryTransport()

    with httpx.Client(transport=transport) as client:
        response = client.get("https://example.com/fail")
        assert response.status_code == 429

        response = client.get("https://example.com/fail2")
        assert response.status_code == 429

    assert mock_sleep.call_count == 20


def test_retry_respects_retry_after_header(mock_responses: MockResponse) -> None:
    mock_sleep, status_code_sequences = mock_responses
    status_code_sequences["https://example.com/fail"] = status_codes([(429, "5")])
    transport = RetryTransport()

    with httpx.Client(transport=transport) as client:
        response = client.get("https://example.com/fail")
        assert response.status_code == 429

    assert mock_sleep.call_count == 10
    mock_sleep.assert_has_calls([call(5)] * 10)


def test_transport_logs_retry_operation(mock_responses: MockResponse, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    mock_sleep, status_code_sequences = mock_responses
    status_code_sequences["https://example.com/fail"] = status_codes([(429, "5")])
    transport = RetryTransport()

    with httpx.Client(transport=transport) as client:
        response = client.get("https://example.com/fail")
        assert response.status_code == 429

    records = [r for r in caplog.records if r.message.startswith("_retry_operation")]

    assert len(records) == 10
    assert records[0].message == (
        "_retry_operation retrying request=<Request('GET', 'https://example.com/fail')> "
        "response=<Response [429 Too Many Requests]> retry=<Retry(total=10, attempts_made=0)>"
    )
    assert records[-1].message == (
        "_retry_operation retrying request=<Request('GET', 'https://example.com/fail')> "
        "response=<Response [429 Too Many Requests]> retry=<Retry(total=10, attempts_made=9)>"
    )


@pytest.mark.asyncio
async def test_async_retry_operation_logs(
    mock_async_responses: AsyncMockResponse, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    mock_asleep, status_code_sequences = mock_async_responses
    status_code_sequences["https://example.com/fail"] = astatus_codes([(429, "5")])
    transport = RetryTransport()

    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.get("https://example.com/fail")
        assert response.status_code == 429

    records = [r for r in caplog.records if r.message.startswith("_retry_operation_async")]
    assert len(records) == 10
    assert records[0].message == (
        "_retry_operation_async retrying request=<Request('GET', 'https://example.com/fail')> "
        "response=<Response [429 Too Many Requests]> retry=<Retry(total=10, attempts_made=0)>"
    )
    assert records[-1].message == (
        "_retry_operation_async retrying request=<Request('GET', 'https://example.com/fail')> "
        "response=<Response [429 Too Many Requests]> retry=<Retry(total=10, attempts_made=9)>"
    )


@pytest.mark.asyncio
async def test_async_successful_request(
    mock_async_responses: AsyncMockResponse,
) -> None:
    mock_asleep, status_code_sequences = mock_async_responses
    transport = RetryTransport()

    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.get("https://example.com")

    assert response.status_code == 200
    assert mock_asleep.call_count == 0


@pytest.mark.asyncio
async def test_async_failed_request(mock_async_responses: AsyncMockResponse) -> None:
    mock_asleep, status_code_sequences = mock_async_responses
    status_code_sequences["https://example.com/fail"] = astatus_codes([(429, None)])
    transport = RetryTransport()

    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.get("https://example.com/fail")

    assert response.status_code == 429
    assert mock_asleep.call_count == 10


@pytest.mark.asyncio
async def test_sync_only_transport() -> None:
    transport = RetryTransport(transport=MockHTTPTransport())

    # Sync works
    with httpx.Client(transport=transport) as client:
        response = client.get("https://example.com")
        assert response.status_code == 200

    # Async fails
    with pytest.raises(RuntimeError, match="Async request received but no async transport available"):
        async with httpx.AsyncClient(transport=transport) as client:
            await client.get("https://example.com")


@pytest.mark.asyncio
async def test_async_only_transport() -> None:
    transport = RetryTransport(transport=MockAsyncHTTPTransport())

    # Async works
    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.get("https://example.com")
        assert response.status_code == 200

    # Sync fails
    with pytest.raises(
        RuntimeError,
        match="Synchronous request received but no sync transport available",
    ):
        with httpx.Client(transport=transport) as client:
            client.get("https://example.com")


@pytest.mark.asyncio
async def test_async_unretryable_method(
    mock_async_responses: AsyncMockResponse,
) -> None:
    mock_asleep, status_code_sequences = mock_async_responses
    status_code_sequences["https://example.com/fail"] = astatus_codes([(429, None), (200, None)])
    transport = RetryTransport()

    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.post("https://example.com/fail")
        assert response.status_code == 429

    assert mock_asleep.call_count == 0


@pytest.mark.asyncio
async def test_sync_from_base_transport() -> None:
    transport = RetryTransport(transport=MockTransport())

    with httpx.Client(transport=transport) as client:
        response = client.get("https://example.com")
        assert response.status_code == 200


@pytest.mark.asyncio
async def test_async_from_base_transport() -> None:
    transport = RetryTransport(transport=MockAsyncTransport())

    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.get("https://example.com")
        assert response.status_code == 200


def test_retry_extension_overrides_transport(mock_responses: MockResponse) -> None:
    mock_sleep, status_code_sequences = mock_responses
    status_code_sequences["https://example.com/fail"] = status_codes([(429, None)])
    transport = RetryTransport(retry=Retry(total=10))

    request = httpx.Request("GET", "https://example.com/fail", extensions={"retry": Retry(total=2)})
    with httpx.Client(transport=transport) as client:
        response = client.send(request)

    assert response.status_code == 429
    assert mock_sleep.call_count == 2
    assert response.extensions["retry"].attempts_made == 2


def test_retry_extension_set_from_transport_when_absent(mock_responses: MockResponse) -> None:
    mock_sleep, _ = mock_responses
    transport = RetryTransport(retry=Retry(total=3))

    request = httpx.Request("GET", "https://example.com")
    with httpx.Client(transport=transport) as client:
        response = client.send(request)

    assert request.extensions["retry"] is transport.retry
    assert response.extensions["retry"] is transport.retry


@pytest.mark.asyncio
async def test_async_retry_extension_overrides_transport(mock_async_responses: AsyncMockResponse) -> None:
    mock_asleep, status_code_sequences = mock_async_responses
    status_code_sequences["https://example.com/fail"] = astatus_codes([(429, None)])
    transport = RetryTransport(retry=Retry(total=10))

    request = httpx.Request("GET", "https://example.com/fail", extensions={"retry": Retry(total=2)})
    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.send(request)

    assert response.status_code == 429
    assert mock_asleep.call_count == 2
    assert response.extensions["retry"].attempts_made == 2


@pytest.mark.asyncio
async def test_async_retry_extension_set_from_transport_when_absent(mock_async_responses: AsyncMockResponse) -> None:
    mock_asleep, _ = mock_async_responses
    transport = RetryTransport(retry=Retry(total=3))

    request = httpx.Request("GET", "https://example.com")
    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.send(request)

    assert request.extensions["retry"] is transport.retry
    assert response.extensions["retry"] is transport.retry


def test_retry_after_capped_by_total_timeout(mock_responses: MockResponse) -> None:
    mock_sleep, status_code_sequences = mock_responses
    status_code_sequences["https://example.com/fail"] = status_codes([(429, "120")])
    retry = Retry(total=10, total_timeout=10)
    transport = RetryTransport(retry=retry)

    with httpx.Client(transport=transport) as client:
        response = client.get("https://example.com/fail")

    assert response.status_code == 429
    total_slept = sum(c.args[0] for c in mock_sleep.call_args_list)
    assert total_slept <= 10
    assert mock_sleep.call_count < 10


@pytest.mark.asyncio
async def test_async_retry_after_capped_by_total_timeout(
    mock_async_responses: AsyncMockResponse,
) -> None:
    mock_asleep, status_code_sequences = mock_async_responses
    status_code_sequences["https://example.com/fail"] = astatus_codes([(429, "120")])
    retry = Retry(total=10, total_timeout=10)
    transport = RetryTransport(retry=retry)

    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.get("https://example.com/fail")

    assert response.status_code == 429
    total_slept = sum(c.args[0] for c in mock_asleep.call_args_list)
    assert total_slept <= 10
    assert mock_asleep.call_count < 10


@pytest.mark.parametrize("status_code", Retry.RETRYABLE_STATUS_CODES)
@pytest.mark.asyncio
async def test_retry_operation_async_always_closes_response(status_code: int) -> None:
    responses = []

    async def send_method(request: httpx.Request) -> httpx.Response:
        response = AsyncMock(spec=httpx.Response)
        response.status_code = status_code
        response.headers = httpx.Headers()
        response.extensions = {}
        response.aclose = AsyncMock()

        responses.append(response)
        return response

    await _retry_operation_async(
        request=httpx.Request("GET", "https://example.com"), send_method=send_method, retry=Retry()
    )

    assert all(r.aclose.called for r in responses[:-1])


# a retry backoff on one coroutine must not block peer coroutines sharing the
# event loop. These tests intentionally avoid the mock_asleep fixture because
# mocking sleep short-circuits the scheduler and defeats the check.


@pytest.mark.asyncio
async def test_async_retry_does_not_block_peer_coroutine() -> None:
    slow_calls = 0

    async def handle_request(request: Request) -> Response:
        nonlocal slow_calls
        if str(request.url) == "https://example.com/slow":
            slow_calls += 1
            if slow_calls == 1:
                return create_response(request, 503)
        return create_response(request, 200)

    with patch("httpx.AsyncHTTPTransport.handle_async_request", side_effect=handle_request):
        retry = Retry(total=3, backoff_factor=0.2, backoff_jitter=0.0)
        transport = RetryTransport(retry=retry)

        async with httpx.AsyncClient(transport=transport) as client:
            slow_task = asyncio.create_task(client.get("https://example.com/slow"))

            # Let slow reach its first 503 and enter asyncio.sleep before we race.
            await asyncio.sleep(0.05)

            fast_start = time.monotonic()
            fast_response = await client.get("https://example.com/fast")
            fast_elapsed = time.monotonic() - fast_start

            slow_response = await slow_task

        assert fast_response.status_code == 200
        assert slow_response.status_code == 200
        # Backoff for attempts_made=1 is 0.2 * 2 = 0.4s; fast must not be serialised behind it.
        assert fast_elapsed < 0.2, f"fast request took {fast_elapsed:.3f}s — retry appears to block peers"


@pytest.mark.asyncio
async def test_async_concurrent_retries_do_not_serialize() -> None:
    call_counts: dict[str, int] = {}

    async def handle_request(request: Request) -> Response:
        url = str(request.url)
        call_counts[url] = call_counts.get(url, 0) + 1
        if call_counts[url] == 1:
            return create_response(request, 503)
        return create_response(request, 200)

    with patch("httpx.AsyncHTTPTransport.handle_async_request", side_effect=handle_request):
        retry = Retry(total=2, backoff_factor=0.15, backoff_jitter=0.0)
        transport = RetryTransport(retry=retry)

        async with httpx.AsyncClient(transport=transport) as client:
            start = time.monotonic()
            responses = await asyncio.gather(
                client.get("https://example.com/a"),
                client.get("https://example.com/b"),
                client.get("https://example.com/c"),
            )
            elapsed = time.monotonic() - start

        assert [r.status_code for r in responses] == [200, 200, 200]
        # Each request sleeps 0.3s once. Parallel ≈ 0.3s; serialised ≈ 0.9s.
        assert elapsed < 0.7, f"three concurrent retries took {elapsed:.3f}s — they look serialised"


@pytest.mark.asyncio
async def test_async_retry_sleep_yields_to_event_loop() -> None:
    async def handle_request(request: Request) -> Response:
        if str(request.url) == "https://example.com/retry":
            if handle_request.calls == 0:  # type: ignore[attr-defined]
                handle_request.calls += 1  # type: ignore[attr-defined]
                return create_response(request, 503)
        return create_response(request, 200)

    handle_request.calls = 0  # type: ignore[attr-defined]

    counter = 0
    stop = asyncio.Event()

    async def ticker() -> None:
        nonlocal counter
        while not stop.is_set():
            await asyncio.sleep(0.01)
            counter += 1

    with patch("httpx.AsyncHTTPTransport.handle_async_request", side_effect=handle_request):
        retry = Retry(total=3, backoff_factor=0.2, backoff_jitter=0.0)
        transport = RetryTransport(retry=retry)

        async with httpx.AsyncClient(transport=transport) as client:
            ticker_task = asyncio.create_task(ticker())
            response = await client.get("https://example.com/retry")
            stop.set()
            await ticker_task

    assert response.status_code == 200
    # Retry sleep is 0.4s. A non-blocked loop should tick ~40 times at 10ms cadence;
    # a blocked loop would tick 0 or 1 times.
    assert counter > 5, f"ticker only advanced {counter} times during retry — event loop looks blocked"


@pytest.mark.asyncio
async def test_async_shared_transport_isolates_retry_state() -> None:
    call_counts: dict[str, int] = {}

    async def handle_request(request: Request) -> Response:
        url = str(request.url)
        call_counts[url] = call_counts.get(url, 0) + 1
        if call_counts[url] <= 2:
            return create_response(request, 503)
        return create_response(request, 200)

    with patch("httpx.AsyncHTTPTransport.handle_async_request", side_effect=handle_request):
        retry = Retry(total=3, total_timeout=10.0, backoff_factor=0.05, backoff_jitter=0.0)
        transport = RetryTransport(retry=retry)

        async with httpx.AsyncClient(transport=transport) as client:
            responses = await asyncio.gather(
                client.get("https://example.com/x"),
                client.get("https://example.com/y"),
            )

        assert [r.status_code for r in responses] == [200, 200]
        # The transport's seed Retry must remain pristine — concurrent requests
        # must not mutate it, or retry budgets leak across requests.
        assert transport.retry.attempts_made == 0
        assert transport.retry.elapsed_sleep == 0.0


def test_validate_response_retries_on_failure(mock_responses: MockResponse) -> None:
    mock_sleep, status_code_sequences = mock_responses
    call_count = 0

    def validate(response: httpx.Response) -> None:
        nonlocal call_count
        call_count += 1
        if call_count < 3:
            raise httpx.TimeoutException("not ready yet")

    retry = Retry(total=5, validate_response=validate)
    transport = RetryTransport(retry=retry)

    with httpx.Client(transport=transport) as client:
        response = client.get("https://example.com")

    assert response.status_code == 200
    assert call_count == 3
    assert mock_sleep.call_count == 2


def test_validate_response_non_retryable_exception_raises(mock_responses: MockResponse) -> None:
    mock_sleep, _ = mock_responses

    def validate(response: httpx.Response) -> None:
        raise ValueError("bad response")

    retry = Retry(total=5, validate_response=validate)
    transport = RetryTransport(retry=retry)

    with pytest.raises(ValueError, match="bad response"):
        with httpx.Client(transport=transport) as client:
            client.get("https://example.com")

    assert mock_sleep.call_count == 0


def test_validate_response_exhausted_returns_response(mock_responses: MockResponse) -> None:
    mock_sleep, _ = mock_responses

    def validate(response: httpx.Response) -> None:
        raise httpx.TimeoutException("always bad")

    retry = Retry(total=3, validate_response=validate)
    transport = RetryTransport(retry=retry)

    with httpx.Client(transport=transport) as client:
        response = client.get("https://example.com")

    assert response.status_code == 200
    assert mock_sleep.call_count == 3


def test_validate_response_async_callback_raises_for_sync_transport(mock_responses: MockResponse) -> None:
    mock_sleep, _ = mock_responses

    async def validate(response: httpx.Response) -> None:  # pragma: no cover
        pass

    retry = Retry(total=3, validate_response=validate)
    transport = RetryTransport(retry=retry)

    with pytest.raises(TypeError, match="validate_response must be a sync function"):
        with httpx.Client(transport=transport) as client:
            client.get("https://example.com")


def test_validate_response_awaitable_result_raises_for_sync_transport(
    mock_responses: MockResponse,
    wrap_async_validator: Callable[
        [Callable[[httpx.Response], Awaitable[None]]], Callable[[httpx.Response], Awaitable[None]]
    ],
) -> None:
    mock_sleep, _ = mock_responses
    validate = AsyncMock()
    retry = Retry(total=3, validate_response=wrap_async_validator(validate), retry_on_exceptions=[TypeError])

    with httpx.Client(transport=RetryTransport(retry=retry)) as client:
        with pytest.raises(TypeError, match="validate_response must be a sync function"):
            client.get("https://example.com")

    validate.assert_not_awaited()
    assert mock_sleep.call_count == 0


def test_validate_response_awaitable_result_closes_stream_for_sync_transport(
    wrap_async_validator: Callable[
        [Callable[[httpx.Response], Awaitable[None]]], Callable[[httpx.Response], Awaitable[None]]
    ],
) -> None:
    stream = TrackingByteStream()
    send = Mock(return_value=Response(200, stream=stream))
    retry = Retry(validate_response=wrap_async_validator(AsyncMock()))

    with httpx.Client(transport=RetryTransport(transport=httpx.MockTransport(send), retry=retry)) as client:
        with pytest.raises(TypeError, match="validate_response must be a sync function"):
            client.get("https://example.com")

    assert stream.close_count == 1
    send.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("retryable", [False, True], ids=["terminal-error", "retry"])
async def test_async_validate_response_awaits_callback_result(
    wrap_async_validator: Callable[
        [Callable[[httpx.Response], Awaitable[None]]], Callable[[httpx.Response], Awaitable[None]]
    ],
    retryable: bool,
) -> None:
    requests = 0
    validated: list[str] = []
    error = httpx.ReadTimeout("result not ready") if retryable else ValueError("invalid result")

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(200, headers={"X-Result": "pending" if requests == 1 else "ready"})

    async def validate(response: httpx.Response) -> None:
        await asyncio.sleep(0)
        assert response.request.url == "https://example.com/result"
        validated.append(response.headers["X-Result"])
        if response.headers["X-Result"] == "pending":
            raise error

    retry = Retry(total=2, validate_response=wrap_async_validator(validate))
    transport = RetryTransport(transport=httpx.MockTransport(handle), retry=retry)
    async with httpx.AsyncClient(transport=transport) as client:
        if retryable:
            response = await client.get("https://example.com/result")
            assert response.headers["X-Result"] == "ready"
        else:
            with pytest.raises(ValueError, match="invalid result") as exc_info:
                await client.get("https://example.com/result")
            assert exc_info.value is error

    assert requests == (2 if retryable else 1)
    assert validated == (["pending", "ready"] if retryable else ["pending"])


@pytest.mark.asyncio
async def test_async_validate_response_retries_on_failure(mock_async_responses: AsyncMockResponse) -> None:
    mock_asleep, _ = mock_async_responses
    call_count = 0

    async def validate(response: httpx.Response) -> None:
        nonlocal call_count
        call_count += 1
        if call_count < 3:
            raise httpx.TimeoutException("not ready yet")

    retry = Retry(total=5, validate_response=validate)
    transport = RetryTransport(retry=retry)

    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.get("https://example.com")

    assert response.status_code == 200
    assert call_count == 3
    assert mock_asleep.call_count == 2


@pytest.mark.asyncio
async def test_async_validate_response_non_retryable_exception_raises(mock_async_responses: AsyncMockResponse) -> None:
    mock_asleep, _ = mock_async_responses

    async def validate(response: httpx.Response) -> None:
        raise ValueError("bad response")

    retry = Retry(total=5, validate_response=validate)
    transport = RetryTransport(retry=retry)

    with pytest.raises(ValueError, match="bad response"):
        async with httpx.AsyncClient(transport=transport) as client:
            await client.get("https://example.com")

    assert mock_asleep.call_count == 0


@pytest.mark.asyncio
async def test_async_validate_response_sync_callback(mock_async_responses: AsyncMockResponse) -> None:
    mock_asleep, _ = mock_async_responses
    call_count = 0

    def validate(response: httpx.Response) -> None:
        nonlocal call_count
        call_count += 1
        if call_count < 2:
            raise httpx.TimeoutException("not ready yet")

    retry = Retry(total=5, validate_response=validate)
    transport = RetryTransport(retry=retry)

    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.get("https://example.com")

    assert response.status_code == 200
    assert call_count == 2
    assert mock_asleep.call_count == 1


@pytest.mark.asyncio
async def test_async_validate_response_exhausted_returns_response(mock_async_responses: AsyncMockResponse) -> None:
    mock_asleep, _ = mock_async_responses

    async def validate(response: httpx.Response) -> None:
        raise httpx.TimeoutException("always bad")

    retry = Retry(total=3, validate_response=validate)
    transport = RetryTransport(retry=retry)

    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.get("https://example.com")

    assert response.status_code == 200
    assert mock_asleep.call_count == 3


def test_validate_response_not_called_for_retryable_status(mock_responses: MockResponse) -> None:
    mock_sleep, status_code_sequences = mock_responses
    status_code_sequences["https://example.com/fail"] = status_codes([(503, None), (200, None)])
    validated = []

    def validate(response: httpx.Response) -> None:
        validated.append(response.status_code)

    retry = Retry(total=5, validate_response=validate)
    transport = RetryTransport(retry=retry)

    with httpx.Client(transport=transport) as client:
        response = client.get("https://example.com/fail")

    assert response.status_code == 200
    assert validated == [200]


@pytest.mark.parametrize("error", [ValueError("bad response"), KeyboardInterrupt()])
def test_validate_response_terminal_error_closes_stream(error: BaseException) -> None:
    stream = TrackingByteStream()
    response = Response(200, stream=stream)
    send = Mock(return_value=response)

    def validate(actual_response: Response) -> None:
        assert actual_response is response
        raise error

    transport = RetryTransport(transport=httpx.MockTransport(send), retry=Retry(validate_response=validate))
    with httpx.Client(transport=transport) as client:
        with pytest.raises(type(error)) as exc_info:
            client.get("https://example.com")

        assert exc_info.value is error
        assert response.is_closed
        assert stream.close_count == 1
        send.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("async_validator", [False, True])
async def test_async_validate_response_terminal_error_closes_stream(async_validator: bool) -> None:
    stream = TrackingAsyncByteStream()
    response = Response(200, stream=stream)
    send = Mock(return_value=response)
    error = ValueError("bad response")

    def validate(actual_response: Response) -> None:
        assert actual_response is response
        raise error

    async def avalidate(actual_response: Response) -> None:
        validate(actual_response)

    retry = Retry(validate_response=avalidate if async_validator else validate)
    transport = RetryTransport(transport=httpx.MockTransport(send), retry=retry)
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(ValueError) as exc_info:
            await client.get("https://example.com")

        assert exc_info.value is error
        assert response.is_closed
        assert stream.close_count == 1
        send.assert_called_once()


@pytest.mark.asyncio
async def test_async_validate_response_cancellation_closes_stream() -> None:
    stream = TrackingAsyncByteStream()
    response = Response(200, stream=stream)
    send = Mock(return_value=response)
    validating = asyncio.Event()

    async def validate(actual_response: Response) -> None:
        assert actual_response is response
        validating.set()
        await asyncio.Event().wait()

    transport = RetryTransport(transport=httpx.MockTransport(send), retry=Retry(validate_response=validate))
    async with httpx.AsyncClient(transport=transport) as client:
        task = asyncio.create_task(client.get("https://example.com"))
        await asyncio.wait_for(validating.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert response.is_closed
        assert stream.close_count == 1
        send.assert_called_once()


def test_validate_response_success_keeps_stream_open() -> None:
    stream = TrackingByteStream()
    response = Response(200, stream=stream)
    validate = Mock()
    transport = RetryTransport(
        transport=httpx.MockTransport(lambda _: response), retry=Retry(validate_response=validate)
    )
    with httpx.Client(transport=transport) as client:
        result = client.send(client.build_request("GET", "https://example.com"), stream=True)

        validate.assert_called_once_with(response)
        assert result is response
        assert not response.is_closed
        assert stream.close_count == 0
        assert response.read() == b"response body"
        assert stream.close_count == 1


@pytest.mark.asyncio
async def test_async_validate_response_success_keeps_stream_open() -> None:
    stream = TrackingAsyncByteStream()
    response = Response(200, stream=stream)
    validate = AsyncMock()
    transport = RetryTransport(
        transport=httpx.MockTransport(lambda _: response), retry=Retry(validate_response=validate)
    )
    async with httpx.AsyncClient(transport=transport) as client:
        result = await client.send(client.build_request("GET", "https://example.com"), stream=True)

        validate.assert_awaited_once_with(response)
        assert result is response
        assert not response.is_closed
        assert stream.close_count == 0
        assert await response.aread() == b"response body"
        assert stream.close_count == 1


def test_transport_context_manager_forwards_lifecycle() -> None:
    underlying = MagicMock(spec=httpx.BaseTransport)

    def handle(request: Request) -> Response:
        underlying.__enter__.assert_called_once_with()
        return Response(200, request=request)

    underlying.handle_request.side_effect = handle
    error = ValueError("error in client context")
    with pytest.raises(ValueError) as exc_info:
        with httpx.Client(transport=RetryTransport(transport=underlying)) as client:
            assert client.get("https://example.invalid").status_code == 200
            raise error

    assert exc_info.value is error
    underlying.__exit__.assert_called_once()
    exc_type, exc_value, traceback = underlying.__exit__.call_args.args
    assert exc_type is ValueError
    assert exc_value is error
    assert traceback is not None
    underlying.close.assert_not_called()


@pytest.mark.asyncio
async def test_async_transport_context_manager_forwards_lifecycle() -> None:
    underlying = MagicMock(spec=httpx.AsyncBaseTransport)

    async def handle(request: Request) -> Response:
        underlying.__aenter__.assert_awaited_once_with()
        return Response(200, request=request)

    underlying.handle_async_request.side_effect = handle
    error = ValueError("error in client context")
    with pytest.raises(ValueError) as exc_info:
        async with httpx.AsyncClient(transport=RetryTransport(transport=underlying)) as client:
            assert (await client.get("https://example.invalid")).status_code == 200
            raise error

    assert exc_info.value is error
    underlying.__aexit__.assert_awaited_once()
    exc_type, exc_value, traceback = underlying.__aexit__.await_args.args
    assert exc_type is ValueError
    assert exc_value is error
    assert traceback is not None
    underlying.aclose.assert_not_awaited()


@pytest.mark.asyncio
async def test_transport_explicit_close_without_context_manager() -> None:
    sync_transport = MagicMock(spec=httpx.BaseTransport)
    async_transport = MagicMock(spec=httpx.AsyncBaseTransport)
    with_sync = RetryTransport(transport=sync_transport)
    with_async = RetryTransport(transport=async_transport)

    with_sync.close()
    await with_sync.aclose()
    with_async.close()
    await with_async.aclose()

    sync_transport.close.assert_called_once_with()
    async_transport.aclose.assert_awaited_once_with()
