"""Read back the sole linux/amd64 image in a Docker OCI archive before publication."""
import hashlib
import json
import sys
import tarfile
from pathlib import Path


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def inspect(path, revision):
    with tarfile.open(path) as archive:
        def blob(ref):
            sha = ref["digest"]
            data = archive.extractfile("blobs/sha256/" + sha.removeprefix("sha256:")).read()
            if digest(data) != sha or len(data) != ref["size"]:
                raise ValueError(f"Corrupt blob {sha}")
            return data

        root, = json.load(archive.extractfile("index.json"))["manifests"]
        ref = root
        manifest = json.loads(blob(ref))
        if "manifests" in manifest:
            ref, = [item for item in manifest["manifests"] if item.get("platform", {}).get("architecture") == "amd64"]
            manifest = json.loads(blob(ref))
        config = json.loads(blob(manifest["config"]))
        if (config["os"], config["architecture"]) != ("linux", "amd64"):
            raise ValueError("Unexpected platform")
        if config["config"]["Labels"]["org.opencontainers.image.revision"] != revision:
            raise ValueError("Unexpected source revision")
        for layer in manifest["layers"]:
            blob(layer)
        return dict(revision=revision, oci=root["digest"], manifest=ref["digest"],
                    config=manifest["config"]["digest"], archive=digest(path.read_bytes()))


if __name__ == "__main__":
    print(json.dumps(inspect(Path(sys.argv[1]), sys.argv[2]), indent=2))
