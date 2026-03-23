def test_request_id_is_generated_when_missing(client) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.headers.get("X-Request-ID")
    assert response.headers.get("X-Client-ID") == "unknown"


def test_request_id_and_client_id_are_propagated(client) -> None:
    response = client.get(
        "/health",
        headers={"X-Request-ID": "req-123", "X-Client-ID": "streamlit-debugger"},
    )
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "req-123"
    assert response.headers["X-Client-ID"] == "streamlit-debugger"
