"""Unit tests for slcli.platform module."""

import json
import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests as req_module

from slcli.platform import (
    PLATFORM_FEATURES,
    PLATFORM_SLE,
    PLATFORM_SLS,
    PLATFORM_UNKNOWN,
    PLATFORM_UNREACHABLE,
    SERVICE_CHECKS,
    SLS_PLATFORM_PROBE_PATH,
    _get_cached_service_status,
    check_service_status,
    clear_platform_cache,
    get_file_query_capability,
    get_platform,
    get_platform_info,
    get_system_query_capability,
    has_feature,
    require_feature,
    check_web_server_auth,
)


@pytest.fixture(autouse=True)
def clear_cache(tmp_path: Any, monkeypatch: Any) -> None:
    """Clear platform caches and isolate persisted config before each test."""
    clear_platform_cache()
    monkeypatch.setenv("SLCLI_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.delenv("SLCLI_SERVICE_PROBE_CACHE_TTL_SECONDS", raising=False)


def _make_mock_response(status_code: int) -> MagicMock:
    """Helper to create a mock requests response."""
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = {"v1": {}, "version": "1"}
    return resp


class TestCheckServiceStatus:
    """Tests for check_service_status function."""

    def _mock_requests(self, responses: dict[str, Any]) -> tuple[MagicMock, MagicMock]:
        """Create mock get/post that return status codes based on URL substring.

        responses maps a URL substring to either a status_code int or an exception.
        """
        mock_get = MagicMock()
        mock_post = MagicMock()

        def side_effect_get(url: str, **kwargs: Any) -> MagicMock:
            for pattern, result in responses.items():
                if pattern in url:
                    if isinstance(result, Exception):
                        raise result
                    if isinstance(result, MagicMock):
                        return result
                    return _make_mock_response(result)
            if SLS_PLATFORM_PROBE_PATH in url:
                return _make_mock_response(404)
            return _make_mock_response(200)

        def side_effect_post(url: str, **kwargs: Any) -> MagicMock:
            for pattern, result in responses.items():
                if pattern in url:
                    if isinstance(result, Exception):
                        raise result
                    return _make_mock_response(result)
            return _make_mock_response(200)

        mock_get.side_effect = side_effect_get
        mock_post.side_effect = side_effect_post
        return mock_get, mock_post

    def test_all_services_ok_sle(self) -> None:
        """Test all services returning 200 on an SLE server."""
        mock_get, mock_post = self._mock_requests(
            {
                "/niauth/": 200,
                "/nitestmonitor/": 200,
                "/niapm/": 200,
                "/nisysmgmt/": 200,
                "/nitag/": 200,
                "/nifile/": 200,
                "/nidataframe/": 200,
                "/ninotebook/": 200,
                "/nicomments/": 200,
                "/niroutine/v2/": 200,
                "/niapp/": 200,
                "/nidynamicformfields/": 200,
                "/niworkorder/": 200,
            }
        )
        with patch("slcli.platform.requests.get", mock_get), patch(
            "slcli.platform.requests.post", mock_post
        ):
            result = check_service_status("https://api.example.com", "valid-key", ssl_verify=True)

        assert result["server_reachable"] is True
        assert result["auth_valid"] is True
        assert result["platform"] == PLATFORM_SLE
        assert result["services"]["Auth"] == "ok"
        assert result["services"]["Comments"] == "ok"
        assert result["services"]["DataFrame"] == "ok"
        assert result["services"]["Routine v2"] == "ok"
        assert result["services"]["Test Monitor"] == "ok"
        assert result["services"]["Work Order"] == "ok"

    def test_bearer_auth_uses_authorization_header(self) -> None:
        """Service probes use a bearer header when PKCE supplies the credential."""
        with patch(
            "slcli.platform.send_request", return_value=_make_mock_response(200)
        ) as mock_send:
            result = check_service_status(
                "https://api.example.com", "access-token", "bearer", ssl_verify="ca.pem"
            )

        assert result["auth_valid"] is True
        for mock_request in mock_send.call_args_list:
            assert mock_request.kwargs["verify"] == "ca.pem"
            headers = mock_request.kwargs["headers"]
            assert headers["Authorization"] == "Bearer access-token"
            assert "x-ni-api-key" not in headers

    def test_capability_fallbacks_use_certificate_file(self) -> None:
        """Fallback query probes verify with the same certificate as the first probe."""
        with patch(
            "slcli.platform.send_request", return_value=_make_mock_response(404)
        ) as mock_send:
            get_file_query_capability("https://api.example.com", "key", ssl_verify="ca.pem")
            get_system_query_capability("https://api.example.com", "key", ssl_verify="ca.pem")

        assert [call.kwargs["verify"] for call in mock_send.call_args_list] == ["ca.pem"] * 5

    def test_cached_service_probe_uses_certificate_file(self) -> None:
        """Feature checks verify with the server's certificate file."""
        clear_platform_cache()
        with patch("slcli.platform.active_profile_ssl_verify", return_value="ca.pem"), patch(
            "slcli.platform.send_request", return_value=_make_mock_response(200)
        ) as mock_send:
            statuses = [
                _get_cached_service_status(name, "https://api.example.com", "key")
                for name, method, _path in SERVICE_CHECKS
                if method == "POST"
            ]
        clear_platform_cache()

        assert set(statuses) == {"ok"}
        assert {call.kwargs["verify"] for call in mock_send.call_args_list} == {"ca.pem"}

    def test_web_server_auth_probes_identity_route_with_bearer(self) -> None:
        """PKCE validation targets the Web Server identity route."""
        response = _make_mock_response(200)
        with patch("slcli.platform.send_request", return_value=response) as mock_send:
            result = check_web_server_auth(
                "https://web.example.com", "access-token", auth_scheme="bearer", ssl_verify="ca.pem"
            )

        assert result["server_reachable"] is True
        assert result["auth_valid"] is True
        assert result["services"] == {"Web Server": "ok"}
        assert mock_send.call_args.args[1] == "https://web.example.com/niauth/v1/auth"
        assert mock_send.call_args.kwargs["verify"] == "ca.pem"
        assert mock_send.call_args.kwargs["headers"]["Authorization"] == "Bearer access-token"
        assert "x-ni-api-key" not in mock_send.call_args.kwargs["headers"]

    def test_web_server_auth_reports_unauthorized_bearer(self) -> None:
        """A rejected bearer token is distinguishable from an unreachable Web Server."""
        with patch("slcli.platform.requests.get", return_value=_make_mock_response(401)):
            result = check_web_server_auth("https://web.example.com", "bad-token", ssl_verify=True)

        assert result["server_reachable"] is True
        assert result["auth_valid"] is False
        assert result["services"] == {"Web Server": "unauthorized"}

    def test_web_server_auth_reports_certificate_error(self) -> None:
        """TLS failures expose certificate metadata for the trust flow."""
        certificate = MagicMock()
        certificate.to_dict.return_value = {
            "origin": "https://web.example.com:443",
            "fingerprint": "A" * 64,
        }
        with patch(
            "slcli.platform.requests.get",
            side_effect=req_module.exceptions.SSLError("untrusted certificate"),
        ), patch("slcli.ssl_trust.inspect_server_certificate", return_value=certificate):
            result = check_web_server_auth(
                "https://web.example.com", "access-token", ssl_verify=True
            )

        assert result["server_reachable"] is False
        assert result["auth_valid"] is None
        assert result["certificate_error"] is True
        assert result["certificate"] == certificate.to_dict.return_value
        assert result["services"] == {"Web Server": "certificate_error"}

    def test_all_services_ok_sls(self) -> None:
        """Test SLS detected when workorder returns 404."""
        mock_get, mock_post = self._mock_requests(
            {
                "/niauth/": 200,
                "/nitestmonitor/": 200,
                "/niapm/": 200,
                "/nisysmgmt/": 200,
                "/nitag/": 200,
                "/nifile/": 200,
                "/nidataframe/": 404,
                "/ninotebook/": 404,
                "/nicomments/": 404,
                "/niroutine/v2/": 404,
                "/niapp/": 200,
                "/nidynamicformfields/": 404,
                "/niworkorder/": 404,
                SLS_PLATFORM_PROBE_PATH: 200,
            }
        )
        with patch("slcli.platform.requests.get", mock_get), patch(
            "slcli.platform.requests.post", mock_post
        ):
            result = check_service_status("https://my-server.local", "valid-key", ssl_verify=True)

        assert result["server_reachable"] is True
        assert result["auth_valid"] is True
        assert result["platform"] == PLATFORM_SLS
        assert result["services"]["Comments"] == "not_found"
        assert result["services"]["DataFrame"] == "not_found"
        assert result["services"]["Routine v2"] == "not_found"
        assert result["services"]["Work Order"] == "not_found"

    def test_missing_sls_probe_returns_unknown(self) -> None:
        """Test that missing SLE services do not prove the server is SLS."""
        mock_get, mock_post = self._mock_requests(
            {
                "/niauth/": 200,
                "/nitestmonitor/": 200,
                "/niapm/": 200,
                "/nisysmgmt/": 200,
                "/nitag/": 200,
                "/nifile/": 200,
                "/nidataframe/": 404,
                "/ninotebook/": 404,
                "/nicomments/": 404,
                "/niroutine/v2/": 404,
                "/niapp/": 200,
                "/nidynamicformfields/": 404,
                "/niworkorder/": 404,
            }
        )
        with patch("slcli.platform.requests.get", mock_get), patch(
            "slcli.platform.requests.post", mock_post
        ):
            result = check_service_status("https://my-server.local", "valid-key", ssl_verify=True)

        assert result["server_reachable"] is True
        assert result["platform"] == PLATFORM_UNKNOWN

    def test_malformed_sls_probe_payload_returns_unknown(self) -> None:
        """Test that malformed SLS probe JSON does not identify SLS."""
        response = _make_mock_response(200)
        response.json.side_effect = ValueError("invalid JSON")
        mock_get, mock_post = self._mock_requests(
            {
                "/nidataframe/": 404,
                "/ninotebook/": 404,
                "/nicomments/": 404,
                "/niroutine/v2/": 404,
                "/nidynamicformfields/": 404,
                "/niworkorder/": 404,
                SLS_PLATFORM_PROBE_PATH: response,
            }
        )
        with patch("slcli.platform.requests.get", mock_get), patch(
            "slcli.platform.requests.post", mock_post
        ):
            result = check_service_status("https://my-server.local", "valid-key", ssl_verify=True)

        assert result["platform"] == PLATFORM_UNKNOWN

    def test_nonmatching_sls_probe_payload_returns_unknown(self) -> None:
        """Test that unrelated SLS probe JSON does not identify SLS."""
        response = _make_mock_response(200)
        response.json.return_value = {"status": "ok"}
        mock_get, mock_post = self._mock_requests(
            {
                "/nidataframe/": 404,
                "/ninotebook/": 404,
                "/nicomments/": 404,
                "/niroutine/v2/": 404,
                "/nidynamicformfields/": 404,
                "/niworkorder/": 404,
                SLS_PLATFORM_PROBE_PATH: response,
            }
        )
        with patch("slcli.platform.requests.get", mock_get), patch(
            "slcli.platform.requests.post", mock_post
        ):
            result = check_service_status("https://my-server.local", "valid-key", ssl_verify=True)

        assert result["platform"] == PLATFORM_UNKNOWN

    def test_sls_probe_does_not_validate_api_key(self) -> None:
        """Test that the unauthenticated SLS probe does not affect auth status."""
        mock_get, mock_post = self._mock_requests(
            {
                "/niauth/": 401,
                "/nitestmonitor/": 401,
                "/niapm/": 401,
                "/nisysmgmt/": 401,
                "/nitag/": 401,
                "/nifile/": 401,
                "/nidataframe/": 401,
                "/ninotebook/": 401,
                "/nicomments/": 401,
                "/niroutine/v2/": 401,
                "/niapp/": 401,
                "/nidynamicformfields/": 401,
                "/niworkorder/": 401,
                SLS_PLATFORM_PROBE_PATH: 200,
            }
        )
        with patch("slcli.platform.requests.get", mock_get), patch(
            "slcli.platform.requests.post", mock_post
        ):
            result = check_service_status("https://my-server.local", "bad-key", ssl_verify=True)

        assert result["server_reachable"] is True
        assert result["auth_valid"] is False
        assert result["platform"] == PLATFORM_SLS

    def test_all_services_unauthorized(self) -> None:
        """Test invalid API key — all services return 401."""
        mock_get, mock_post = self._mock_requests(
            {
                "/niauth/": 401,
                "/nitestmonitor/": 401,
                "/niapm/": 401,
                "/nisysmgmt/": 401,
                "/nitag/": 401,
                "/nifile/": 401,
                "/nidataframe/": 401,
                "/ninotebook/": 401,
                "/nicomments/": 401,
                "/niroutine/v2/": 401,
                "/niapp/": 401,
                "/nidynamicformfields/": 401,
                "/niworkorder/": 401,
            }
        )
        with patch("slcli.platform.requests.get", mock_get), patch(
            "slcli.platform.requests.post", mock_post
        ):
            result = check_service_status("https://api.example.com", "bad-key", ssl_verify=True)

        assert result["server_reachable"] is True
        assert result["auth_valid"] is False
        assert result["platform"] == PLATFORM_SLE
        assert result["services"]["Auth"] == "unauthorized"
        assert result["services"]["Comments"] == "unauthorized"
        assert result["services"]["Test Monitor"] == "unauthorized"

    def test_partial_unauthorized(self) -> None:
        """Test when some services accept the key but others don't."""
        mock_get, mock_post = self._mock_requests(
            {
                "/niauth/": 200,
                "/nitestmonitor/": 403,
                "/niapm/": 200,
                "/nisysmgmt/": 200,
                "/nitag/": 200,
                "/nifile/": 200,
                "/nidataframe/": 404,
                "/ninotebook/": 200,
                "/nicomments/": 404,
                "/niroutine/v2/": 401,
                "/niapp/": 200,
                "/nidynamicformfields/": 200,
                "/niworkorder/": 200,
            }
        )
        with patch("slcli.platform.requests.get", mock_get), patch(
            "slcli.platform.requests.post", mock_post
        ):
            result = check_service_status("https://api.example.com", "partial-key", ssl_verify=True)

        assert result["server_reachable"] is True
        assert result["auth_valid"] is True
        assert result["services"]["Auth"] == "ok"
        assert result["services"]["Test Monitor"] == "unauthorized"

    def test_all_services_unreachable(self) -> None:
        """Test completely unreachable server."""
        conn_err = req_module.ConnectionError("Connection refused")
        mock_get, mock_post = self._mock_requests(
            {
                "/niauth/": conn_err,
                "/nitestmonitor/": conn_err,
                "/niapm/": conn_err,
                "/nisysmgmt/": conn_err,
                "/nitag/": conn_err,
                "/nifile/": conn_err,
                "/nidataframe/": conn_err,
                "/ninotebook/": conn_err,
                "/nicomments/": conn_err,
                "/niroutine/v2/": conn_err,
                "/niapp/": conn_err,
                "/nidynamicformfields/": conn_err,
                "/niworkorder/": conn_err,
                SLS_PLATFORM_PROBE_PATH: conn_err,
            }
        )
        with patch("slcli.platform.requests.get", mock_get), patch(
            "slcli.platform.requests.post", mock_post
        ):
            result = check_service_status("https://offline.example.com", "any-key", ssl_verify=True)

        assert result["server_reachable"] is False
        assert result["auth_valid"] is None
        assert result["platform"] == PLATFORM_UNREACHABLE

    def test_certificate_error_includes_leaf_certificate_details(self, monkeypatch: Any) -> None:
        """TLS verification failures should expose details for explicit trust approval."""
        from slcli.ssl_trust import ServerCertificate

        certificate = ServerCertificate(
            origin="https://example.com:443",
            pem=b"pem",
            fingerprint="C" * 64,
            subject="subject",
            issuer="subject",
            sans=["example.com"],
            not_before="before",
            not_after="after",
            self_signed=True,
        )
        error = req_module.exceptions.SSLError("certificate verify failed")
        monkeypatch.setattr(
            "slcli.platform.requests.get", side_effect := MagicMock(side_effect=error)
        )
        monkeypatch.setattr("slcli.platform.requests.post", side_effect)
        monkeypatch.setattr("slcli.ssl_trust.inspect_server_certificate", lambda _url: certificate)

        result = check_service_status("https://example.com", "key", ssl_verify=True)

        assert result["server_reachable"] is False
        assert result["certificate_error"] is True
        assert result["certificate"]["fingerprint"] == "C" * 64

    def test_infer_sle_when_any_sle_only_service_is_available(self) -> None:
        """Test that a reachable SLE-only service is enough to infer SLE."""
        mock_get, mock_post = self._mock_requests(
            {
                "/niauth/": 200,
                "/nitestmonitor/": 200,
                "/niapm/": 200,
                "/nisysmgmt/": 200,
                "/nitag/": 200,
                "/nifile/": 200,
                "/nidataframe/": 404,
                "/ninotebook/": 200,
                "/nicomments/": 404,
                "/niroutine/v2/": 404,
                "/niapp/": 200,
                "/nidynamicformfields/": 401,
                "/niworkorder/": 401,
            }
        )
        with patch("slcli.platform.requests.get", mock_get), patch(
            "slcli.platform.requests.post", mock_post
        ):
            result = check_service_status("https://my-server.example.com", "key", ssl_verify=True)

        assert result["server_reachable"] is True
        assert result["platform"] == PLATFORM_SLE

    def test_inconclusive_sle_only_probes_return_unknown(self) -> None:
        """Test that mixed inconclusive SLE-only probes do not guess a platform."""
        mock_get, mock_post = self._mock_requests(
            {
                "/niauth/": 200,
                "/nitestmonitor/": 200,
                "/niapm/": 200,
                "/nisysmgmt/": 200,
                "/nitag/": 200,
                "/nifile/": 200,
                "/nidataframe/": 404,
                "/ninotebook/": 404,
                "/nicomments/": 404,
                "/niroutine/v2/": 404,
                "/niapp/": 200,
                "/nidynamicformfields/": "bad gateway",
                "/niworkorder/": 401,
            }
        )

        # Map the synthetic error token to an HTTP 502 response.
        def side_effect_post(url: str, **kwargs: Any) -> MagicMock:
            if "/nidynamicformfields/" in url:
                return _make_mock_response(502)
            for pattern, result in {
                "/niauth/": 200,
                "/nitestmonitor/": 200,
                "/niapm/": 200,
                "/nisysmgmt/": 200,
                "/nitag/": 200,
                "/nifile/": 200,
                "/nidataframe/": 404,
                "/ninotebook/": 404,
                "/niapp/": 200,
                "/niworkorder/": 401,
            }.items():
                if pattern in url:
                    return _make_mock_response(result)
            return _make_mock_response(200)

        def side_effect_get(url: str, **kwargs: Any) -> MagicMock:
            if SLS_PLATFORM_PROBE_PATH in url:
                return _make_mock_response(404)
            for pattern, result in {
                "/niauth/": 200,
                "/nitestmonitor/": 200,
                "/nitag/": 200,
                "/nicomments/": 404,
                "/niroutine/v2/": 404,
                "/nidynamicformfields/": 502,
            }.items():
                if pattern in url:
                    return _make_mock_response(result)
            return _make_mock_response(200)

        mock_get.side_effect = side_effect_get
        mock_post.side_effect = side_effect_post

        with patch("slcli.platform.requests.get", mock_get), patch(
            "slcli.platform.requests.post", mock_post
        ):
            result = check_service_status("https://my-lab.example.com", "key", ssl_verify=True)

        assert result["server_reachable"] is True
        assert result["platform"] == PLATFORM_UNKNOWN

    def test_reports_file_query_fallback_capability(self) -> None:
        """Test file service health includes query-files-linq fallback details."""
        mock_get, mock_post = self._mock_requests(
            {
                "/niauth/": 200,
                "/nitestmonitor/": 200,
                "/niapm/": 200,
                "/nisysmgmt/": 200,
                "/nitag/": 404,
                "/nifile/": 404,
                "/nidataframe/": 404,
                "/ninotebook/": 404,
                "/niapp/": 404,
                "/nidynamicformfields/": 404,
                "/niworkorder/": 404,
            }
        )
        with patch("slcli.platform.requests.get", mock_get), patch(
            "slcli.platform.requests.post", mock_post
        ), patch(
            "slcli.platform.get_file_query_capability",
            return_value={
                "status": "fallback",
                "file_query_endpoint": "query-files-linq",
                "elasticsearch_available": False,
            },
        ):
            result = check_service_status("https://my-server.local", "valid-key", ssl_verify=True)

        assert result["services"]["File"] == "fallback"
        assert result["file_query_endpoint"] == "query-files-linq"
        assert result["elasticsearch_available"] is False

    def test_file_query_fallback_counts_as_authorized(self) -> None:
        """Test an authenticated file fallback prevents a false auth failure."""
        mock_get, mock_post = self._mock_requests(
            {
                "/niauth/": 401,
                "/nitestmonitor/": 404,
                "/niapm/": 401,
                "/nisysmgmt/": 404,
                "/nitag/": 404,
                "/nifile/": 401,
                "/nidataframe/": 404,
                "/ninotebook/": 404,
                "/nicomments/": 404,
                "/niroutine/v2/": 404,
                "/niapp/": 404,
                "/nidynamicformfields/": 404,
                "/niworkorder/": 404,
                SLS_PLATFORM_PROBE_PATH: 200,
            }
        )
        with patch("slcli.platform.requests.get", mock_get), patch(
            "slcli.platform.requests.post", mock_post
        ), patch(
            "slcli.platform.get_file_query_capability",
            return_value={
                "status": "fallback",
                "file_query_endpoint": "query-files-linq",
                "elasticsearch_available": False,
            },
        ), patch(
            "slcli.platform.get_system_query_capability",
            return_value={
                "status": "not_found",
                "system_query_endpoint": None,
                "materialized_search_available": False,
            },
        ):
            result = check_service_status("https://my-server.local", "valid-key", ssl_verify=True)

        assert result["auth_valid"] is True
        assert result["platform"] == PLATFORM_SLS

    def test_initial_authorized_probe_survives_capability_failure(self) -> None:
        """Test capability failures do not erase an earlier authorized probe."""
        mock_get, mock_post = self._mock_requests(
            {
                "/niauth/": 404,
                "/nitestmonitor/": 404,
                "/niapm/": 404,
                "/nisysmgmt/": 200,
                "/nitag/": 404,
                "/nifile/": 404,
                "/nidataframe/": 404,
                "/ninotebook/": 404,
                "/nicomments/": 404,
                "/niroutine/v2/": 404,
                "/niapp/": 404,
                "/nidynamicformfields/": 404,
                "/niworkorder/": 404,
                SLS_PLATFORM_PROBE_PATH: 200,
            }
        )
        not_found_file = {
            "status": "not_found",
            "file_query_endpoint": None,
            "elasticsearch_available": False,
        }
        not_found_system = {
            "status": "not_found",
            "system_query_endpoint": None,
            "materialized_search_available": False,
        }
        with patch("slcli.platform.requests.get", mock_get), patch(
            "slcli.platform.requests.post", mock_post
        ), patch("slcli.platform.get_file_query_capability", return_value=not_found_file), patch(
            "slcli.platform.get_system_query_capability", return_value=not_found_system
        ):
            result = check_service_status("https://my-server.local", "valid-key", ssl_verify=True)

        assert result["auth_valid"] is True
        assert result["platform"] == PLATFORM_SLS

    def test_reports_sls_query_files_capability(self) -> None:
        """Test file service health reports query-files for SLS servers."""
        mock_get, mock_post = self._mock_requests(
            {
                "/niauth/": 200,
                "/nitestmonitor/": 200,
                "/niapm/": 200,
                "/nisysmgmt/": 200,
                "/nitag/": 404,
                "/nifile/": 404,
                "/nidataframe/": 404,
                "/ninotebook/": 404,
                "/niapp/": 404,
                "/nidynamicformfields/": 404,
                "/niworkorder/": 404,
            }
        )
        with patch("slcli.platform.requests.get", mock_get), patch(
            "slcli.platform.requests.post", mock_post
        ), patch(
            "slcli.platform.get_file_query_capability",
            return_value={
                "status": "ok",
                "file_query_endpoint": "query-files",
                "elasticsearch_available": False,
            },
        ):
            result = check_service_status("https://my-server.local", "valid-key", ssl_verify=True)

        assert result["services"]["File"] == "ok"
        assert result["file_query_endpoint"] == "query-files"
        assert result["elasticsearch_available"] is False

    def test_reports_materialized_system_search_capability(self) -> None:
        """Test systems health reports search-systems when the materialized endpoint exists."""
        mock_get, mock_post = self._mock_requests(
            {
                "/niauth/": 200,
                "/nitestmonitor/": 200,
                "/niapm/": 200,
                "/nisysmgmt/": 200,
                "/nitag/": 404,
                "/nifile/": 404,
                "/nidataframe/": 404,
                "/ninotebook/": 404,
                "/niapp/": 404,
                "/nidynamicformfields/": 404,
                "/niworkorder/": 404,
            }
        )
        with patch("slcli.platform.requests.get", mock_get), patch(
            "slcli.platform.requests.post", mock_post
        ), patch(
            "slcli.platform.get_file_query_capability",
            return_value={
                "status": "ok",
                "file_query_endpoint": "search-files",
                "elasticsearch_available": True,
            },
        ), patch(
            "slcli.platform.get_system_query_capability",
            return_value={
                "status": "ok",
                "system_query_endpoint": "search-systems",
                "materialized_search_available": True,
            },
        ):
            result = check_service_status("https://api.example.com", "valid-key", ssl_verify=True)

        assert result["services"]["Systems"] == "ok"
        assert result["system_query_endpoint"] == "search-systems"
        assert result["materialized_search_available"] is True


class TestGetPlatform:
    """Tests for get_platform function."""

    def test_get_platform_ignores_legacy_environment_variables(self, monkeypatch: Any) -> None:
        """Legacy platform and URL variables cannot suppress the stored platform."""
        from slcli.profiles import Profile

        monkeypatch.delenv("SLCLI_PLATFORM", raising=False)
        monkeypatch.delenv("SLCLI_API_URL", raising=False)
        monkeypatch.setenv("SYSTEMLINK_PLATFORM", "SLS")
        monkeypatch.setenv("SYSTEMLINK_API_URL", "https://legacy.example.com")
        monkeypatch.setattr(
            "slcli.profiles.get_active_profile",
            lambda: Profile(name="saved", server="https://api.example.com", platform="SLE"),
        )

        assert get_platform() == PLATFORM_SLE

    def test_get_platform_from_env_sle(self) -> None:
        """Test getting SLE platform from the explicit platform environment variable."""
        with patch.dict("os.environ", {"SLCLI_PLATFORM": "SLE"}):
            assert get_platform() == PLATFORM_SLE

    def test_get_platform_from_env_sls(self) -> None:
        """Test getting SLS platform from the explicit platform environment variable."""
        with patch.dict("os.environ", {"SLCLI_PLATFORM": "SLS"}):
            assert get_platform() == PLATFORM_SLS

    def test_get_platform_from_active_profile(self) -> None:
        """Test getting platform from the active profile."""
        from slcli.profiles import Profile

        profile = Profile(
            name="default",
            server="https://example.invalid",
            platform="sle",
        )

        with patch.dict("os.environ", {"SLCLI_PLATFORM": ""}), patch(
            "slcli.profiles.get_active_profile", return_value=profile
        ):
            result = get_platform()

        assert result == PLATFORM_SLE

    def test_get_platform_from_env_is_case_insensitive(self) -> None:
        """Test getting platform from the environment regardless of casing."""
        with patch.dict("os.environ", {"SLCLI_PLATFORM": "sle"}):
            assert get_platform() == PLATFORM_SLE

    def test_get_platform_unknown_when_not_configured(self) -> None:
        """Test that UNKNOWN is returned when no platform is configured."""
        with patch.dict("os.environ", {"SLCLI_PLATFORM": ""}), patch(
            "slcli.profiles.get_active_profile", return_value=None
        ):
            result = get_platform()

            assert result == PLATFORM_UNKNOWN

    def test_get_platform_unknown_when_platform_not_in_config(self) -> None:
        """Test that UNKNOWN is returned when the active profile has no platform."""
        with patch.dict("os.environ", {"SLCLI_PLATFORM": ""}), patch(
            "slcli.profiles.get_active_profile", return_value=None
        ):
            result = get_platform()

            assert result == PLATFORM_UNKNOWN

    def test_get_platform_unknown_when_only_api_url_env_is_set(self) -> None:
        """Test that API URL alone does not trigger hostname-based platform guessing."""
        with patch.dict(
            "os.environ",
            {
                "SLCLI_API_URL": "https://demo-api.lifecyclesolutions.ni.com",
                "SLCLI_PLATFORM": "",
            },
        ):
            result = get_platform()

            assert result == PLATFORM_UNKNOWN


class TestHasFeature:
    """Tests for has_feature function."""

    def test_has_feature_sle_dff_available(self) -> None:
        """Test that DFF is available on SLE."""
        with patch.dict("os.environ", {"SLCLI_PLATFORM": "SLE"}):
            result = has_feature("dynamic_form_fields")

            assert result is True

    def test_has_feature_sls_dff_not_available(self) -> None:
        """Test that DFF is not available on SLS."""
        with patch.dict("os.environ", {"SLCLI_PLATFORM": "SLS"}):
            result = has_feature("dynamic_form_fields")

            assert result is False

    def test_has_feature_unknown_platform_returns_true(self) -> None:
        """Test that features are allowed when platform is unknown (graceful degradation)."""
        with patch.dict("os.environ", {"SLCLI_PLATFORM": ""}), patch(
            "slcli.profiles.get_active_profile", return_value=None
        ):
            result = has_feature("dynamic_form_fields")

            assert result is True

    def test_has_feature_unknown_feature_returns_true(self) -> None:
        """Test that unknown features default to available."""
        with patch.dict("os.environ", {"SLCLI_PLATFORM": "SLE"}):
            result = has_feature("unknown_feature")

            assert result is True

    def test_has_feature_templates_uses_workorder_service_probe(self) -> None:
        """Test templates/workflows follow the Work Order service capability."""
        with patch.dict("os.environ", {"SLCLI_PLATFORM": "SLS"}), patch(
            "slcli.platform._get_service_status", return_value="ok"
        ):
            assert has_feature("templates") is True
            assert has_feature("workflows") is True

    def test_pkce_service_probe_context_uses_web_url(self, tmp_path: Any, monkeypatch: Any) -> None:
        """Test PKCE health probes use the Web UI route root."""
        from slcli.platform import _get_current_api_context
        from slcli.utils import ResolvedAuth

        monkeypatch.delenv("SLCLI_API_KEY", raising=False)
        monkeypatch.delenv("SYSTEMLINK_API_KEY", raising=False)
        config_file = tmp_path / "config.json"
        config_file.write_text(
            json.dumps(
                {
                    "current-profile": "pkce",
                    "profiles": {
                        "pkce": {
                            "server": "https://api.example.com",
                            "web-url": "https://web.example.com",
                            "auth-mode": "pkce",
                        }
                    },
                }
            )
        )
        monkeypatch.setattr(
            "slcli.utils.get_auth_resolution",
            lambda emit_error=False: ResolvedAuth("access-token", "profile:pkce:pkce", "bearer"),
        )

        assert _get_current_api_context() == (
            "pkce",
            "https://web.example.com",
            "access-token",
            "bearer",
        )

    def test_has_feature_workorder_not_found_overrides_sle_platform(self) -> None:
        """Test Work Order-backed features are disabled when the service is missing."""
        with patch.dict("os.environ", {"SLCLI_PLATFORM": "SLE"}), patch(
            "slcli.platform._get_service_status", return_value="not_found"
        ):
            assert has_feature("workorder_service") is False
            assert has_feature("templates") is False
            assert has_feature("workflows") is False

    def test_has_feature_uses_persisted_service_probe_cache(
        self, tmp_path: Any, monkeypatch: Any
    ) -> None:
        """Test service-backed features reuse a fresh persisted probe snapshot."""
        from slcli.profiles import save_service_probe_cache_entry

        config_file = tmp_path / "config.json"
        config_file.write_text(
            json.dumps(
                {
                    "current-profile": "sls",
                    "profiles": {
                        "sls": {
                            "server": "https://my-server.local",
                            "api-key": "test-key",
                            "platform": "SLS",
                        }
                    },
                }
            )
        )

        save_service_probe_cache_entry(
            "cache-key",
            {
                "server": "https://my-server.local",
                "cached_at": time.time(),
                "status": {
                    "platform": PLATFORM_SLS,
                    "services": {"Work Order": "ok"},
                },
            },
        )

        with patch(
            "slcli.platform._build_service_probe_cache_key", return_value="cache-key"
        ), patch("slcli.platform.check_service_status") as mock_check:
            assert has_feature("templates") is True
            mock_check.assert_not_called()

    def test_has_feature_refreshes_stale_service_probe_cache(
        self, tmp_path: Any, monkeypatch: Any
    ) -> None:
        """Test stale persisted probe snapshots are refreshed before feature checks."""
        from slcli.profiles import save_service_probe_cache_entry

        config_file = tmp_path / "config.json"
        config_file.write_text(
            json.dumps(
                {
                    "current-profile": "sls",
                    "profiles": {
                        "sls": {
                            "server": "https://my-server.local",
                            "api-key": "test-key",
                            "platform": "SLS",
                        }
                    },
                }
            )
        )

        save_service_probe_cache_entry(
            "cache-key",
            {
                "server": "https://my-server.local",
                "cached_at": 0.0,
                "status": {
                    "platform": PLATFORM_SLS,
                    "services": {"Work Order": "not_found"},
                },
            },
        )
        monkeypatch.setenv("SLCLI_SERVICE_PROBE_CACHE_TTL_SECONDS", "60")

        with patch(
            "slcli.platform._build_service_probe_cache_key", return_value="cache-key"
        ), patch(
            "slcli.platform.check_service_status",
            return_value={
                "platform": PLATFORM_SLS,
                "server_reachable": True,
                "auth_valid": True,
                "services": {"Work Order": "ok"},
            },
        ) as mock_check:
            assert has_feature("templates") is True
            mock_check.assert_called_once()


class TestRequireFeature:
    """Tests for require_feature function."""

    def test_require_feature_available_does_not_exit(self) -> None:
        """Test that require_feature does not exit when feature is available."""
        with patch.dict("os.environ", {"SLCLI_PLATFORM": "SLE"}):
            # Should not raise
            require_feature("dynamic_form_fields")

    def test_require_feature_not_available_exits(self) -> None:
        """Test that require_feature exits when feature is not available."""
        with patch.dict("os.environ", {"SLCLI_PLATFORM": "SLS"}):
            with pytest.raises(SystemExit) as exc_info:
                require_feature("dynamic_form_fields")

            assert exc_info.value.code == 2  # INVALID_INPUT

    def test_require_feature_templates_reports_workorder_requirement(self, capsys: Any) -> None:
        """Test Work Order-backed features mention the service-specific requirement."""
        with patch.dict("os.environ", {"SLCLI_PLATFORM": "SLS"}), patch(
            "slcli.platform._get_service_status", return_value="not_found"
        ):
            with pytest.raises(SystemExit) as exc_info:
                require_feature("templates")

            assert exc_info.value.code == 2

        captured = capsys.readouterr()
        assert "Test Plan Templates" in captured.err
        assert "requires the Work Order service" in captured.err


class TestGetPlatformInfo:
    """Tests for get_platform_info function."""

    @pytest.mark.parametrize("auth_mode", ["api-key", "pkce"])
    @pytest.mark.parametrize("env_override", [False, True])
    def test_skip_health_does_not_resolve_credentials(
        self, monkeypatch: Any, auth_mode: str, env_override: bool
    ) -> None:
        """Metadata-only info cannot unlock a store or refresh an expired PKCE token."""
        from slcli.profiles import Profile

        profile = Profile(
            name="team:os",
            server="https://example.com",
            auth_mode=auth_mode,
            credential_store="os",
        )
        monkeypatch.delenv("SLCLI_API_KEY", raising=False)
        monkeypatch.delenv("SYSTEMLINK_API_KEY", raising=False)
        if env_override:
            monkeypatch.setenv("SLCLI_API_KEY", "env-key")
        monkeypatch.setattr("slcli.profiles.get_active_profile", lambda: profile)
        resolve = MagicMock(side_effect=AssertionError("credential read"))
        monkeypatch.setattr("slcli.utils.get_api_key_resolution", resolve)
        health = MagicMock(side_effect=AssertionError("network health check"))
        monkeypatch.setattr("slcli.platform._get_service_status_snapshot", health)

        result = get_platform_info(skip_health=True)

        suffix = "os:pkce" if auth_mode == "pkce" else "os"
        expected_source = "env:SLCLI_API_KEY" if env_override else f"profile:team%3Aos:{suffix}"
        assert result["api_key_source"] == expected_source
        assert result["logged_in"] is True
        assert result["auth_valid"] is None
        resolve.assert_not_called()
        health.assert_not_called()

    def test_get_platform_info_sle(self) -> None:
        """Test getting platform info for SLE with service details."""
        from slcli.profiles import Profile
        from slcli.utils import ResolvedConfigValue

        profile = Profile(
            name="test",
            server="https://demo-api.lifecyclesolutions.ni.com",
            api_key="test-key",
            web_url="https://demo.lifecyclesolutions.ni.com",
            platform="SLE",
        )
        mock_status = {
            "server_reachable": True,
            "auth_valid": True,
            "services": {"Auth": "ok", "Test Monitor": "ok", "Work Order": "ok"},
            "platform": PLATFORM_SLE,
        }

        with patch("slcli.profiles.get_active_profile") as mock_profile, patch(
            "slcli.utils.get_base_url_resolution"
        ) as mock_base_url, patch("slcli.utils.get_web_url_resolution") as mock_web_url, patch(
            "slcli.utils.get_api_key_resolution"
        ) as mock_api_key, patch(
            "slcli.platform.check_service_status", return_value=mock_status
        ):
            mock_profile.return_value = profile
            mock_base_url.return_value = ResolvedConfigValue(
                "https://demo-api.lifecyclesolutions.ni.com", "profile:test"
            )
            mock_web_url.return_value = ResolvedConfigValue(
                "https://demo.lifecyclesolutions.ni.com", "profile:test"
            )
            mock_api_key.return_value = ResolvedConfigValue("test-key", "profile:test")

            result = get_platform_info()

            assert result["platform"] == "SLE"
            assert result["platform_display"] == "SystemLink Enterprise"
            assert result["logged_in"] is True
            assert result["server_reachable"] is True
            assert result["auth_valid"] is True
            assert result["api_url_source"] == "profile:test"
            assert result["api_key_source"] == "profile:test"
            assert result["services"]["Auth"] == "ok"
            assert "features" not in result

    def test_get_platform_info_reports_env_override_sources(self) -> None:
        """Platform info should include env-based source metadata for auth debugging."""
        from slcli.profiles import Profile
        from slcli.utils import ResolvedConfigValue

        profile = Profile(
            name="test",
            server="https://test.example.com",
            api_key="profile-key",
            web_url="https://web.example.com",
            platform="SLE",
        )
        mock_status = {
            "server_reachable": True,
            "auth_valid": True,
            "services": {"Auth": "ok"},
            "platform": PLATFORM_SLE,
        }

        with patch("slcli.profiles.get_active_profile", return_value=profile), patch(
            "slcli.utils.get_base_url_resolution",
            return_value=ResolvedConfigValue("https://test.example.com", "profile:test"),
        ), patch(
            "slcli.utils.get_web_url_resolution",
            return_value=ResolvedConfigValue("https://web.example.com", "profile:test"),
        ), patch(
            "slcli.utils.get_api_key_resolution",
            return_value=ResolvedConfigValue("env-key", "env:SLCLI_API_KEY"),
        ), patch(
            "slcli.platform.check_service_status", return_value=mock_status
        ):
            result = get_platform_info()

        assert result["api_key_source"] == "env:SLCLI_API_KEY"
        assert result["env_overrides"] == ["API Key"]

    def test_get_platform_info_sls(self) -> None:
        """Test getting platform info for SLS."""
        from slcli.profiles import Profile
        from slcli.utils import ResolvedConfigValue

        profile = Profile(
            name="test",
            server="https://my-server.local",
            api_key="test-key",
            web_url="https://my-server.local",
            platform="SLS",
        )
        mock_status = {
            "server_reachable": True,
            "auth_valid": True,
            "services": {
                "Auth": "ok",
                "Test Monitor": "ok",
                "File": "ok",
                "Work Order": "not_found",
            },
            "file_query_endpoint": "query-files",
            "elasticsearch_available": False,
            "system_query_endpoint": "query-systems",
            "materialized_search_available": False,
            "platform": PLATFORM_SLS,
        }

        with patch("slcli.profiles.get_active_profile") as mock_profile, patch(
            "slcli.utils.get_base_url_resolution"
        ) as mock_base_url, patch("slcli.utils.get_web_url_resolution") as mock_web_url, patch(
            "slcli.utils.get_api_key_resolution"
        ) as mock_api_key, patch(
            "slcli.platform.check_service_status", return_value=mock_status
        ):
            mock_profile.return_value = profile
            mock_base_url.return_value = ResolvedConfigValue(
                "https://my-server.local", "profile:test"
            )
            mock_web_url.return_value = ResolvedConfigValue(
                "https://my-server.local", "profile:test"
            )
            mock_api_key.return_value = ResolvedConfigValue("test-key", "profile:test")

            result = get_platform_info()

            assert result["platform"] == "SLS"
            assert result["platform_display"] == "SystemLink Server"
            assert result["logged_in"] is True
            assert result["server_reachable"] is True
            assert result["file_query_endpoint"] == "query-files"
            assert result["system_query_endpoint"] == "query-systems"
            assert "features" not in result

    def test_get_platform_info_file_query_fallback(self) -> None:
        """Test get_platform_info reports query-files-linq when search-files is unavailable."""
        from slcli.profiles import Profile
        from slcli.utils import ResolvedConfigValue

        profile = Profile(
            name="test",
            server="https://my-server.local",
            api_key="test-key",
            web_url="https://my-server.local",
            platform="SLS",
        )
        mock_status = {
            "server_reachable": True,
            "auth_valid": True,
            "services": {
                "Auth": "ok",
                "Test Monitor": "ok",
                "File": "fallback",
                "Work Order": "not_found",
            },
            "file_query_endpoint": "query-files-linq",
            "elasticsearch_available": False,
            "platform": PLATFORM_SLS,
        }

        with patch("slcli.profiles.get_active_profile") as mock_profile, patch(
            "slcli.utils.get_base_url_resolution"
        ) as mock_base_url, patch("slcli.utils.get_web_url_resolution") as mock_web_url, patch(
            "slcli.utils.get_api_key_resolution"
        ) as mock_api_key, patch(
            "slcli.platform.check_service_status", return_value=mock_status
        ):
            mock_profile.return_value = profile
            mock_base_url.return_value = ResolvedConfigValue(
                "https://my-server.local", "profile:test"
            )
            mock_web_url.return_value = ResolvedConfigValue(
                "https://my-server.local", "profile:test"
            )
            mock_api_key.return_value = ResolvedConfigValue("test-key", "profile:test")

            result = get_platform_info()

            assert result["services"]["File"] == "fallback"
            assert result["file_query_endpoint"] == "query-files-linq"
            assert result["elasticsearch_available"] is False

    def test_get_platform_info_not_logged_in(self) -> None:
        """Test getting platform info when not logged in."""
        with patch("slcli.profiles.get_active_profile") as mock_profile, patch(
            "slcli.utils.get_base_url_resolution"
        ) as mock_base_url, patch("slcli.utils.get_web_url_resolution") as mock_web_url, patch(
            "slcli.utils.get_api_key_resolution"
        ) as mock_api_key:
            mock_profile.return_value = None
            mock_base_url.side_effect = Exception("Not configured")
            mock_web_url.side_effect = Exception("Not configured")
            mock_api_key.side_effect = Exception("Not configured")

            result = get_platform_info()

            assert result["logged_in"] is False
            assert result["server_reachable"] is None
            assert result["auth_valid"] is None
            assert result["platform"] == PLATFORM_UNKNOWN

    def test_get_platform_info_unreachable_server(self) -> None:
        """Test that platform shows unreachable when server cannot be contacted."""
        from slcli.profiles import Profile
        from slcli.utils import ResolvedConfigValue

        profile = Profile(
            name="test",
            server="https://my-server.local",
            api_key="test-key",
            web_url="https://my-server.local",
            platform="SLS",
        )
        mock_status = {
            "server_reachable": False,
            "auth_valid": None,
            "services": {"Auth": "unreachable", "Test Monitor": "unreachable"},
            "platform": PLATFORM_UNREACHABLE,
        }

        with patch("slcli.profiles.get_active_profile") as mock_profile, patch(
            "slcli.utils.get_base_url_resolution"
        ) as mock_base_url, patch("slcli.utils.get_web_url_resolution") as mock_web_url, patch(
            "slcli.utils.get_api_key_resolution"
        ) as mock_api_key, patch(
            "slcli.platform.check_service_status", return_value=mock_status
        ):
            mock_profile.return_value = profile
            mock_base_url.return_value = ResolvedConfigValue(
                "https://my-server.local", "profile:test"
            )
            mock_web_url.return_value = ResolvedConfigValue(
                "https://my-server.local", "profile:test"
            )
            mock_api_key.return_value = ResolvedConfigValue("test-key", "profile:test")

            result = get_platform_info()

            assert result["platform"] == PLATFORM_UNREACHABLE
            assert result["platform_display"] == "Unreachable (could not connect to server)"
            assert result["logged_in"] is True
            assert result["server_reachable"] is False
            assert result["auth_valid"] is None
            assert "features" not in result

    def test_bearer_snapshot_uses_web_server_probe(self) -> None:
        """Bearer health checks use the Web Server identity route."""
        from slcli.platform import _get_service_status_snapshot

        status = {
            "server_reachable": True,
            "auth_valid": True,
            "services": {"Web Server": "ok"},
            "platform": PLATFORM_UNKNOWN,
        }
        with patch(
            "slcli.platform._get_current_api_context",
            return_value=("pkce", "https://web.example.com", "access-token", "bearer"),
        ), patch("slcli.platform._save_service_status_snapshot"), patch(
            "slcli.platform.check_web_server_auth", return_value=status
        ) as mock_web_probe, patch(
            "slcli.platform.check_service_status"
        ) as mock_api_probe, patch(
            "slcli.platform.active_profile_ssl_verify", return_value="web.pem"
        ):
            result = _get_service_status_snapshot(force_refresh=True)

        assert result == status
        mock_web_probe.assert_called_once_with(
            "https://web.example.com", "access-token", "bearer", ssl_verify="web.pem"
        )
        mock_api_probe.assert_not_called()

    def test_service_snapshot_survives_cache_write_failure(self) -> None:
        """A failed optional cache write does not fail a live service probe."""
        from slcli.platform import _get_service_status_snapshot

        status = {"server_reachable": True, "services": {"Auth": "ok"}}
        with patch(
            "slcli.platform._get_current_api_context",
            return_value=("test", "https://example.com", "test-key", "api-key"),
        ), patch("slcli.platform.check_service_status", return_value=status), patch(
            "slcli.platform.active_profile_ssl_verify", return_value=True
        ), patch(
            "slcli.profiles.save_service_probe_cache_entry",
            side_effect=RuntimeError("Failed to save configuration: permission denied"),
        ):
            assert _get_service_status_snapshot(force_refresh=True) == status

    def test_get_platform_info_preserves_profile_platform_for_bearer_snapshot(self) -> None:
        """Bearer identity snapshots do not replace a known profile platform."""
        from slcli.profiles import Profile
        from slcli.utils import ResolvedConfigValue

        profile = Profile(
            name="test",
            server="https://api.example.com",
            web_url="https://web.example.com",
            platform=PLATFORM_SLE,
            auth_mode="pkce",
        )
        status = {
            "server_reachable": True,
            "auth_valid": True,
            "services": {"Web Server": "ok"},
            "platform": PLATFORM_UNKNOWN,
        }

        with patch("slcli.profiles.get_active_profile", return_value=profile), patch(
            "slcli.utils.get_base_url_resolution",
            return_value=ResolvedConfigValue("https://api.example.com", "profile:test"),
        ), patch(
            "slcli.utils.get_web_url_resolution",
            return_value=ResolvedConfigValue("https://web.example.com", "profile:test"),
        ), patch(
            "slcli.utils.get_api_key_resolution",
            return_value=ResolvedConfigValue("access-token", "profile:test:pkce"),
        ), patch(
            "slcli.platform._get_service_status_snapshot", return_value=status
        ):
            result = get_platform_info()

        assert result["platform"] == PLATFORM_SLE
        assert result["platform_display"] == "SystemLink Enterprise"

    def test_get_platform_info_unauthorized(self) -> None:
        """Test that auth_valid=False is reported when API key is unauthorized."""
        from slcli.profiles import Profile
        from slcli.utils import ResolvedConfigValue

        profile = Profile(
            name="test",
            server="https://api.example.com",
            api_key="bad-key",
            web_url="https://example.com",
            platform="SLE",
        )
        mock_status = {
            "server_reachable": True,
            "auth_valid": False,
            "services": {"Auth": "unauthorized", "Test Monitor": "unauthorized"},
            "platform": PLATFORM_SLE,
        }

        with patch("slcli.profiles.get_active_profile") as mock_profile, patch(
            "slcli.utils.get_base_url_resolution"
        ) as mock_base_url, patch("slcli.utils.get_web_url_resolution") as mock_web_url, patch(
            "slcli.utils.get_api_key_resolution"
        ) as mock_api_key, patch(
            "slcli.platform.check_service_status", return_value=mock_status
        ):
            mock_profile.return_value = profile
            mock_base_url.return_value = ResolvedConfigValue(
                "https://api.example.com", "profile:test"
            )
            mock_web_url.return_value = ResolvedConfigValue("https://example.com", "profile:test")
            mock_api_key.return_value = ResolvedConfigValue("bad-key", "profile:test")

            result = get_platform_info()

            assert result["auth_valid"] is False
            assert result["server_reachable"] is True
            assert result["services"]["Auth"] == "unauthorized"

    def test_get_platform_info_persists_service_probe_snapshot(self, tmp_path: Any) -> None:
        """Test info refreshes and persists the live service snapshot."""
        config_file = tmp_path / "config.json"
        config_file.write_text(
            json.dumps(
                {
                    "current-profile": "sls",
                    "profiles": {
                        "sls": {
                            "server": "https://my-server.local",
                            "api-key": "test-key",
                            "platform": "SLS",
                        }
                    },
                }
            )
        )

        mock_status = {
            "server_reachable": True,
            "auth_valid": True,
            "services": {"Auth": "ok", "Work Order": "not_found"},
            "platform": PLATFORM_SLS,
            "file_query_endpoint": "query-files",
            "elasticsearch_available": False,
            "system_query_endpoint": "query-systems",
            "materialized_search_available": False,
        }

        with patch("slcli.platform.check_service_status", return_value=mock_status):
            result = get_platform_info()

        assert result["platform"] == PLATFORM_SLS

        saved = json.loads(config_file.read_text())
        cache_entries = saved.get("service-probe-cache", {})
        assert len(cache_entries) == 1
        cached_entry = next(iter(cache_entries.values()))
        assert cached_entry["server"] == "https://my-server.local"
        assert cached_entry["status"]["services"]["Work Order"] == "not_found"


class TestPlatformFeatureMatrix:
    """Tests to validate the platform feature matrix."""

    def test_sle_has_all_cloud_features(self) -> None:
        """Test that SLE has all cloud-only features enabled."""
        sle_features = PLATFORM_FEATURES[PLATFORM_SLE]

        assert sle_features["dynamic_form_fields"] is True
        assert sle_features["function_execution"] is True
        assert sle_features["workorder_service"] is True
        assert sle_features["templates"] is True
        assert sle_features["workflows"] is True

    def test_sls_does_not_have_cloud_features(self) -> None:
        """Test that SLS does not have cloud-only features."""
        sls_features = PLATFORM_FEATURES[PLATFORM_SLS]

        assert sls_features["dynamic_form_fields"] is False
        assert sls_features["function_execution"] is False
        assert sls_features["workorder_service"] is False
        assert sls_features["templates"] is False
        assert sls_features["workflows"] is False
