"""API endpoint tests using FastAPI TestClient (worker disabled)."""

from __future__ import annotations

from app.main import create_app
from fastapi.testclient import TestClient


def make_client(settings):
    return TestClient(create_app(settings))


def test_health_config_and_no_secret_leak(settings):
    with make_client(settings) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        data = health.json()
        assert data["status"] == "ok"
        assert data["database"] == "ok"
        assert data["llm_configured"] is True
        assert data["worker_enabled"] is False
        assert data["auth_required"] is False

        config_resp = client.get("/api/config")
        assert config_resp.status_code == 200
        config = config_resp.json()
        assert config["llm"]["model"] == "scripted-test"
        assert "test-key" not in config_resp.text
        assert "allowed_domains" in config["safety"]


def test_task_crud_events_cancel_and_validation(settings):
    criteria = [{"type": "text_present", "value": "Done"}]
    with make_client(settings) as client:
        # Validation: empty objective
        assert client.post("/api/tasks", json={"objective": "   "}).status_code == 422
        # Invalid assertion
        bad = client.post(
            "/api/tasks",
            json={"objective": "test", "success_criteria": [{"type": "nope"}]},
        )
        assert bad.status_code == 422
        # Invalid config key
        bad_cfg = client.post(
            "/api/tasks",
            json={"objective": "test", "config": {"unknown_key": 5}},
        )
        assert bad_cfg.status_code == 422
        # Invalid start URL
        bad_url = client.post(
            "/api/tasks",
            json={"objective": "test", "start_url": "ftp://localhost/x"},
        )
        assert bad_url.status_code == 422

        created = client.post(
            "/api/tasks",
            json={
                "objective": "Do a thing",
                "start_url": "http://localhost:8100/",
                "success_criteria": criteria,
                "config": {"max_iterations": 3},
            },
        )
        assert created.status_code == 201
        task = created.json()
        task_id = task["id"]
        assert task["status"] == "CREATED"
        assert task["success_criteria"] == criteria
        assert task["config"]["max_iterations"] == 3

        listed = client.get("/api/tasks").json()
        assert listed["total"] >= 1
        assert any(item["id"] == task_id for item in listed["items"])
        filtered = client.get("/api/tasks", params={"status": "CREATED"}).json()
        assert any(item["id"] == task_id for item in filtered["items"])
        filtered_none = client.get("/api/tasks", params={"status": "COMPLETED"}).json()
        assert all(item["id"] != task_id for item in filtered_none["items"])

        events = client.get(f"/api/tasks/{task_id}/events").json()["items"]
        assert events and events[0]["type"] == "task_created" and events[0]["seq"] == 1

        detail = client.get(f"/api/tasks/{task_id}").json()
        assert detail["id"] == task_id
        assert detail["metrics"]["iterations"] == 0
        assert detail["approvals"] == []
        assert detail["pending_approval"] is None

        browser = client.get(f"/api/tasks/{task_id}/browser").json()
        assert browser["observation"] is None

        metrics = client.get("/api/metrics").json()
        assert metrics["total_tasks"] >= 1
        assert metrics["status_counts"]["CREATED"] >= 1

        cancelled = client.post(f"/api/tasks/{task_id}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "CANCELLED"
        assert cancelled.json()["completed_at"] is not None
        again = client.post(f"/api/tasks/{task_id}/cancel")
        assert again.status_code == 409

        missing = client.get("/api/tasks/task_missing")
        assert missing.status_code == 404


def test_approvals_and_benchmarks_endpoints(settings):
    with make_client(settings) as client:
        approvals = client.get("/api/approvals").json()["items"]
        assert approvals == []
        resolve_missing = client.post(
            "/api/approvals/appr_missing/resolve", json={"decision": "approve"}
        )
        assert resolve_missing.status_code == 404

        human_requests = client.get("/api/human-requests").json()["items"]
        assert human_requests == []
        missing_human = client.post(
            "/api/human-requests/hreq_missing/resolve", json={"guidance": "do something"}
        )
        assert missing_human.status_code == 404
        blank_guidance = client.post(
            "/api/human-requests/hreq_missing/resolve", json={"guidance": "   "}
        )
        assert blank_guidance.status_code == 422

        benchmarks = client.get("/api/benchmarks").json()["items"]
        assert len(benchmarks) == 17
        assert all(item["start_url"].startswith(settings.fixture_base_url) for item in benchmarks)

        invalid_run = client.post(
            "/api/benchmarks/run", json={"benchmark_ids": ["not_a_benchmark"]}
        )
        assert invalid_run.status_code == 422

        runs = client.get("/api/benchmarks/runs").json()["items"]
        assert runs == []
        missing_run = client.get("/api/benchmarks/runs/bench_missing")
        assert missing_run.status_code == 404


def test_optional_api_auth_and_security_headers(settings):
    settings.api_auth_token = "test-secret-token"
    with make_client(settings) as client:
        # Health stays public and advertises auth requirement
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["auth_required"] is True
        headers = {k.lower(): v for k, v in health.headers.items()}
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY"
        assert headers["referrer-policy"] == "no-referrer"
        assert "permissions-policy" in headers
        assert "default-src 'self'" in headers["content-security-policy"]

        # Protected endpoints reject missing/wrong tokens
        assert client.get("/api/config").status_code == 401
        assert client.get("/api/tasks").status_code == 401
        wrong = client.get("/api/config", headers={"Authorization": "Bearer wrong"})
        assert wrong.status_code == 401
        assert wrong.headers.get("www-authenticate") == "Bearer"

        # Accepted via Bearer header, X-API-Key header, or query fallback (SSE support)
        assert client.get(
            "/api/config", headers={"Authorization": "Bearer test-secret-token"}
        ).status_code == 200
        assert client.get(
            "/api/tasks", headers={"X-API-Key": "test-secret-token"}
        ).status_code == 200
        assert client.get("/api/config?api_key=test-secret-token").status_code == 200

        created = client.post(
            "/api/tasks",
            headers={"Authorization": "Bearer test-secret-token"},
            json={"objective": "Authenticated task"},
        )
        assert created.status_code == 201


def test_artifact_traversal_blocked(settings):
    settings.artifacts_path.mkdir(parents=True, exist_ok=True)
    task_dir = settings.artifacts_path / "task_x"
    task_dir.mkdir(exist_ok=True)
    (task_dir / "iter_001.png").write_bytes(b"fake-png")
    with make_client(settings) as client:
        ok = client.get("/api/tasks/task_x/artifacts/iter_001.png")
        assert ok.status_code == 200
        assert ok.content == b"fake-png"
        traversal = client.get("/api/tasks/task_x/artifacts/..%2F..%2Fetc%2Fpasswd")
        assert traversal.status_code == 404
        sibling = settings.artifacts_path / "task_x_evil"
        sibling.mkdir(exist_ok=True)
        (sibling / "iter_001.png").write_bytes(b"other-task")
        sibling_attempt = client.get("/api/tasks/task_x/artifacts/..%2Ftask_x_evil%2Fiter_001.png")
        assert sibling_attempt.status_code == 404
        missing = client.get("/api/tasks/task_x/artifacts/nope.png")
        assert missing.status_code == 404
