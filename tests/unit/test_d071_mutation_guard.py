"""D-071: mutation checks must not change line endings, must decode test output as UTF-8 and must never overwrite
existing evidence files."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "experiments"))
import mutation_guard as G  # noqa: E402


@pytest.mark.parametrize("eol", [b"\n", b"\r\n"])
def test_mutate_and_restore_preserve_line_endings_byte_for_byte(tmp_path, eol):
    p = tmp_path / "m.py"
    raw = b"a = 1" + eol + b"b = 2" + eol
    p.write_bytes(raw)
    orig = G.read_exact(p)
    G.atomic_write(p, orig.replace("a = 1", "a = 0"))
    assert p.read_bytes() == raw.replace(b"a = 1", b"a = 0")  # only the anchor changed, not the line endings
    G.restore_and_verify(p, orig)
    assert p.read_bytes() == raw


def test_existing_evidence_is_never_overwritten(tmp_path):
    p = tmp_path / "mutation_p0.json"
    p.write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit, match="refusing to overwrite"):
        G.new_output_path(str(p), "mutation_p0")
    fresh = G.new_output_path(None, "mutation_p0")
    assert not fresh.exists() and fresh.parent != Path(__file__).resolve().parents[2] / "experiments/rc2/async"
    G.write_new(fresh, "{}")
    with pytest.raises(FileExistsError):
        G.write_new(fresh, "{}")
    fresh.unlink()


def test_test_output_is_decoded_as_utf8(tmp_path):
    rc, out = G.run_tests([sys.executable, "-c", "print('中文 ✓')"], cwd=tmp_path, env={}, timeout=60)
    assert rc == 0 and "中文 ✓" in out


def test_lock_is_exclusive(tmp_path):
    lock = tmp_path / "l.lock"
    with G.exclusive_run(lock):
        with pytest.raises(SystemExit):
            with G.exclusive_run(lock):
                pass
    assert not lock.exists()
