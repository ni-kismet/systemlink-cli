"""Tests for refactored utility functions."""

import unicodedata
from contextlib import redirect_stderr
from io import StringIO
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests
from hypothesis import given, strategies as st

from slcli.utils import (
    ExitCodes,
    _extract_response_error_message,
    _extract_response_status_code,
    extract_error_type,
    handle_api_error,
    parse_inner_errors,
    sanitize_filename,
)


def test_sanitize_filename() -> None:
    """Test filename sanitization."""
    # Basic case
    assert sanitize_filename("Test Name") == "test-name"

    # Special characters
    assert sanitize_filename("Test & Name!") == "test-name"

    # Multiple spaces
    assert sanitize_filename("Test   Multiple   Spaces") == "test-multiple-spaces"

    # Already clean name
    assert sanitize_filename("test-name") == "test-name"

    # Empty string
    assert sanitize_filename("", "fallback") == "fallback"

    # Only special characters
    assert sanitize_filename("!!!@@@", "fallback") == "fallback"

    # Apostrophes and quotes
    assert sanitize_filename("Darren's Test Template") == "darrens-test-template"


@given(name=st.text(max_size=200))
def test_sanitize_filename_generated_values_are_safe_and_nonempty(name: str) -> None:
    """Arbitrary input cannot produce path separators, controls, or an empty name."""
    sanitized = sanitize_filename(name)

    assert sanitized
    assert "/" not in sanitized
    assert "\\" not in sanitized
    assert "." not in sanitized
    assert all(unicodedata.category(character) != "Cc" for character in sanitized)
    assert sanitized == sanitized.lower()


@given(name=st.text(alphabet="!@#$%^&*()+=[]{};:',.?/\\", max_size=100))
def test_sanitize_filename_uses_fallback_for_generated_unsafe_names(name: str) -> None:
    """Names with no supported characters resolve to the caller's fallback."""
    assert sanitize_filename(name, "custom-fallback") == "custom-fallback"


def test_extract_error_type() -> None:
    """Test error type extraction."""
    # Full class name
    assert (
        extract_error_type("Skyline.WorkOrder.WorkflowNotFoundOrNoAccess")
        == "WorkflowNotFoundOrNoAccess"
    )

    # Simple name
    assert extract_error_type("ValidationError") == "ValidationError"

    # Empty string
    assert extract_error_type("") == ""


def test_parse_inner_errors() -> None:
    """Test inner error parsing."""
    inner_errors = [
        {
            "name": "Skyline.WorkOrder.WorkflowNotFoundOrNoAccess",
            "message": "Workflow not found",
            "resourceId": "123",
            "resourceType": "workflow",
        },
        {"name": "ValidationError", "message": "Invalid input", "resourceId": "456"},
    ]

    result = parse_inner_errors(inner_errors)

    assert len(result) == 2
    assert result[0]["type"] == "WorkflowNotFoundOrNoAccess"
    assert result[0]["message"] == "Workflow not found"
    assert result[0]["resource_id"] == "123"
    assert result[0]["resource_type"] == "workflow"

    assert result[1]["type"] == "ValidationError"
    assert result[1]["message"] == "Invalid input"
    assert result[1]["resource_id"] == "456"
    assert result[1]["resource_type"] == ""


def test_parse_inner_errors_empty() -> None:
    """Test parsing empty inner errors list."""
    result = parse_inner_errors([])
    assert result == []


def test_handle_api_error_forbidden(capsys: Any) -> None:
    """Forbidden errors should map to permission denied."""
    with pytest.raises(SystemExit) as exc_info:
        handle_api_error(Exception("403 Forbidden"))

    captured = capsys.readouterr()
    assert exc_info.value.code == ExitCodes.PERMISSION_DENIED
    assert "Permission denied" in captured.err


def _make_http_error(status_code: int, body: Any) -> requests.HTTPError:
    """Create a requests.HTTPError with a mock response containing the given JSON body."""
    response = MagicMock(spec=requests.Response)
    response.status_code = status_code
    response.json.return_value = body
    exc = requests.HTTPError(
        f"{status_code} Client Error: Bad Request for url: https://example.com/api"
    )
    exc.response = response
    return exc


def test_handle_api_error_extracts_error_message(capsys: Any) -> None:
    """Server error body message should be shown instead of generic HTTP status."""
    exc = _make_http_error(
        400,
        {"error": {"message": "Workspace 'Fred' was not found.", "code": -251046}},
    )
    with pytest.raises(SystemExit) as exc_info:
        handle_api_error(exc)

    captured = capsys.readouterr()
    assert exc_info.value.code == ExitCodes.GENERAL_ERROR
    assert "Workspace 'Fred' was not found." in captured.err


def test_handle_api_error_extracts_toplevel_message(capsys: Any) -> None:
    """Top-level message field from the response body should be displayed."""
    exc = _make_http_error(400, {"message": "Something went wrong"})
    with pytest.raises(SystemExit) as exc_info:
        handle_api_error(exc)

    captured = capsys.readouterr()
    assert exc_info.value.code == ExitCodes.GENERAL_ERROR
    assert "Something went wrong" in captured.err


def test_handle_api_error_falls_back_without_json(capsys: Any) -> None:
    """Error without parseable JSON should fall back to the exception string."""
    response = MagicMock(spec=requests.Response)
    response.json.side_effect = ValueError("No JSON")
    exc = requests.HTTPError("400 Bad Request for url: https://example.com/api")
    exc.response = response

    with pytest.raises(SystemExit) as exc_info:
        handle_api_error(exc)

    captured = capsys.readouterr()
    assert exc_info.value.code == ExitCodes.GENERAL_ERROR
    assert "400 Bad Request" in captured.err


def test_handle_api_error_permission_from_response_body(capsys: Any) -> None:
    """403 response with a body message should still map to permission denied."""
    exc = _make_http_error(
        403,
        {"error": {"message": "Unauthorized access to workspace"}},
    )
    with pytest.raises(SystemExit) as exc_info:
        handle_api_error(exc)

    captured = capsys.readouterr()
    assert exc_info.value.code == ExitCodes.PERMISSION_DENIED
    assert "Unauthorized access to workspace" in captured.err


def test_handle_api_error_uses_404_status_when_message_lacks_keyword(capsys: Any) -> None:
    """404 responses should map to not found even without matching body text."""
    exc = _make_http_error(
        404,
        {"error": {"message": "Workspace 'Fred' does not exist."}},
    )
    with pytest.raises(SystemExit) as exc_info:
        handle_api_error(exc)

    captured = capsys.readouterr()
    assert exc_info.value.code == ExitCodes.NOT_FOUND
    assert "Workspace 'Fred' does not exist." in captured.err


def test_handle_api_error_uses_403_status_when_message_lacks_keyword(capsys: Any) -> None:
    """403 responses should map to permission denied from the status code."""
    exc = _make_http_error(
        403,
        {"error": {"message": "Access denied."}},
    )
    with pytest.raises(SystemExit) as exc_info:
        handle_api_error(exc)

    captured = capsys.readouterr()
    assert exc_info.value.code == ExitCodes.PERMISSION_DENIED
    assert "Access denied." in captured.err


@pytest.mark.parametrize(
    "exc",
    [requests.Timeout("operation timed out"), requests.ConnectionError("host unavailable")],
)
def test_handle_api_error_classifies_transport_types(exc: Exception, capsys: Any) -> None:
    """Transport failures use the network exit code regardless of message wording."""
    with pytest.raises(SystemExit) as result:
        handle_api_error(exc)
    assert result.value.code == ExitCodes.NETWORK_ERROR
    assert "Network error" in capsys.readouterr().err


@given(
    status_code=st.sampled_from((400, 429, 500)),
    message=st.sampled_from(
        ("resource not found", "permission denied", "connection dropped", "request failed")
    ),
    nested_message=st.booleans(),
)
def test_http_error_statuses_use_general_error_regardless_of_message(
    status_code: int, message: str, nested_message: bool
) -> None:
    """Selected client/server error statuses do not infer an exit code from body text."""
    body = {"error": {"message": message}} if nested_message else {"message": message}
    with redirect_stderr(StringIO()), pytest.raises(SystemExit) as result:
        handle_api_error(_make_http_error(status_code, body))
    assert result.value.code == ExitCodes.GENERAL_ERROR


@given(
    exception_type=st.sampled_from((requests.Timeout, requests.ConnectionError)),
    message=st.text(max_size=100),
)
def test_transport_errors_use_network_code_for_any_message(
    exception_type: type[requests.RequestException], message: str
) -> None:
    """Transport exception types use the network exit code regardless of their wording."""
    with redirect_stderr(StringIO()), pytest.raises(SystemExit) as result:
        handle_api_error(exception_type(message))
    assert result.value.code == ExitCodes.NETWORK_ERROR


def test_handle_api_error_status_precedes_message(capsys: Any) -> None:
    """A permission response cannot become a not-found error through its message."""
    with pytest.raises(SystemExit) as result:
        handle_api_error(_make_http_error(403, {"message": "User not found or inaccessible"}))
    assert result.value.code == ExitCodes.PERMISSION_DENIED
    assert "Permission denied" in capsys.readouterr().err


def test_extract_response_error_message_no_response() -> None:
    """Plain Exception without a response attribute returns None."""
    assert _extract_response_error_message(Exception("boom")) is None


def test_extract_response_status_code_no_response() -> None:
    """Plain Exception without a response attribute returns no status code."""
    assert _extract_response_status_code(Exception("boom")) is None


def test_extract_response_status_code_with_response() -> None:
    """HTTP status codes are extracted from the response object."""
    exc = _make_http_error(404, {"error": {"message": "Missing"}})
    assert _extract_response_status_code(exc) == 404


def test_extract_response_error_message_nested_error() -> None:
    """SystemLink-style nested error body is extracted."""
    exc = _make_http_error(
        400,
        {"error": {"message": "Invalid input", "name": "Skyline.Validation"}},
    )
    assert _extract_response_error_message(exc) == "Invalid input"


class TestMakeApiRequestHttpMethods:
    """Tests for make_api_request HTTP method dispatch."""

    def _patch_keyring(self, monkeypatch: Any) -> None:
        """Set environment credentials for API request tests."""
        monkeypatch.setenv("SLCLI_API_URL", "http://localhost:8000")
        monkeypatch.setenv("SLCLI_API_KEY", "dummy-key")
        monkeypatch.setenv("SLCLI_PLATFORM", "SLE")

    def test_patch_method_dispatches_to_requests_patch(self, monkeypatch: Any) -> None:
        """make_api_request with PATCH calls requests.patch."""
        self._patch_keyring(monkeypatch)

        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()

        with patch("requests.patch", return_value=mock_response) as mock_patch:
            from slcli.utils import make_api_request

            result = make_api_request("PATCH", "http://localhost:8000/api/v1/resource/1")

        mock_patch.assert_called_once()
        call_kwargs = mock_patch.call_args
        assert call_kwargs[0][0] == "http://localhost:8000/api/v1/resource/1"
        assert result is mock_response

    def test_patch_method_sends_payload(self, monkeypatch: Any) -> None:
        """make_api_request with PATCH forwards the JSON payload."""
        self._patch_keyring(monkeypatch)

        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        payload = {"message": "updated text"}

        with patch("requests.patch", return_value=mock_response) as mock_patch:
            from slcli.utils import make_api_request

            make_api_request("PATCH", "http://localhost:8000/api/v1/resource/1", payload=payload)

        _, call_kwargs = mock_patch.call_args
        assert call_kwargs.get("json") == payload

    def test_request_timeout_is_forwarded(self, monkeypatch: Any) -> None:
        """make_api_request forwards an explicit timeout to Requests."""
        self._patch_keyring(monkeypatch)

        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()

        with patch("requests.get", return_value=mock_response) as mock_get:
            from slcli.utils import make_api_request

            make_api_request("GET", "http://localhost:8000/api/v1/resource", timeout=3.5)

        _, call_kwargs = mock_get.call_args
        assert call_kwargs["timeout"] == 3.5

    @pytest.mark.parametrize("method", ["get", "post", "put", "patch", "delete"])
    def test_request_has_finite_default_timeout(self, monkeypatch: Any, method: str) -> None:
        """Every shared HTTP method has bounded connection and read waits."""
        self._patch_keyring(monkeypatch)
        with patch(f"requests.{method}") as request:
            from slcli.utils import make_api_request

            make_api_request(method.upper(), "http://localhost:8000/api/v1/resource")
        assert request.call_args.kwargs["timeout"] == (10.0, 60.0)

    @pytest.mark.parametrize("timeout", [None, 120.0, (5.0, 300.0)])
    def test_web_request_preserves_timeout_override(self, monkeypatch: Any, timeout: Any) -> None:
        """Web routes retain explicit overrides for long-running requests."""
        self._patch_keyring(monkeypatch)
        with patch("requests.get") as request:
            from slcli.utils import make_web_request

            make_web_request("GET", "/api/v1/resource", timeout=timeout)
        assert request.call_args.kwargs["timeout"] == timeout
