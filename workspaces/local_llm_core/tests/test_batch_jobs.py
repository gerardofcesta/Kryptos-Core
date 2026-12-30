"""Overnight jobs: Batch Runner + Thermal/RAM Watchdog."""

from __future__ import annotations

import asyncio
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from workspaces.local_llm_core.app import create_app
from workspaces.local_llm_core.security import rotate_gateway_token
from workspaces.local_llm_core.services.batch_runner import (
    BatchJobRunner,
    ThermalRamWatchdog,
    WatchdogConfig,
    compute_safe_chunk_chars,
    split_text_into_chunks,
)

class TestBatchRunner(unittest.TestCase):
    """Batch jobs from start to finish."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_root = pathlib.Path(self._tmpdir.name)
        self._token_file = self.tmp_root / "LocalLLM" / "gateway.token"
        self._env_patch = mock.patch.dict(
            os.environ,
            {"LOCAL_LLM_GATEWAY_TOKEN_FILE": str(self._token_file)},
            clear=False,
        )
        self._env_patch.start()
        self.app = create_app()
        self.token = rotate_gateway_token()
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8787")

    def tearDown(self) -> None:
        self.client.close()
        self._env_patch.stop()
        self._tmpdir.cleanup()

    def _auth_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        hdrs = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }
        if extra:
            hdrs.update(extra)
        return hdrs

    # ------------------------------------------------------------------
    # Queued jobs, and the pause when the card is hot or memory is short
    # ------------------------------------------------------------------
    def test_batch_runner_chunking_checkpoint_pause_resume_and_watchdog(self) -> None:
        sizing = compute_safe_chunk_chars("local-fast")
        self.assertGreater(sizing["max_safe_ctx"], 0)
        chunks = split_text_into_chunks(
            "\n\n".join(f"Paragraph {i}: " + ("word " * 80) for i in range(6)),
            max_chunk_chars=600,
        )
        self.assertGreaterEqual(len(chunks), 4)
        for c in chunks:
            self.assertLessEqual(len(c), 600)

        # Test async BatchJobRunner with Pause/Resume + Thermal Watchdog pause/auto-resume
        async def _run_scenario() -> None:
            telemetry_state = {"temp": 68.0, "ram": 16.0}
            seen_chunks: list[int] = []

            async def fake_llm(model: str, messages: list[dict[str, str]], num_ctx: int) -> str:
                _ = (model, num_ctx)
                user_msg = messages[1]["content"]
                # Extract chunk index from "[Chunk N/M]"
                header = user_msg.splitlines()[0]
                idx = int(header.split("/")[0].split()[-1])
                seen_chunks.append(idx)
                if idx == 1:
                    # Simulate GPU spike after chunk 1 completes
                    telemetry_state["temp"] = 86.0
                await asyncio.sleep(0.02)
                return f"DONE:{idx}"

            wd = ThermalRamWatchdog(
                config=WatchdogConfig(
                    enabled=True,
                    max_gpu_temp_c=82.0,
                    cooldown_gpu_temp_c=74.0,
                    min_free_ram_gb=6.0,
                    resume_free_ram_gb=7.5,
                    poll_interval_sec=0.03,
                ),
                telemetry_fn=lambda: (
                    {"tempC": telemetry_state["temp"]},
                    {"freeGb": telemetry_state["ram"]},
                ),
            )
            runner = BatchJobRunner(
                checkpoint_dir=self.tmp_root / "batch_cp",
                watchdog=wd,
                llm_fn=fake_llm,
            )

            code, created = await runner.create_and_start_job(
                {
                    "task_type": "translate_paragraphs",
                    "model": "local-fast",
                    "target_language": "Italian",
                    "items": ["Alpha text", "Beta text", "Gamma text", "Delta text"],
                    "persist_checkpoint": True,
                }
            )
            self.assertEqual(code, 200)
            job_id = created["job"]["job_id"]

            # Wait until Watchdog triggers paused_watchdog
            paused_by_wd = False
            for _ in range(40):
                _, snap = runner.get_job(job_id)
                if snap["job"]["status"] == "paused_watchdog":
                    paused_by_wd = True
                    break
                await asyncio.sleep(0.02)
            self.assertTrue(paused_by_wd, "Watchdog should auto-pause job when GPU >= 82°C")

            # Cool down GPU -> the job goes on and finishes
            telemetry_state["temp"] = 70.0
            completed = False
            for _ in range(60):
                _, snap = runner.get_job(job_id)
                if snap["job"]["status"] == "completed":
                    completed = True
                    break
                await asyncio.sleep(0.02)
            self.assertTrue(completed, "Watchdog should auto-resume job after cooldown")
            self.assertEqual(seen_chunks, [1, 2, 3, 4])

            # Verify disk checkpoint & exports (md, json, csv)
            cp_file = self.tmp_root / "batch_cp" / f"{job_id}.json"
            self.assertTrue(cp_file.is_file())
            for fmt in ("md", "json", "csv"):
                ec, content, _, _ = runner.export_job(job_id, fmt)
                self.assertEqual(ec, 200)
                self.assertIn("DONE:1", content)
                self.assertIn("DONE:4", content)

            # Test manual Pause / Resume skipping already completed chunks
            telemetry_state["temp"] = 65.0
            gate = asyncio.Event()
            manual_seen: list[int] = []

            async def gated_llm(model: str, messages: list[dict[str, str]], num_ctx: int) -> str:
                _ = (model, num_ctx)
                idx = int(messages[1]["content"].splitlines()[0].split("/")[0].split()[-1])
                manual_seen.append(idx)
                if idx == 1:
                    await gate.wait()
                await asyncio.sleep(0.01)
                return f"OK:{idx}"

            runner.set_llm_fn(gated_llm)
            _, c2 = await runner.create_and_start_job(
                {"task_type": "bulk_summarize", "items": ["One", "Two", "Three"]}
            )
            jid2 = c2["job"]["job_id"]
            await asyncio.sleep(0.02)
            p_code, p_res = runner.pause_job(jid2)
            self.assertEqual(p_code, 200)
            self.assertEqual(p_res["job"]["status"], "paused")
            gate.set()
            await asyncio.sleep(0.04)
            # Only chunk 1 ran before pause; chunks 2 & 3 stay pending
            self.assertEqual(manual_seen, [1])
            await runner.resume_job(jid2)
            for _ in range(40):
                _, s2 = runner.get_job(jid2)
                if s2["job"]["status"] == "completed":
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(manual_seen, [1, 2, 3])

        asyncio.run(_run_scenario())

    def test_batch_routes_via_fastapi(self) -> None:
        sizing_res = self.client.get("/api/batch/sizing?model=local-fast", headers=self._auth_headers())
        self.assertEqual(sizing_res.status_code, 200)
        self.assertIn("max_safe_ctx", sizing_res.json())

        wd_res = self.client.post(
            "/api/batch/watchdog",
            headers=self._auth_headers(),
            json={"max_gpu_temp_c": 80, "min_free_ram_gb": 8},
        )
        self.assertEqual(wd_res.status_code, 200)
        self.assertEqual(wd_res.json()["watchdog"]["thresholds"]["max_gpu_temp_c"], 80.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
