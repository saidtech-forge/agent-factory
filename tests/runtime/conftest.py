# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
import pytest
import rt_doubles
from rt_support import isolate_git

rt_doubles.install_gitops_if_missing()


@pytest.fixture(autouse=True)
def _isolated_git(monkeypatch, tmp_path):
    isolate_git(monkeypatch, tmp_path)
    rt_doubles.GitHub.calls = []
    rt_doubles.land.results = []
    rt_doubles.doctor.result = 0
