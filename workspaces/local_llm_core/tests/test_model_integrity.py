"""The list of pinned digests never loses entries and never lends a digest to another file."""

from __future__ import annotations

import json
import pathlib
from concurrent.futures import ThreadPoolExecutor

import pytest

from workspaces.local_llm_core.services import model_manager as mm

SHA = "a" * 64


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
def test_manifest_written_by_powershell_is_read_and_kept(tmp_path: pathlib.Path, encoding: str) -> None:
    (tmp_path / "m.gguf").write_bytes(b"a")
    (tmp_path / "manifest.sha256.json").write_text(json.dumps({"files": {"other.gguf": SHA}}), encoding=encoding)
    assert mm.load_offline_sha256_manifest(tmp_path) == {"other.gguf": SHA}
    mm.pin_model_sha256("m.gguf", models_dir=tmp_path)
    assert set(mm.load_offline_sha256_manifest(tmp_path)) == {"other.gguf", "m.gguf"}


def test_damaged_manifest_is_reported_and_left_alone(tmp_path: pathlib.Path) -> None:
    manifest = tmp_path / "manifest.sha256.json"
    (tmp_path / "m.gguf").write_bytes(b"a")
    manifest.write_text('{"files": {"other.gguf": "' + SHA, encoding="utf-8")
    before = manifest.read_bytes()
    with pytest.raises(ValueError, match="manifest"):
        mm.pin_model_sha256("m.gguf", models_dir=tmp_path)
    with pytest.raises(ValueError, match="manifest"):
        mm.verify_model_sha256("m.gguf", models_dir=tmp_path)
    assert manifest.read_bytes() == before
    inventory = mm.get_airgapped_inventory(tmp_path)
    assert inventory["count"] == 1
    assert any("manifest" in warning for warning in inventory["warnings"])


def test_pins_made_together_are_all_kept(tmp_path: pathlib.Path) -> None:
    names = [f"{n}.gguf" for n in range(12)]
    for name in names:
        (tmp_path / name).write_bytes(name.encode() * 50_000)
    with ThreadPoolExecutor(12) as pool:
        results = list(pool.map(lambda name: mm.pin_model_sha256(name, models_dir=tmp_path), names))
    assert all(result["pinned"] for result in results)
    assert set(mm.load_offline_sha256_manifest(tmp_path)) == set(names)
    assert not list(tmp_path.glob("*.tmp"))


def test_same_name_in_another_folder_has_no_digest(tmp_path: pathlib.Path) -> None:
    (tmp_path / "sub").mkdir()
    (tmp_path / "a.gguf").write_bytes(b"1")
    (tmp_path / "sub" / "a.gguf").write_bytes(b"2")
    mm.pin_model_sha256("a.gguf", models_dir=tmp_path)
    assert mm.verify_model_sha256("sub/a.gguf", models_dir=tmp_path)["status"] == "UNVERIFIED_NO_MANIFEST"
    listed = {m["rel_path"]: m["manifest_sha256"] for m in mm.get_airgapped_inventory(tmp_path)["models"]}
    assert listed["a.gguf"] and listed["sub/a.gguf"] is None


def test_pinning_a_changed_file_says_what_it_replaces(tmp_path: pathlib.Path) -> None:
    (tmp_path / "a.gguf").write_bytes(b"1")
    first = mm.pin_model_sha256("a.gguf", models_dir=tmp_path)
    assert first["previous_sha256"] is None
    (tmp_path / "a.gguf").write_bytes(b"2")
    assert mm.pin_model_sha256("a.gguf", models_dir=tmp_path)["previous_sha256"] == first["sha256"]
