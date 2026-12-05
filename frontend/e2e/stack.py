"""Start an isolated local API, dispatcher, worker and Moto server for browser tests."""
import logging
import os
import time
from threading import Thread
from uuid import uuid4

from botocore.exceptions import EndpointConnectionError
from moto.server import ThreadedMotoServer

from nimbus.domain import profile_csv, sha
from nimbus.emulator import Settings, bootstrap, make_engine
from nimbus.local import make_server


def main():
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    emulator = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    emulator.start()
    address, port = emulator.get_host_and_port()
    settings = Settings(f"http://{address}:{port}", prefix=f"nimbus-browser-{uuid4().hex[:10]}",
                        visibility=10, work_lease=4, dispatch_lease=3, deadline=90)
    bootstrap(settings)
    api = make_engine(settings)
    dispatcher = make_engine(settings)
    retried = set()

    def processor(data, operation, column):
        digest = sha(data)
        if b"browser-retry" in data and digest not in retried:
            retried.add(digest)
            raise EndpointConnectionError(endpoint_url="http://127.0.0.1")
        return profile_csv(data, operation, column)

    worker = make_engine(settings, processor=processor)

    def dispatch_forever():
        while True:
            dispatcher.tick()
            time.sleep(0.6)

    def work_forever():
        while True:
            worker.poll_once()

    Thread(target=dispatch_forever, daemon=True).start()
    Thread(target=work_forever, daemon=True).start()
    token = os.environ["NIMBUS_E2E_TOKEN"]
    port = int(os.environ.get("NIMBUS_E2E_API_PORT", "18765"))
    try:
        with make_server(api, "127.0.0.1", port, {token: "browser"}) as server:
            server.serve_forever()
    finally:
        emulator.stop()


if __name__ == "__main__":
    main()
