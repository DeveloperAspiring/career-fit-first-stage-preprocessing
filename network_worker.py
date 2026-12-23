"""Run the primary worker on a separate machine."""
import argparse
from pathlib import Path

from dart_link import serve


def run(pipe, root, raw, worker_id, options):
    from worker import execute

    def exchange(frame):
        pipe.send_bytes(frame)
        return pipe.recv_bytes(4096)

    execute(raw, root, worker_id, exchange, checkpoints=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path(".credentials/primary.json"))
    parser.add_argument("--work", type=Path, default=Path("runs/primary"))
    args = parser.parse_args()
    serve("PRIMARY", run, args.config, args.work)
