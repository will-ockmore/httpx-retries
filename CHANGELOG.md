# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.7.0] - 2026-12-19

### Added
- Support Trio during asynchronous retry sleeps, including backoff delays and cancellation ([#84](https://github.com/will-ockmore/httpx-retries/pull/84)).

### Changed
- `anyio` is now a runtime dependency (`anyio>=3.0`), used for asynchronous retry sleeps ([#84](https://github.com/will-ockmore/httpx-retries/pull/84)).
- Synchronous requests now raise `TypeError` when `validate_response` returns an awaitable (for example an async callable object or a wrapper returning a coroutine); previously validation was silently skipped ([#85](https://github.com/will-ockmore/httpx-retries/pull/85)).
- Empty `allowed_methods` and `status_forcelist` are now respected: `Retry(status_forcelist=[])` disables status-based retries and `Retry(allowed_methods=[])` disables retries for all methods, instead of falling back to the defaults ([#87](https://github.com/will-ockmore/httpx-retries/pull/87)).

### Fixed
- Close the response stream when `validate_response` raises an error that will not be retried, including when an asynchronous validator is cancelled ([#83](https://github.com/will-ockmore/httpx-retries/pull/83)).
- Await response validator results from async callable objects, coroutine-returning wrappers, and custom awaitables; reject these results in synchronous requests instead of silently skipping validation ([#85](https://github.com/will-ockmore/httpx-retries/pull/85)).
- Honor empty `allowed_methods` and `status_forcelist` iterables instead of restoring the default retry rules ([#87](https://github.com/will-ockmore/httpx-retries/pull/87)).

## [0.6.0] - 2026-07-06

### Added
- `retry_request` and `aretry_request` helpers, which run the retry loop at the client level so that errors raised while reading the response body (such as `ReadTimeout` and `RemoteProtocolError`) are retried. This is something `RetryTransport` cannot do, as transports return before the body is read. They reject a client that already uses `RetryTransport` to avoid retrying every request twice.
- `validate_response` option on `Retry` to retry when a callback rejects an otherwise-successful response (for example, content-level blocks such as a CAPTCHA or authorization wall).
- `request.extensions["retry"]` support, allowing the `Retry` configuration to be overridden per request; the resolved `Retry` is also attached to `response.extensions["retry"]` for introspection.
- `Retry.copy_with` to derive a modified `Retry` (mirroring `httpx.URL.copy_with`), convenient for per-request overrides via `request.extensions["retry"]`.

## [0.5.0] - 2026-04-20

### Added
- `total_timeout` parameter on `Retry` to cap the cumulative time spent sleeping across retry attempts on a single request.
- FAQ section explaining retry behaviour for read errors.
- Security note in the logging docs warning that DEBUG logs include full request URLs, including query strings.

### Changed
- Dropped support for Python 3.9; added classifiers for Python 3.13 and 3.14.
- Non-standard HTTP methods are now accepted without raising; `Retry.allowed_methods` stores uppercase strings rather than `http.HTTPMethod` members.

### Fixed
- Log a warning when a `Retry-After` HTTP-date value is parsed without timezone info, instead of silently using the local offset.
- `parse_retry_after` now rejects non-ASCII digit characters per RFC 7231.

## [0.4.6] - 2026-02-18

### Fixed
- Don't recalculate `time_to_sleep` unecessarily

## [0.4.5] - 2025-10-17

### Fixed
- Close all responses, not just server errors

## [0.4.4] - 2025-10-17

### Fixed
- Always close responses when retrying operations


## [0.4.3] - 2025-10-07

### Added
- Allow arbitrary exceptions to be provided to `Retry.retry_on_exceptions`

### Fixed
- Close transports correctly on exit
- Simplify`Retry` subclassing

## [0.4.2] - 2025-09-02

### Fixed
- Allow non-standard status codes to be passed to the `status_forcelist` parameter for `Retry`, and handled
in `Retry.is_retryable_status_code`.

## [0.4.1] - 2025-08-23

### Added
- Included the request object in the retry logs within `RetryTransport._retry_operation` and `RetryTransport._retry_operation_async`.

### Fixed
- Relaxed the dependency specifier on `httpx` to include any version greater than `0.20.0`.

## [0.4.0] - 2025-05-18

### Added
- Added FAQs section to the docs.

### Fixed
- Loosen the restriction on `transport` when initializing `RetryTransport`, so that downstream transports can extend
from `httpx.BaseTransport` and `httpx.AsyncBaseTransport`.

## [0.3.2] - 2025-04-20

### Added
- Debug logging is now emitted for core functions
- Documentation updated to include guides to retry behaviour & logging

### Fixed
- When `Retry-After` is in the past, the default backoff is now used

## [0.3.1] - 2025-03-30

### Fixed
- Included missing HTTP verbs PATCH and CONNECT in the backwards-compatible HTTPMethod enum

## [0.3.0] - 2025-02-27

### Added
- Added a new parameter and behaviour for the Retry class to retry on a specified set of httpx exceptions.

## [0.2.4] - 2025-02-25

### Added
- Add contributor's guide and changelog

## [0.2.3] - 2025-01-27

### Fixed
- Add missing `py.typed` marker

## [0.2.2] - 2025-01-26

### Changed
- Improve documentation
- Include details about custom transport usage

## [0.2.1] - 2025-01-26

### Changed
- Tidy docs and correct CI workflows

## [0.2.0] - 2025-01-26

### Added
- Initial release

[Unreleased]: https://github.com/will-ockmore/httpx-retries/compare/0.7.0...HEAD
[0.7.0]: https://github.com/will-ockmore/httpx-retries/compare/0.6.0...0.7.0
[0.6.0]: https://github.com/will-ockmore/httpx-retries/compare/0.5.0...0.6.0
[0.5.0]: https://github.com/will-ockmore/httpx-retries/compare/0.4.6...0.5.0
[0.3.0]: https://github.com/will-ockmore/httpx-retries/releases/tag/0.3.0
[0.2.4]: https://github.com/will-ockmore/httpx-retries/releases/tag/0.2.4
[0.2.3]: https://github.com/will-ockmore/httpx-retries/releases/tag/0.2.3
[0.2.2]: https://github.com/will-ockmore/httpx-retries/releases/tag/0.2.2
[0.2.1]: https://github.com/will-ockmore/httpx-retries/releases/tag/0.2.1
[0.2.0]: https://github.com/will-ockmore/httpx-retries/releases/tag/0.2.0
