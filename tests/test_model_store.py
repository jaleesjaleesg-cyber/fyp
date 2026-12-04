import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import subprocess

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from model_store import acquire_ollama, catalog, import_bundle, parallel_blob, register_ollama, scan_incoming, validate_bundle


class ModelStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "store"
        self.bundle = Path(self.temp.name) / "bundle"
        self.bundle.mkdir()
        self.content = b"GGUF" + b"fixture-not-a-runnable-model" * 2
        (self.bundle / "weights.gguf").write_bytes(self.content)
        self.manifest = {"schema_version": 1, "id": "example", "version": "v1", "quantization": "Q4_K_M",
                         "format": "gguf", "files": [{"path": "weights.gguf", "size": len(self.content),
                         "sha256": hashlib.sha256(self.content).hexdigest()}]}
        self.save()

    def tearDown(self):
        self.temp.cleanup()

    def save(self):
        (self.bundle / "model.json").write_text(json.dumps(self.manifest))

    def test_manual_import_persists_and_does_not_claim_runtime_readiness(self):
        target = import_bundle(self.bundle, self.root)
        self.assertEqual(import_bundle(self.bundle, self.root), target)
        visible = catalog(self.root)["models"]
        self.assertEqual(len(visible), 1)
        self.assertFalse(visible[0]["runtime_ready"])
        self.assertEqual(visible[0]["status"], "integrity_validated")

    def test_corruption_after_import_is_hidden_on_next_scan(self):
        target = import_bundle(self.bundle, self.root)
        (target / "weights.gguf").write_bytes(b"x" * len(self.content))
        result = catalog(self.root)
        self.assertEqual(result["models"], [])
        self.assertEqual(len(result["rejected"]), 1)

    def test_traversal_absolute_windows_and_duplicate_paths_rejected(self):
        for path in ["../secret", "/etc/passwd", "a/../../file", "C:\\weights", "a//b", "model.json"]:
            with self.subTest(path=path):
                self.manifest["files"][0]["path"] = path
                self.save()
                with self.assertRaises(ValueError):
                    validate_bundle(self.bundle)

    def test_incomplete_and_symlink_files_do_not_publish(self):
        (self.bundle / "weights.gguf").write_bytes(b"GGUF")
        with self.assertRaises(ValueError):
            import_bundle(self.bundle, self.root)
        (self.bundle / "weights.gguf").unlink()
        elsewhere = Path(self.temp.name) / "elsewhere"
        elsewhere.write_bytes(self.content)
        (self.bundle / "weights.gguf").symlink_to(elsewhere)
        with self.assertRaises(ValueError):
            import_bundle(self.bundle, self.root)
        self.assertEqual(catalog(self.root)["models"], [])

    def test_versions_and_quantizations_coexist_without_mutation(self):
        first = import_bundle(self.bundle, self.root)
        self.manifest["quantization"] = "Q8_0"
        self.save()
        second = import_bundle(self.bundle, self.root)
        self.manifest["version"] = "v2"
        self.save()
        third = import_bundle(self.bundle, self.root)
        self.assertEqual(len({first, second, third}), 3)
        self.assertEqual(len(catalog(self.root)["models"]), 3)

    def test_conflicting_identity_and_modified_copy_rejected(self):
        import_bundle(self.bundle, self.root)
        self.manifest["description"] = "different immutable identity"
        self.save()
        with self.assertRaises(ValueError):
            import_bundle(self.bundle, self.root)
        self.manifest["version"] = "v2"
        self.save()
        def corrupt_copy(src, dst):
            dst.write(b"bad bytes")
        with patch("model_store.shutil.copyfileobj", corrupt_copy):
            with self.assertRaises(ValueError):
                import_bundle(self.bundle, self.root)
        self.assertEqual(len(catalog(self.root)["models"]), 1)

    def test_incoming_scan_imports_valid_only_without_network(self):
        incoming = self.root / "incoming"
        incoming.mkdir(parents=True)
        import shutil
        shutil.copytree(self.bundle, incoming / "good")
        shutil.copytree(self.bundle, incoming / "partial")
        (incoming / "partial/weights.gguf").unlink()
        with patch("model_store.registry_manifest", side_effect=AssertionError("Network must not be used")):
            result = scan_incoming(self.root)
        self.assertEqual(len(result["imported"]), 1)
        self.assertEqual(len(result["rejected"]), 1)
        self.assertTrue((incoming / "partial/model.json").exists())

    def test_changed_official_tag_rejected_before_blob_download(self):
        profile = {"model": "example:tag", "manifest_sha256": "0" * 64}
        with patch("model_store.registry_manifest", return_value=b"changed"):
            with patch("model_store.subprocess.run") as download:
                with self.assertRaises(ValueError):
                    acquire_ollama(profile, self.root)
                download.assert_not_called()

    def test_catalog_reuses_verified_fingerprint_until_bytes_change(self):
        import_bundle(self.bundle, self.root)
        with patch("model_store.validate_bundle", side_effect=AssertionError("Do not rehash large weights on every UI refresh")):
            self.assertEqual(len(catalog(self.root)["models"]), 1)

    def test_malformed_manifests_fail_closed(self):
        for value in [[], {**self.manifest, "files": [None]}, {**self.manifest, "files": [{"path": 123}]}]:
            (self.bundle / "model.json").write_text(json.dumps(value))
            with self.assertRaises(ValueError):
                validate_bundle(self.bundle)

    def test_oversized_manifest_is_rejected_before_loading(self):
        with (self.bundle / "model.json").open("wb") as stream:
            stream.truncate(2 * 1024 * 1024)
        with self.assertRaises(ValueError):
            validate_bundle(self.bundle)

    def test_nonregular_file_is_rejected_without_blocking(self):
        import os
        (self.bundle / "weights.gguf").unlink()
        os.mkfifo(self.bundle / "weights.gguf")
        with self.assertRaises(ValueError):
            validate_bundle(self.bundle)

    def test_downloaded_oci_variant_appears_in_same_catalog_without_weight_copy(self):
        cache = self.root / "ollama"
        blob = cache / "blobs" / ("sha256-" + self.manifest["files"][0]["sha256"])
        blob.parent.mkdir(parents=True)
        blob.write_bytes(self.content)
        descriptor = {"digest": "sha256:" + self.manifest["files"][0]["sha256"], "size": len(self.content)}
        raw = json.dumps({"config": descriptor, "layers": [descriptor]}).encode()
        source = cache / "manifests/registry.ollama.ai/library/example/q4"
        source.parent.mkdir(parents=True)
        source.write_bytes(raw)
        profile = {"model": "example:q4", "manifest_sha256": hashlib.sha256(raw).hexdigest(),
                   "quantization": "Q4", "source_url": "https://ollama.com/library/example:q4"}
        target = register_ollama(profile, cache, self.root)
        self.assertEqual(len(catalog(self.root)["models"]), 1)
        self.assertEqual((target / "blobs" / blob.name).stat().st_ino, blob.stat().st_ino)

    def test_truncated_transfer_resumes_before_atomic_publication(self):
        content = b"GGUF-resumable-fixture"
        digest = hashlib.sha256(content).hexdigest()
        blob = {"digest": "sha256:" + digest, "size": len(content)}
        raw = json.dumps({"config": blob, "layers": []}).encode()
        profile = {"model": "example:q4", "manifest_sha256": hashlib.sha256(raw).hexdigest()}
        attempts = []
        def transfer(command):
            partial = Path(command[command.index("--output") + 1])
            attempts.append(partial.stat().st_size if partial.exists() else 0)
            if len(attempts) == 1:
                partial.write_bytes(content[:6])
                self.assertFalse((self.root / "manifests").exists())
                return subprocess.CompletedProcess(command, 18)
            with partial.open("ab") as stream:
                stream.write(content[partial.stat().st_size:])
            return subprocess.CompletedProcess(command, 0)
        with patch("model_store.registry_manifest", return_value=raw), patch("model_store.subprocess.run", side_effect=transfer), patch("model_store.time.sleep"):
            result = acquire_ollama(profile, self.root, on_progress=lambda _: None)
        self.assertEqual(attempts, [0, 6])
        self.assertEqual(result["manifest_sha256"], profile["manifest_sha256"])
        self.assertTrue((self.root / "manifests/registry.ollama.ai/library/example/q4").exists())

    def test_offline_cli_denies_source_discovery_before_network(self):
        from model_store import main
        with patch("sys.argv", ["model_store.py", "--offline", "discover", "example"]), patch("model_store.discover") as network:
            with self.assertRaises(ValueError):
                main()
            network.assert_not_called()

    def test_parallel_ranges_preserve_prefix_and_reconstruct_exact_bytes(self):
        data = b"test-weight-bytes-for-range-resume"
        partial = Path(self.temp.name) / "model.partial"
        partial.write_bytes(data[:5])
        def fetch(command, **kwargs):
            start, end = map(int, command[command.index("--range") + 1].split("-"))
            Path(command[command.index("--output") + 1]).write_bytes(data[start:end + 1])
            Path(command[command.index("--dump-header") + 1]).write_text(f'HTTP/2 206\nContent-Range: bytes {start}-{end}/{len(data)}\n')
            return subprocess.CompletedProcess(command, 0, stdout="206", stderr="")
        with patch("model_store.subprocess.run", side_effect=fetch):
            parallel_blob("https://registry.ollama.ai/fixture", partial, len(data))
        self.assertEqual(partial.read_bytes(), data)
        self.assertEqual(list(partial.parent.glob('*.range-*')), [])

    def test_ignored_range_does_not_append_unbounded_response(self):
        partial = Path(self.temp.name) / "model.partial"
        partial.write_bytes(b"good-prefix")
        def fetch(command, **kwargs):
            Path(command[command.index("--output") + 1]).write_bytes(b"wrong")
            Path(command[command.index("--dump-header") + 1]).write_text('HTTP/2 200\n')
            return subprocess.CompletedProcess(command, 0, stdout="200", stderr="")
        with patch("model_store.subprocess.run", side_effect=fetch):
            with self.assertRaises(ValueError):
                parallel_blob("https://registry.ollama.ai/fixture", partial, 100)
        self.assertEqual(partial.read_bytes(), b"good-prefix")


if __name__ == "__main__":
    unittest.main()
