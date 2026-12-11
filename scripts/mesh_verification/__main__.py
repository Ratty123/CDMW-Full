"""Use a private profile so CDMW writes no trial history into the user's workspace."""
import os
import tempfile


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="cdmw-verify-profile-") as profile:
        # CDMW resolves its profile during import. Each case also runs this entry point.
        os.environ["CDMW_PROFILE_DIR"] = profile
        from .runner import main

        raise SystemExit(main())
