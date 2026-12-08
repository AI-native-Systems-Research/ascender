"""`python -m detectors.peer_group ...`: the peer group's command line.

The runner starts this file through ascender/detector_boot.py, which puts
the checkout's root first on the import path. So `detectors.core` and this
package are always this checkout's copy.
"""
import sys
from pathlib import Path

# This file may be started by path (`python3 detectors/peer_group/__main__.py`).
# Then Python finds `detectors` through the import path, which may be
# another checkout or an installed copy. Run only when the `detectors`
# package found is the one this file sits in.
try:
    import detectors
    _FOUND = Path(detectors.__file__).resolve().parent
except ImportError:
    _FOUND = None
if _FOUND != Path(__file__).resolve().parent.parent:
    sys.exit("detectors/peer_group/__main__.py: start the peer group as "
             "`python3 -m detectors.peer_group ...` from the root of its checkout "
             "(the folder that holds detectors/).")

from detectors.peer_group.peer_group import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
