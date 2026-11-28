"""Tests for persisting keepalive state (autoKeepalive) and auto-resuming on startup."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path


def _fresh_home() -> str:
    os.environ.pop("CMCC_DATA_DIR", None)
    os.environ.pop("CMCC_WEBUI_TOKEN", None)
    home = tempfile.mkdtemp()
    os.environ["CMCC_ALIVE_HOME"] = os.path.join(home, ".cmcc-cloud-alive")
    os.makedirs(os.path.join(os.environ["CMCC_ALIVE_HOME"], "profiles"), exist_ok=True)
    import cmcc_cloud_alive.webui.common as _common

    _common._LEGACY_PROFILES_MIGRATED = False
    return os.environ["CMCC_ALIVE_HOME"]


def tearDownModule() -> None:
    import cmcc_cloud_alive.webui.common as _common

    _common._LEGACY_PROFILES_MIGRATED = False
    for k in (
        "CMCC_ALIVE_HOME",
        "CMCC_DATA_DIR",
        "CMCC_WEBUI_TOKEN",
        "CMCC_AUTO_RESUME_KEEPALIVE",
        "CMCC_AUTO_RESUME_DELAY_SEC",
        "CMCC_AUTO_RESUME_STAGGER_SEC",
    ):
        os.environ.pop(k, None)


class TestKeepaliveStatePersistence(unittest.TestCase):
    def setUp(self) -> None:
        self.data_dir = _fresh_home()
        os.environ["CMCC_AUTO_RESUME_KEEPALIVE"] = "1"
        os.environ["CMCC_AUTO_RESUME_DELAY_SEC"] = "0"
        os.environ["CMCC_AUTO_RESUME_STAGGER_SEC"] = "0"
        from starlette.testclient import TestClient
        import cmcc_cloud_alive.webui.app as appmod

        self.appmod = appmod
        self.TestClient = TestClient

    def test_start_and_stop_persist_autoKeepalive_flag(self) -> None:
        with self.TestClient(self.appmod.app, raise_server_exceptions=False) as c:
            c.post("/api/profiles", json={"displayName": "P1", "username": "u1"})
            c.post(
                "/api/profiles/P1/select-desktop",
                json={"userServiceId": "us-101", "protocol": "SCG"},
            )
            # Initially False
            p0 = c.get("/api/profiles/P1").json()["profile"]
            self.assertFalse(p0["autoKeepalive"])

            # Start continuous dry-run keepalive -> persisted True + config
            r = c.post(
                "/api/profiles/P1/jobs",
                json={"protocol": "SCG", "mode": "dry-run", "intervalMin": 10, "trafficSec": 90, "durationSec": 0},
            )
            self.assertEqual(r.status_code, 202, r.text)
            j1 = r.json()["job"]["jobId"]

            p1 = c.get("/api/profiles/P1").json()["profile"]
            self.assertTrue(p1["autoKeepalive"])
            self.assertEqual(p1["lastJobConfig"]["protocol"], "SCG")
            self.assertEqual(p1["lastJobConfig"]["intervalSec"], 600)
            self.assertEqual(p1["lastJobConfig"]["trafficSec"], 90)

            # Stop via profile endpoint -> persisted False
            rs = c.delete("/api/profiles/P1/jobs/current")
            self.assertEqual(rs.status_code, 200)
            p2 = c.get("/api/profiles/P1").json()["profile"]
            self.assertFalse(p2["autoKeepalive"])

            # Start again via /api/jobs, then stopping STALE j1 must keep autoKeepalive=True
            r2 = c.post(
                "/api/jobs",
                json={"profileId": "P1", "protocol": "ZTE", "mode": "dry-run", "durationSec": 0},
            )
            self.assertEqual(r2.status_code, 202, r2.text)
            j2 = r2.json()["job"]["jobId"]
            self.assertNotEqual(j1, j2)
            c.post(f"/api/jobs/{j1}/stop")
            self.assertTrue(c.get("/api/profiles/P1").json()["profile"]["autoKeepalive"])

            # Stopping active j2 via /api/jobs/{j2}/stop clears autoKeepalive=False
            rs2 = c.post(f"/api/jobs/{j2}/stop")
            self.assertEqual(rs2.status_code, 200)
            self.assertFalse(c.get("/api/profiles/P1").json()["profile"]["autoKeepalive"])

    def test_finite_job_does_not_enable_autoKeepalive(self) -> None:
        with self.TestClient(self.appmod.app, raise_server_exceptions=False) as c:
            c.post("/api/profiles", json={"displayName": "Finite", "username": "u2"})
            r = c.post(
                "/api/profiles/Finite/jobs",
                json={"protocol": "ZTE", "mode": "dry-run", "durationSec": 60},
            )
            self.assertEqual(r.status_code, 202)
            p = c.get("/api/profiles/Finite").json()["profile"]
            self.assertFalse(p["autoKeepalive"])
            c.delete("/api/profiles/Finite/jobs/current")

    def test_lifespan_resumes_only_previously_active_profiles(self) -> None:
        pdir = Path(self.data_dir, "profiles")
        # Active profile: autoKeepalive=True
        (pdir / "ActiveOne.json").write_text(
            json.dumps(
                {
                    "displayName": "ActiveOne",
                    "username": "u-active",
                    "userServiceId": "us-a",
                    "protocol": "SCG",
                    "autoKeepalive": True,
                    "lastJobConfig": {
                        "mode": "dry-run",
                        "protocol": "SCG",
                        "intervalSec": 480,
                        "trafficSec": 75,
                        "durationSec": 0,
                    },
                }
            ),
            encoding="utf-8",
        )
        # Manually stopped profile: autoKeepalive=False
        (pdir / "StoppedOne.json").write_text(
            json.dumps(
                {
                    "displayName": "StoppedOne",
                    "username": "u-stopped",
                    "userServiceId": "us-b",
                    "protocol": "ZTE",
                    "autoKeepalive": False,
                }
            ),
            encoding="utf-8",
        )
        # Never started profile: no autoKeepalive field
        (pdir / "IdleOne.json").write_text(
            json.dumps(
                {
                    "displayName": "IdleOne",
                    "username": "u-idle",
                    "userServiceId": "us-c",
                    "protocol": "ZTE",
                }
            ),
            encoding="utf-8",
        )

        with self.TestClient(self.appmod.app, raise_server_exceptions=False) as c:
            deadline = time.time() + 4.0
            active_status = "idle"
            while time.time() < deadline:
                active_status = c.get("/api/profiles/ActiveOne").json()["profile"]["jobStatus"]
                if active_status == "running":
                    break
                time.sleep(0.1)

            self.assertEqual(active_status, "running")
            self.assertEqual(c.get("/api/profiles/StoppedOne").json()["profile"]["jobStatus"], "idle")
            self.assertEqual(c.get("/api/profiles/IdleOne").json()["profile"]["jobStatus"], "idle")

            # Verify restored job parameters
            jid = c.get("/api/profiles/ActiveOne").json()["profile"]["jobId"]
            job = c.get(f"/api/jobs/{jid}").json()["job"]
            self.assertEqual(job["protocol"], "SCG")
            self.assertEqual(job["intervalSec"], 480)
            self.assertEqual(job["trafficSec"], 75)

            # Cleanup running fake job
            c.delete("/api/profiles/ActiveOne/jobs/current")


if __name__ == "__main__":
    unittest.main()

