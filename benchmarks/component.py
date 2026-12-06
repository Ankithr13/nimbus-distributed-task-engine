"""Launch stock local adapters with benchmark timestamps, without changing processing."""
import logging
import signal
import sys


def main():
    if sys.argv[1] == "moto":
        from moto.server import ThreadedMotoServer

        logging.getLogger("werkzeug").setLevel(logging.ERROR)
        server = ThreadedMotoServer(ip_address="127.0.0.1", port=int(sys.argv[2]), verbose=False)
        server.start()
        signal.pause()
    else:
        from nimbus.local import main as local_main

        logging.basicConfig(level=logging.INFO, format="%(created).6f %(message)s")
        local_main()


if __name__ == "__main__":
    main()
