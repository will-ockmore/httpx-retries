import inspect
import logging
from collections.abc import Callable, Coroutine
from functools import partial
from types import TracebackType
from typing import Any

import httpx

from .retry import Retry as Retry

logger = logging.getLogger(__name__)


def _retry_operation(
    request: httpx.Request,
    send_method: Callable[..., httpx.Response],
    retry: Retry,
) -> httpx.Response:
    response: httpx.Response | Exception | None = None

    while True:
        if response is not None:
            if isinstance(response, httpx.Response):
                response.close()

            logger.debug("_retry_operation retrying request=%s response=%s retry=%s", request, response, retry)
            retry = retry.increment()
            retry.sleep(response)
        try:
            response = send_method(request)
        except Exception as e:
            if retry.is_exhausted() or not retry.is_retryable_exception(e):
                raise

            response = e
            continue

        if retry.is_exhausted():
            response.extensions["retry"] = retry
            return response

        if not retry.is_retryable_status_code(response.status_code):
            if retry.validate_response is not None:
                # normally set by httpx _after_ calling this function, but we want the request in the validator
                response.request = request
                try:
                    validation_result = retry.validate_response(response)
                except Exception as e:
                    if retry.is_exhausted() or not retry.is_retryable_exception(e):
                        response.close()
                        raise
                    continue
                except BaseException:
                    response.close()
                    raise
                if inspect.isawaitable(validation_result):
                    if inspect.iscoroutine(validation_result):
                        validation_result.close()
                    response.close()
                    raise TypeError("validate_response must be a sync function when using a sync transport or client")
            response.extensions["retry"] = retry
            return response


async def _retry_operation_async(
    request: httpx.Request,
    send_method: Callable[..., Coroutine[Any, Any, httpx.Response]],
    retry: Retry,
) -> httpx.Response:
    response: httpx.Response | Exception | None = None

    while True:
        if response is not None:
            if isinstance(response, httpx.Response):
                await response.aclose()

            logger.debug("_retry_operation_async retrying request=%s response=%s retry=%s", request, response, retry)
            retry = retry.increment()
            await retry.asleep(response)
        try:
            response = await send_method(request)
        except Exception as e:
            if retry.is_exhausted() or not retry.is_retryable_exception(e):
                raise

            response = e
            continue

        if retry.is_exhausted():
            response.extensions["retry"] = retry
            return response

        if not retry.is_retryable_status_code(response.status_code):
            if retry.validate_response is not None:
                # normally set by httpx _after_ calling this function, but we want the request in the validator
                response.request = request
                try:
                    validation_result = retry.validate_response(response)
                    if inspect.isawaitable(validation_result):
                        await validation_result
                except Exception as e:
                    if retry.is_exhausted() or not retry.is_retryable_exception(e):
                        await response.aclose()
                        raise
                    continue
                except BaseException:
                    await response.aclose()
                    raise
            response.extensions["retry"] = retry
            return response


class RetryTransport(httpx.BaseTransport, httpx.AsyncBaseTransport):
    """
    A transport that automatically retries requests.

    ```python
    with httpx.Client(transport=RetryTransport()) as client:
        response = client.get("https://example.com")

    async with httpx.AsyncClient(transport=RetryTransport()) as client:
        response = await client.get("https://example.com")
    ```

    If you want to use a specific retry strategy, provide a [Retry][httpx_retries.Retry] configuration:

    ```python
    retry = Retry(total=5, backoff_factor=0.5)
    transport = RetryTransport(retry=retry)

    with httpx.Client(transport=transport) as client:
        response = client.get("https://example.com")
    ```

    By default, the implementation will create a sync and async transport internally, and use whichever is appropriate
    for the request. If you want to configure your own transport, provide it to the `transport` argument:

    ```python
    transport = RetryTransport(transport=httpx.HTTPTransport(local_address="0.0.0.0"))
    ```

    Args:
        transport: Optional transport to wrap. If not provided, async and sync transports are created internally.
        retry: The retry configuration.
    """

    def __init__(
        self,
        transport: httpx.BaseTransport | httpx.AsyncBaseTransport | None = None,
        retry: Retry | None = None,
    ) -> None:
        self.retry = retry or Retry()

        if transport is not None:
            self._sync_transport = transport if isinstance(transport, httpx.BaseTransport) else None
            self._async_transport = transport if isinstance(transport, httpx.AsyncBaseTransport) else None
        else:
            self._sync_transport = httpx.HTTPTransport()
            self._async_transport = httpx.AsyncHTTPTransport()

    def __enter__(self) -> "RetryTransport":
        if self._sync_transport is not None:
            self._sync_transport.__enter__()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_value: BaseException | None = None,
        traceback: TracebackType | None = None,
    ) -> None:
        if self._sync_transport is not None:
            self._sync_transport.__exit__(exc_type, exc_value, traceback)

    async def __aenter__(self) -> "RetryTransport":
        if self._async_transport is not None:
            await self._async_transport.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_value: BaseException | None = None,
        traceback: TracebackType | None = None,
    ) -> None:
        if self._async_transport is not None:
            await self._async_transport.__aexit__(exc_type, exc_value, traceback)

    def close(self) -> None:
        """
        Closes this transport.
        """
        if self._sync_transport is not None:
            self._sync_transport.close()

    async def aclose(self) -> None:
        """
        Closes this transport.
        """
        if self._async_transport is not None:
            await self._async_transport.aclose()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """
        Sends an HTTP request, possibly with retries.

        Args:
            request (httpx.Request): The request to send.

        Returns:
            The final response.
        """
        if self._sync_transport is None:
            raise RuntimeError("Synchronous request received but no sync transport available")

        logger.debug("handle_request started request=%s", request)

        retry: Retry = request.extensions.setdefault("retry", self.retry)

        if retry.is_retryable_method(request.method):
            if retry.validate_response is not None and inspect.iscoroutinefunction(retry.validate_response):
                raise TypeError("validate_response must be a sync function when using a sync transport")

            send_method = partial(self._sync_transport.handle_request)
            response = _retry_operation(request, send_method, retry)
        else:
            response = self._sync_transport.handle_request(request)

        logger.debug("handle_request finished request=%s response=%s", request, response)

        return response

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Sends an HTTP request, possibly with retries.

        Args:
            request: The request to perform.

        Returns:
            The final response.
        """
        if self._async_transport is None:
            raise RuntimeError("Async request received but no async transport available")

        logger.debug("handle_async_request started request=%s", request)

        retry: Retry = request.extensions.setdefault("retry", self.retry)

        if retry.is_retryable_method(request.method):
            send_method = partial(self._async_transport.handle_async_request)
            response = await _retry_operation_async(request, send_method, retry)
        else:
            response = await self._async_transport.handle_async_request(request)

        logger.debug("handle_async_request finished request=%s response=%s", request, response)

        return response
