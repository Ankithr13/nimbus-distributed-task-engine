import argparse
import hmac
import logging
import os
import socket
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from uuid import uuid4

from .domain import MAX_BODY, canonical, invalid_request, too_large
from .emulator import Settings, bootstrap, make_engine
from .engine import emit
from .http_api import error_response, handle
from .storage import INFRA_ERRORS


def make_server(engine, host, port, tokens):
    principals = {token.encode("utf-8"): user for token, user in tokens.items()}

    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, format, *args):
            pass

        def _route(self):
            request_id = str(uuid4())
            scheme, sep, value = self.headers.get("Authorization", "").partition(" ")
            principal = None
            if sep and scheme.lower() == "bearer":
                presented = value.encode("utf-8")
                for token, subject in principals.items():
                    if hmac.compare_digest(token, presented):
                        principal = ("nimbus-local", subject)
                        break
            declared = self.headers.get("Content-Length", "0")
            valid_length = declared.isascii() and declared.isdecimal() and len(declared) <= 10
            oversized = self.command == "POST" and valid_length and int(declared) > MAX_BODY
            if self.command == "POST" and not valid_length:
                result = error_response(invalid_request("Invalid Content-Length."), request_id)
            elif oversized:
                result = error_response(too_large(), request_id)
            else:
                body = self.rfile.read(int(declared)) if self.command == "POST" else b""
                target = urlsplit(self.path)
                result = handle(engine, self.command, target.path,
                                {key.lower(): val for key, val in self.headers.items()}, body, principal, request_id,
                                query=target.query)
            status, headers, payload = result
            encoded = canonical(payload)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(encoded)))
            try:
                self.end_headers()
                self.wfile.write(encoded)
            except (BrokenPipeError, ConnectionResetError):
                # A browser can cancel an in-flight poll when navigating away.
                return
            if oversized:
                self._drain_oversized_body()

        def _drain_oversized_body(self):
            # Send the error before draining a bounded amount of in-flight data.
            # Closing a TCP socket with unread data can reset the response.
            remaining = MAX_BODY + 1
            try:
                self.connection.shutdown(socket.SHUT_WR)
                self.connection.settimeout(0.5)
                stop = time.monotonic() + 0.5
                while remaining and time.monotonic() < stop:
                    chunk = self.rfile.read1(min(remaining, 16 * 1024))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except OSError:
                pass

        do_GET = _route
        do_POST = _route

    return ThreadingHTTPServer((host, port), Handler)


def main():
    parser = argparse.ArgumentParser(description="Run one Nimbus component against local Moto.")
    parser.add_argument("role", choices=["bootstrap", "api", "dispatcher", "worker"])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        settings = Settings.from_env()
        if args.role == "bootstrap":
            bootstrap(settings)
            emit("local_resources_ready", prefix=settings.prefix)
            return
        if args.role == "api":
            token = os.getenv("NIMBUS_LOCAL_TOKEN")
            if not token:
                raise ValueError("NIMBUS_LOCAL_TOKEN is required for the local API.")
            tokens = {token: "developer"}
            observer = os.getenv("NIMBUS_LOCAL_OBSERVER_TOKEN")
            if observer and observer != token:
                tokens[observer] = "observer"
        engine = make_engine(settings)
    except ValueError as exc:
        parser.error(str(exc))
    except INFRA_ERRORS:
        parser.error("Could not connect to local Moto or provisioned resources.")

    emit("component_started", role=args.role, workerId=engine.worker_id)
    if args.role == "api":
        with make_server(engine, args.host, args.port, tokens) as server:
            server.serve_forever()
        return
    while True:
        try:
            if args.role == "worker":
                engine.poll_once()
            else:
                engine.tick()
                time.sleep(1)
        except INFRA_ERRORS:
            emit("component_retry", role=args.role, workerId=engine.worker_id)
            time.sleep(1)


if __name__ == "__main__":
    main()
