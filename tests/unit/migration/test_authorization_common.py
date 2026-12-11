from typing import Any, Dict

import requests


class _Response:
    def __init__(self, payload: Dict[str, Any]) -> None:
        self._payload = payload

    def json(self) -> Dict[str, Any]:
        return self._payload

    def raise_for_status(self) -> None:
        pass


class _BadJson(_Response):
    def json(self) -> Dict[str, Any]:
        raise ValueError("invalid JSON")


class _Session:
    def __init__(
        self,
        source_auth_response_payload: Dict[str, Any] | None = None,
        destination_auth_response_payload: Dict[str, Any] | None = None,
        source_failure: str | None = None,
        destination_failure: str | None = None,
        workspaces: list | None = None,
    ) -> None:
        self._source_auth_query_payload = (
            source_auth_response_payload
            if source_auth_response_payload is not None
            else {"policies": []}
        )
        self._destination_auth_query_payload = (
            destination_auth_response_payload
            if destination_auth_response_payload is not None
            else {"policies": []}
        )
        self._workspaces = workspaces or []
        self._failure = source_failure
        self._destination_failure = destination_failure

    def get(self, url: str, **kwargs: Any) -> _Response:
        if url.endswith("/niauth/v1/auth"):
            if url.startswith("https://source"):
                failure = self._failure
                payload = self._source_auth_query_payload
            else:
                failure = self._destination_failure
                payload = self._destination_auth_query_payload

            if failure is None:
                return _Response(payload)
            if failure == "http":
                response = requests.Response()
                response.status_code = 403
                raise requests.HTTPError(response=response)
            if failure == "network":
                raise requests.ConnectionError()
            if failure == "malformed":
                return _Response({})
            if failure == "invalid-json":
                return _BadJson({})
        if url.endswith("/niuser/v1/workspaces"):
            return _Response({"workspaces": self._workspaces})
        raise ValueError(f"Unhandled URL: {url}")
