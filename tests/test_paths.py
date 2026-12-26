"""Tests for the shared repo-root / data-root resolver (#27).

The bug these pin: a ``.git`` *file* (the submodule gitlink at
``src/telemetry/.git``) must NOT be mistaken for the repo root, and
``$F1_STRAT_DATA_ROOT`` must win when set.
"""

from __future__ import annotations

from pathlib import Path
import sys

from backend.core import paths


def _make_tree(root: Path) -> Path:
    """Build root with a real ``.git`` dir + a nested submodule with a ``.git`` file.

    Returns the deep directory a walker would start from.
    """
    (root / ".git").mkdir()
    sub = root / "src" / "telemetry"
    sub.mkdir(parents=True)
    (sub / ".git").write_text("gitdir: ../../.git/modules/telemetry\n")
    deep = sub / "backend" / "core"
    deep.mkdir(parents=True)
    return deep


def test_find_git_root_ignores_gitlink_file(tmp_path):
    deep = _make_tree(tmp_path)
    assert paths._find_git_root(deep) == tmp_path


def test_find_git_root_returns_none_without_git(tmp_path, monkeypatch):
    # No .git anywhere → None (get_repo_root then falls back to /app).
    d = tmp_path / "a" / "b"
    d.mkdir(parents=True)
    # The test temp tree may itself live inside the active checkout.
    is_dir = Path.is_dir
    monkeypatch.setattr(Path, "is_dir", lambda path: False if path.name == ".git" else is_dir(path))
    assert paths._find_git_root(d) is None


def test_get_data_root_honors_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(tmp_path / "mydata"))
    assert paths.get_data_root() == Path(str(tmp_path / "mydata"))


def test_standalone_data_root_defaults_to_checkout_data(monkeypatch):
    monkeypatch.setitem(sys.modules, "src.f1_strat_manager.data_cache", None)
    monkeypatch.delenv("F1_STRAT_DATA_ROOT", raising=False)
    assert paths.get_data_root() == paths.get_repo_root() / "data"


def test_standalone_installed_root_uses_user_cache(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "src.f1_strat_manager.data_cache", None)
    monkeypatch.delenv("F1_STRAT_DATA_ROOT", raising=False)
    monkeypatch.setattr(paths, "_find_git_root", lambda start: None)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = paths.get_data_root()
    assert root == tmp_path / ".f1-strat" / "data"
    assert root.is_dir()


def test_standalone_relative_override_uses_working_directory(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "src.f1_strat_manager.data_cache", None)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("F1_STRAT_DATA_ROOT", "custom/../data")
    root = paths.get_data_root()
    assert root == tmp_path / "data"
    assert root.is_dir()


def test_mounted_data_root_matches_parent(monkeypatch, tmp_path):
    import pytest

    parent = pytest.importorskip("src.f1_strat_manager.data_cache")
    monkeypatch.chdir(tmp_path)
    for override in (None, "custom/../data", str(tmp_path / "absolute")):
        if override is None:
            monkeypatch.delenv("F1_STRAT_DATA_ROOT", raising=False)
        else:
            monkeypatch.setenv("F1_STRAT_DATA_ROOT", override)
        assert paths.get_data_root() == parent.get_data_root()
