"""Unit tests for ZTE keepalive ok=False reporting and short-delay round retry."""
from __future__ import annotations

import io
import os
import time
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest import mock


class TestKeepaliveTimeoutRetry(unittest.TestCase):
    def setUp(self) -> None:
        self._old_env = {
            k: os.environ.get(k)
            for k in ("CMCC_ROUND_MAX_RETRIES", "CMCC_ROUND_RETRY_DELAY_SEC")
        }

    def tearDown(self) -> None:
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_zte_keepalive_exception_sets_ok_false(self) -> None:
        from cmcc_cloud_alive import main as M
        from cmcc_cloud_alive import zte_route

        fake_material = SimpleNamespace(
            ok=True,
            connect_str="dummy-connect-str",
            edge_kind="IAG",
            zte_path="edge-sticky",
            error="",
            to_dict=lambda: {"ok": True, "stage": "zte-material-ok", "error": "", "nextStep": ""},
        )
        fake_firm = SimpleNamespace(raw={}, client_id="c1")
        args = SimpleNamespace(
            state=None,
            user_service_id="3374192",
            duration=10,
            json=False,
        )
        report = {"kind": "zte", "ok": False, "stage": "", "error": ""}

        with mock.patch.object(M.core, "load_state", return_value={}), \
             mock.patch.object(M.core, "merge_state", return_value=None), \
             mock.patch.object(zte_route.ZTEFirmAuth, "from_auth_dict", return_value=fake_firm), \
             mock.patch.object(zte_route, "run_material", return_value=fake_material), \
             mock.patch("cmcc_cloud_alive.zte_connect_params.decode_connect_params", return_value={}), \
             mock.patch("cmcc_cloud_alive.zte_connect_params.inner_from_connect_params", return_value={}), \
             mock.patch("cmcc_cloud_alive.zte_cag.build_cag_auth_blob", return_value=b"\x00" * 220), \
             mock.patch.object(zte_route, "run_zte_keepalive_session", side_effect=TimeoutError("timed out")), \
             mock.patch.object(M, "_emit_product_report"):
            out = M._run_zte_keepalive(args, {}, None, "vm-1", report, time.monotonic())

        self.assertFalse(out["ok"])
        self.assertEqual(out["stage"], "zte-keepalive-failed")
        self.assertIn("TimeoutError", out["error"])

    def test_simple_run_keepalive_retries_after_timeout_until_success(self) -> None:
        from cmcc_cloud_alive import main as M

        os.environ["CMCC_ROUND_MAX_RETRIES"] = "3"
        os.environ["CMCC_ROUND_RETRY_DELAY_SEC"] = "1"

        reports = [
            {"kind": "zte", "ok": False, "stage": "zte_sys_config", "duration": 30.1, "error": "timed out"},
            {"kind": "zte", "ok": True, "stage": "zte-keepalive-failed", "duration": 34.2, "error": "TimeoutError: timed out"},
            {"kind": "zte", "ok": True, "stage": "zte-keepalive-done", "duration": 9.1, "error": ""},
        ]
        call_count = {"n": 0}
        sleeps = []

        def fake_forced(target, state_path, proto, traffic_s):
            idx = call_count["n"]
            call_count["n"] += 1
            return reports[idx]

        buf = io.StringIO()
        with mock.patch.object(M, "_simple_ensure_token", return_value=True), \
             mock.patch.object(M, "_simple_cloud_status_with_force_retry", return_value={"status": "RUNNING"}), \
             mock.patch.object(M.cloud, "is_running", return_value=True), \
             mock.patch.object(M.desktop_keepalive, "disconnect_time", return_value={}), \
             mock.patch.object(M, "_simple_forced_keepalive", side_effect=fake_forced), \
             mock.patch.object(M, "_simple_status_tick"), \
             mock.patch.object(M.time, "sleep", side_effect=lambda s: sleeps.append(s)), \
             redirect_stdout(buf):
            M._simple_run_keepalive(
                state_path=None,
                target="3374192",
                protocol="ZTE",
                interval_minutes=5,
                traffic_seconds=60,
                mode="1",
            )

        out = buf.getvalue()
        self.assertEqual(call_count["n"], 3)
        self.assertEqual(sleeps, [1, 2])
        self.assertIn("第 1/3 次重试", out)
        self.assertIn("第 2/3 次重试", out)
        self.assertIn("保活完成（第2次重试成功）", out)
        self.assertIn("单次保活任务已完成", out)

    def test_simple_run_keepalive_reports_failure_when_all_retries_exhausted(self) -> None:
        from cmcc_cloud_alive import main as M

        os.environ["CMCC_ROUND_MAX_RETRIES"] = "2"
        os.environ["CMCC_ROUND_RETRY_DELAY_SEC"] = "1"

        fail_report = {"kind": "zte", "ok": False, "stage": "zte-keepalive-failed", "duration": 30.0, "error": "TimeoutError: timed out"}
        calls = {"n": 0}
        sleeps = []

        def fake_forced(*_a, **_kw):
            calls["n"] += 1
            return dict(fail_report)

        buf = io.StringIO()
        with mock.patch.object(M, "_simple_ensure_token", return_value=True), \
             mock.patch.object(M, "_simple_cloud_status_with_force_retry", return_value={"status": "RUNNING"}), \
             mock.patch.object(M.cloud, "is_running", return_value=True), \
             mock.patch.object(M.desktop_keepalive, "disconnect_time", return_value={}), \
             mock.patch.object(M, "_simple_forced_keepalive", side_effect=fake_forced), \
             mock.patch.object(M, "_simple_status_tick"), \
             mock.patch.object(M.time, "sleep", side_effect=lambda s: sleeps.append(s)), \
             redirect_stdout(buf):
            M._simple_run_keepalive(
                state_path=None,
                target="3374276",
                protocol="ZTE",
                interval_minutes=5,
                traffic_seconds=60,
                mode="1",
            )

        out = buf.getvalue()
        self.assertEqual(calls["n"], 3)  # 1 initial + 2 retries
        self.assertEqual(sleeps, [1, 2])
        self.assertIn("保活失败（已重试2次）", out)
        self.assertIn("单次保活任务失败", out)


if __name__ == "__main__":
    unittest.main()
