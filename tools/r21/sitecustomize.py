"""Auto-install the R21 simulation isolation guard in test subprocesses."""
import os

if os.environ.get("JARVIS_R21_GUARD") == "1":
    import r21_guard

    r21_guard.install()
