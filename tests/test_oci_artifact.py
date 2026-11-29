import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

from scripts.oci_artifact import verify

SHA = "a" * 40


def make_archive(tmp_path: Path, *, revision: str = SHA) -> tuple[Path, Path]:
    blobs = {}

    def add(value: dict) -> str:
        data = json.dumps(value, separators=(",", ":")).encode()
        digest = f"sha256:{hashlib.sha256(data).hexdigest()}"
        blobs[f"blobs/sha256/{digest[7:]}"] = data
        return digest

    layer = add({"content": "layer"})
    config = add(
        {"config": {"Labels": {"org.opencontainers.image.revision": revision}}}
    )
    platform = add({"config": {"digest": config}, "layers": [{"digest": layer}]})
    attestation = add({"layers": [{"digest": layer}]})
    index = add(
        {
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": [
                {
                    "digest": platform,
                    "platform": {"os": "linux", "architecture": "amd64"},
                },
                {
                    "digest": attestation,
                    "annotations": {
                        "vnd.docker.reference.type": "attestation-manifest",
                        "vnd.docker.reference.digest": platform,
                    },
                },
            ],
        }
    )
    blobs["index.json"] = json.dumps(
        {
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": [{"digest": index}],
        }
    ).encode()
    archive = tmp_path / "image.oci.tar"
    with tarfile.open(archive, "w") as output:
        for name, data in blobs.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            output.addfile(info, io.BytesIO(data))
    checksum = tmp_path / "image.oci.tar.sha256"
    checksum.write_text(
        f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  image.oci.tar\n"
    )
    return archive, checksum


def test_verified_archive_keeps_distinct_index_and_platform(tmp_path: Path) -> None:
    archive, checksum = make_archive(tmp_path)
    result = verify(archive, checksum, SHA)
    assert result["index_digest"] != result["platform_digest"]
    assert result["attestation_digest"].startswith("sha256:")


def test_wrong_revision_fails(tmp_path: Path) -> None:
    archive, checksum = make_archive(tmp_path, revision="b" * 40)
    with pytest.raises(ValueError, match="revision"):
        verify(archive, checksum, SHA)


def test_corrupt_archive_fails(tmp_path: Path) -> None:
    archive, checksum = make_archive(tmp_path)
    archive.write_bytes(archive.read_bytes() + b"corrupt")
    with pytest.raises(ValueError, match="checksum"):
        verify(archive, checksum, SHA)


def test_missing_archive_fails(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        verify(tmp_path / "missing.tar", tmp_path / "missing.sha256", SHA)
