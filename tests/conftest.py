# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Makes the shared fixtures in tests/fixtures/ available to every test folder."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from forge_fixtures import (  # noqa: E402,F401
    fake_agent,
    fake_bin,
    fake_gh,
    forge_repo,
    isolated_git_env,
    make_forge_repo,
)
