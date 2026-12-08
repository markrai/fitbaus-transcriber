import os
from pathlib import Path
import sys
import tempfile

from transcriber.audiobookshelf import SourceConfig
from transcriber.narrator_synthesis import SynthesisError, sha
from .audiobook_delivery import delivery_root, verify_exact
from .audiobook_index import index_configuration
from .narrator import read_config

PROBE = b"FitBaus private delivery filesystem probe\n"


def filesystem_probe(target):
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".fitbaus-staging-probe-") as staging:
        with tempfile.TemporaryDirectory(dir=target, prefix=".fitbaus-library-probe-") as destination:
            source = Path(staging) / "book"
            source.mkdir()
            payload = source / "delivery.probe"
            with payload.open("xb") as stream:
                stream.write(PROBE)
                stream.flush()
                os.fsync(stream.fileno())
            verify_exact(payload, sha(PROBE), len(PROBE))

            published = Path(destination) / "book"
            published.mkdir()
            collision = published / "delivery.probe"
            collision.write_bytes(b"existing")
            if os.name == "nt":
                try:
                    os.rename(source, published)
                except OSError:
                    pass
                else:
                    raise SynthesisError("Destination unexpectedly allowed replacement.")
            else:
                try:
                    os.link(payload, collision)
                except FileExistsError:
                    pass
                else:
                    raise SynthesisError("Destination unexpectedly allowed replacement.")
            verify_exact(collision, sha(b"existing"), len(b"existing"))
            verify_exact(payload, sha(PROBE), len(PROBE))
            collision.unlink()
            published.rmdir()

            if os.name == "nt":
                os.rename(source, published)
            else:
                published.mkdir()
                os.link(payload, published / payload.name)
            verify_exact(published / payload.name, sha(PROBE), len(PROBE))


def check_delivery(abs_url, *, output=None):
    output = sys.stdout if output is None else output
    def say(message):
        print(message, file=output, flush=True)

    try:
        config = read_config()
        target = delivery_root(config)
    except (OSError, ValueError, TypeError, RecursionError):
        say("FAIL: Narrator configuration or private destination is invalid or unavailable.")
        say("RESULT: BLOCKED")
        return 1

    try:
        settings = index_configuration()
        if settings is None:
            raise ValueError()
        SourceConfig("local", abs_url)
    except (OSError, ValueError, TypeError):
        say("FAIL: Configure the Audiobookshelf URL, private library ID and exact container path.")
        say("RESULT: BLOCKED")
        return 1

    say("PASS: Narrator workspace and private destination configuration")
    say("PASS: Audiobookshelf URL, library ID and container path syntax")
    try:
        filesystem_probe(target)
    except (OSError, ValueError, TypeError, RecursionError):
        say("FAIL: Staging, non-replacement, promotion, integrity verification or probe cleanup failed.")
        say("Check the destination and its parent permissions, available space and same-filesystem promotion.")
        say("Inspect only uniquely named .fitbaus-staging-probe-* or .fitbaus-library-probe-* directories if cleanup failed.")
        say("RESULT: BLOCKED")
        return 1
    say("PASS: Staging, file integrity, non-replacement, promotion and probe cleanup")
    say("PENDING: Confirm the actual library mount, account visibility and scanner on Audiobookshelf.")
    say("PENDING: Real generated audiobook delivery, indexing and playback.")
    say("RESULT: LOCAL_PREFLIGHT_PASS")
    return 0
