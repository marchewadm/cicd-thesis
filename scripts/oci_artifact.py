"""Validate the Build Once OCI archive before it is published."""

import argparse
import hashlib
import json
import re
import tarfile
from pathlib import Path

DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")


def verify(archive: Path, checksum_file: Path, sha: str) -> dict[str, str]:
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Expected a full Git SHA")
    checksum = hashlib.file_digest(archive.open("rb"), "sha256").hexdigest()
    if checksum_file.read_text().strip() != f"{checksum}  {archive.name}":
        raise ValueError("Archive checksum mismatch")

    with tarfile.open(archive) as contents:

        def blob(digest: str) -> bytes:
            if not DIGEST.fullmatch(digest):
                raise ValueError("Invalid OCI digest")
            entry = contents.extractfile(f"blobs/sha256/{digest[7:]}")
            if entry is None:
                raise ValueError("Missing OCI blob")
            data = entry.read()
            if hashlib.sha256(data).hexdigest() != digest[7:]:
                raise ValueError("OCI blob digest mismatch")
            return data

        def document(digest: str) -> dict:
            return json.loads(blob(digest))

        root_entry = contents.extractfile("index.json")
        if root_entry is None:
            raise ValueError("Missing OCI index")
        root = json.load(root_entry)
        if (
            root.get("mediaType") != "application/vnd.oci.image.index.v1+json"
            or len(root.get("manifests", [])) != 1
        ):
            raise ValueError("Unexpected OCI root")
        index_digest = root["manifests"][0]["digest"]
        index = document(index_digest)
        if index.get("mediaType") != "application/vnd.oci.image.index.v1+json":
            raise ValueError("Unexpected OCI index")
        manifests = index["manifests"]
        platforms = [
            m
            for m in manifests
            if m.get("platform") == {"os": "linux", "architecture": "amd64"}
        ]
        if len(platforms) != 1:
            raise ValueError("Expected one linux/amd64 image")
        platform_digest = platforms[0]["digest"]
        attestations = [
            m
            for m in manifests
            if m.get("annotations", {}).get("vnd.docker.reference.type")
            == "attestation-manifest"
            and m["annotations"].get("vnd.docker.reference.digest") == platform_digest
        ]
        if len(attestations) != 1:
            raise ValueError("Expected one linked attestation")
        attestation_digest = attestations[0]["digest"]
        manifest = document(platform_digest)
        config = document(manifest["config"]["digest"])
        for layer in manifest.get("layers", []):
            blob(layer["digest"])
        attestation = document(attestation_digest)
        if "config" in attestation:
            blob(attestation["config"]["digest"])
        for layer in attestation.get("layers", []):
            blob(layer["digest"])
        if (
            config.get("config", {})
            .get("Labels", {})
            .get("org.opencontainers.image.revision")
            != sha
        ):
            raise ValueError("OCI revision does not match Git SHA")

    return {
        "archive_sha256": checksum,
        "index_digest": index_digest,
        "platform_digest": platform_digest,
        "attestation_digest": attestation_digest,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("checksum", type=Path)
    parser.add_argument("sha")
    arguments = parser.parse_args()
    print(
        json.dumps(
            verify(arguments.archive, arguments.checksum, arguments.sha), sort_keys=True
        )
    )


if __name__ == "__main__":
    main()
