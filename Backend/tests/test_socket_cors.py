import unittest

import socketio
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.cors import ApiCORSMiddleware


class SocketCorsTest(unittest.TestCase):
    origin = "https://playrush.pages.dev"
    untrusted = "https://untrusted.example"
    polling = "/socket.io/?EIO=4&transport=polling"

    def setUp(self):
        app = FastAPI()
        app.add_middleware(
            ApiCORSMiddleware,
            allow_origins=[self.origin],
            allow_credentials=True,
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type"],
        )

        @app.get("/health")
        @app.get("/socket.io-other")
        def health():
            return {"status": "ok"}

        sio = socketio.AsyncServer(async_mode="asgi", cors_allowed_origins=[self.origin])
        app.mount("/socket.io", socketio.ASGIApp(sio))
        self.client = TestClient(app)

    def test_polling_sends_one_origin_and_one_credentials_header(self):
        with self.client as client:
            response = client.get(self.polling, headers={"Origin": self.origin})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.text.startswith("0"))
            self.assertEqual(response.headers.get_list("access-control-allow-origin"), [self.origin])
            self.assertEqual(response.headers.get_list("access-control-allow-credentials"), ["true"])

    def test_polling_preflight_is_handled_by_engineio(self):
        with self.client as client:
            response = client.options(self.polling, headers={
                "Origin": self.origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            })
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers.get_list("access-control-allow-origin"), [self.origin])

    def test_untrusted_origin_is_still_rejected_by_engineio(self):
        with self.client as client:
            response = client.get(self.polling, headers={"Origin": self.untrusted})
            self.assertEqual(response.status_code, 400)
            self.assertNotIn("access-control-allow-origin", response.headers)

    def test_api_and_similar_prefix_still_have_api_cors(self):
        with self.client as client:
            for url in ("/health", "/socket.io-other"):
                with self.subTest(url=url):
                    response = client.get(url, headers={"Origin": self.origin})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.headers.get_list("access-control-allow-origin"), [self.origin])
                    rejected = client.get(url, headers={"Origin": self.untrusted})
                    self.assertNotIn("access-control-allow-origin", rejected.headers)
