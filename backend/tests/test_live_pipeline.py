import asyncio
import base64
import json
import tempfile
import threading
import unittest
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from starlette.requests import Request

from backend import main


def request_with_body(content_type: str, body: bytes) -> Request:
    sent = False

    async def receive() -> dict:
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/test",
        "raw_path": b"/test",
        "query_string": b"",
        "headers": [(b"content-type", content_type.encode("ascii"))],
        "server": ("test", 80),
        "client": ("test", 1234),
    }
    return Request(scope, receive)


class LivePipelineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.session_id = str(uuid.uuid4())
        self.directory = Path(self.temp_dir.name) / self.session_id
        self.directory.mkdir()
        self.session = main.LiveSession(
            id=self.session_id,
            directory=self.directory,
            started_at=datetime.now(timezone.utc).isoformat(),
        )
        main.sessions[self.session_id] = self.session

    async def asyncTearDown(self) -> None:
        main.sessions.pop(self.session_id, None)
        if self.session.worker and not self.session.worker.done():
            self.session.worker.cancel()
            await asyncio.gather(self.session.worker, return_exceptions=True)
        self.temp_dir.cleanup()

    async def test_recording_chunks_are_ordered_and_persisted(self) -> None:
        first = await main.upload_recording_chunk(
            self.session_id,
            0,
            request_with_body("application/octet-stream", b"first"),
        )
        second = await main.upload_recording_chunk(
            self.session_id,
            1,
            request_with_body("application/octet-stream", b"second"),
        )

        self.assertTrue(first["saved"])
        self.assertTrue(second["saved"])
        self.assertEqual((self.directory / "recording.webm").read_bytes(), b"firstsecond")

        with self.assertRaises(main.HTTPException) as error:
            await main.upload_recording_chunk(
                self.session_id,
                3,
                request_with_body("application/octet-stream", b"out-of-order"),
            )
        self.assertEqual(error.exception.status_code, 409)

    async def test_mp4_chunks_are_saved_with_mp4_extension(self) -> None:
        self.session.mime_type = "video/mp4"

        result = await main.upload_recording_chunk(
            self.session_id,
            0,
            request_with_body("application/octet-stream", b"mp4-data"),
        )

        self.assertTrue(result["saved"])
        self.assertEqual((self.directory / "recording.mp4").read_bytes(), b"mp4-data")
        self.assertFalse((self.directory / "recording.webm").exists())

    async def test_agent_readiness_checks_configured_local_model(self) -> None:
        with (
            mock.patch.object(main, "LOCAL_MODEL", "test-vision-model"),
            mock.patch.object(main, "_local_model_request", return_value="OK") as request,
        ):
            result = await main.check_agent()

        self.assertTrue(result["ready"])
        self.assertEqual(result["processing_mode"], "local-only")
        self.assertEqual(result["model"], "test-vision-model")
        request.assert_called_once_with("Reply with exactly: OK")

    async def test_agent_readiness_reports_missing_local_model(self) -> None:
        with mock.patch.object(main, "LOCAL_MODEL", ""):
            with self.assertRaises(main.HTTPException) as error:
                await main.check_agent()

        self.assertEqual(error.exception.status_code, 503)
        self.assertIn("No local model", error.exception.detail)

    async def test_non_loopback_model_endpoint_is_rejected(self) -> None:
        with mock.patch.object(main, "LOCAL_MODEL", "test-model"), mock.patch.object(
            main,
            "LOCAL_MODEL_URL",
            "https://example.com/api/chat",
        ):
            with self.assertRaises(RuntimeError) as error:
                main._local_model_request("test")

        self.assertIn("loopback", str(error.exception))

    async def test_local_model_request_uses_loopback_ollama_schema(self) -> None:
        class OllamaHandler(BaseHTTPRequestHandler):
            payload = None

            def do_POST(self):
                length = int(self.headers["Content-Length"])
                OllamaHandler.payload = json.loads(self.rfile.read(length))
                response = json.dumps({"message": {"content": "OK"}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

            def log_message(self, _format, *_args):
                return None

        image = b"synthetic-image"
        server = ThreadingHTTPServer(("127.0.0.1", 0), OllamaHandler)
        server_thread = threading.Thread(target=server.serve_forever)
        server_thread.start()
        try:
            with (
                mock.patch.object(main, "LOCAL_MODEL", "test-vision-model"),
                mock.patch.object(
                    main,
                    "LOCAL_MODEL_URL",
                    f"http://127.0.0.1:{server.server_port}/api/chat",
                ),
            ):
                result = main._local_model_request("Describe this synthetic frame.", image, "System rules.", True)
        finally:
            server.shutdown()
            server.server_close()
            server_thread.join()

        self.assertEqual(result, "OK")
        body = OllamaHandler.payload
        self.assertEqual(body["model"], "test-vision-model")
        self.assertEqual(body["messages"][0]["role"], "system")
        self.assertEqual(body["messages"][1]["images"], [base64.b64encode(image).decode("ascii")])
        self.assertEqual(body["format"], "json")

    async def test_duplicate_frames_are_skipped_and_flagged_evidence_is_saved(self) -> None:
        _, encoded = cv2.imencode(".jpg", np.full((80, 120, 3), 90, dtype=np.uint8))
        frame = encoded.tobytes()
        self.session.worker = asyncio.create_task(main._analysis_worker(self.session))
        with mock.patch.object(
            main,
            "_local_model_request",
            return_value=json.dumps({"needs_review": True, "observation": "A visible object needs confirmation."}),
        ):
            queued = await main.submit_frame(
                self.session_id,
                "2026-12-04T00:00:00+00:00",
                request_with_body("image/jpeg", frame),
                media_time_seconds=123.456,
            )
            duplicate = await main.submit_frame(
                self.session_id,
                "2026-12-04T00:00:02+00:00",
                request_with_body("image/jpeg", frame),
            )
            await main.stop_live_session(self.session_id)

        self.assertTrue(queued["queued"])
        self.assertEqual(duplicate["reason"], "duplicate_frame")
        self.assertEqual(len(self.session.events), 1)
        self.assertEqual(self.session.events[0]["time"], "00:02:03")
        self.assertEqual(self.session.events[0]["mediaTimeSeconds"], 123.456)
        evidence = self.directory / "evidence" / f"{self.session.events[0]['id']}.jpg"
        self.assertEqual(evidence.read_bytes(), frame)
        self.assertEqual(self.session.events[0]["status"], "pending")
        self.assertTrue((self.directory / "events.jsonl").exists())

        reviewed = await main.review_live_event(
            self.session_id,
            self.session.events[0]["id"],
            main.ReviewRequest(status="verified", detail="Clinician-confirmed observation."),
        )
        self.assertEqual(reviewed["event"]["status"], "verified")

        with mock.patch.object(main, "DATA_DIR", Path(self.temp_dir.name)):
            await main.restore_saved_sessions()
        restored = main.sessions[self.session_id]
        self.assertEqual(restored.events[0]["status"], "verified")
        self.assertEqual(restored.events[0]["detail"], "Clinician-confirmed observation.")
        self.assertTrue(evidence.exists())


if __name__ == "__main__":
    unittest.main()
