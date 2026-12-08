"""Bootstrap simulations only: temporary repos/configs, no network/GPU/model setup."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("data_bootstrap", ROOT / "install/bootstrap.py")
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)


IQ3, COMPACT = "IQ3_XXS", "Compact"


class BootstrapWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="data-bootstrap-test-")
        self.base = Path(self.temp.name).resolve()
        self.addCleanup(self.cleanup)
        self.data, self.fork, self.agent = (self.base / name for name in ("Strata-data", "Strata", "agent"))
        for path in (self.data, self.fork, self.agent):
            path.mkdir()
        self.term = self.fork / "terminal"
        self.term.mkdir()
        ext = self.data / "extensions/strata-compaction/index.ts"
        ext.parent.mkdir(parents=True)
        ext.write_text("synthetic extension")
        self.files = {model: tuple(self.term / name for name in b.PROFILES[model]["files"]) for model in (IQ3, COMPACT)}
        self.cfg, self.batch = self.files[IQ3]
        self.ccfg, self.cbatch = self.files[COMPACT]
        for path in (*self.files[IQ3], *self.files[COMPACT]):
            path.write_bytes(b"old template " + path.name.encode())
        self.ready = {IQ3: False, COMPACT: False}
        self.hardware = {IQ3: [], COMPACT: []}
        self.calls = []
        self.journals = []
        self.real_source_status = b.source_status
        self.source = mock.patch.object(b, "source_status", return_value=("synthetic-commit", [], set(b.GENERATED)))
        self.source.start()
        self.addCleanup(self.source.stop)

    def cleanup(self):
        if not self.base.name.startswith("data-bootstrap-test-"):
            raise RuntimeError("Unexpected cleanup path")
        self.temp.cleanup()

    def verifier(self, data, fork, model):
        if not self.ready[model]:
            raise b.InstallError("synthetic incomplete install")
        return {}

    @staticmethod
    def model_of(command):
        return command[command.index("--bootstrap-model") + 1]

    def runner(self, command, cwd, state, label, capture=False):
        self.calls.append(command)
        model = self.model_of(command)
        if "--bootstrap-check" in command:
            errors = self.hardware[model]
            report = {"protocol": 2, "transactional_config": True, "ok": not errors, "errors": errors,
                      "family": "qwen" if model == IQ3 else "qwen4-35b-a3b", "model": model,
                      "context": 131072, "port": 38181}
            return subprocess.CompletedProcess(command, 1 if errors else 0, json.dumps(report).encode())
        self.journals.append(b.json_read(self.data / ".install-state/pending.json"))
        cfg, batch = self.files[model]
        self.recorded_write(cfg, b'{"generated":"new local paths ' + model.encode() + b'"}')
        self.recorded_write(batch, b"new local batch " + model.encode())
        self.ready[model] = True
        return subprocess.CompletedProcess(command, 0)

    def recorded_write(self, path, content):
        # The fork's terminal/bootstrap_setup.write_generated contract: protocol 2, fork_dir = checkout root.
        journal = self.data / ".install-state/pending.json"
        record = b.json_read(journal)
        if record["protocol"] != 2 or record["fork_dir"] != str(path.parent.resolve().parent) \
                or record["data_dir"] != str(self.data.resolve()):
            raise ValueError("Unexpected bootstrap transaction")
        record["expected"][path.name] = b.hashlib.sha256(content).hexdigest()
        b.atomic_bytes(journal, b.encoded(record))
        b.atomic_bytes(path, content)

    def pending(self, protocol=2):
        state = self.data / ".install-state"
        state.mkdir(exist_ok=True)
        backup = state / ("config-backup-" + "a" * 32)
        backup.mkdir()
        before = {}
        for path in (*self.files[IQ3], *self.files[COMPACT]):
            content = path.read_bytes()
            (backup / path.name).write_bytes(content)
            before[path.name] = b.digest(path)
        b.atomic_bytes(state / "pending.json", b.encoded(dict(protocol=protocol,fork_commit="synthetic-commit",
                       fork_dir=str(self.fork.resolve()),data_dir=str(self.data.resolve()),
                       backup=backup.name,before=before,expected={})))
        return state

    def prepare(self, runner=None, verifier=None):
        return b.prepare(self.data, self.fork, runner=runner or self.runner, verifier=verifier or self.verifier)

    def installs(self):
        return [self.model_of(c) for c in self.calls if "--bootstrap-install" in c]

    def receipt(self):
        return b.json_read(self.data / ".install-state/installed.json")

    # --- prepare: both profiles -------------------------------------------------------------------------

    def test_clean_first_install_installs_both_profiles_with_terminal_setup_and_never_starts(self):
        result = self.prepare()
        self.assertEqual(result["status"], "installed")
        self.assertEqual(result["profiles"], {IQ3: "installed", COMPACT: "installed"})
        self.assertEqual(result["skipped"], {})
        self.assertEqual([("--bootstrap-check" in c, self.model_of(c)) for c in self.calls],
                         [(True, IQ3), (False, IQ3), (True, COMPACT), (False, COMPACT)])
        for command in self.calls:
            self.assertEqual(command[1], str(self.term / "setup.py"))
            self.assertEqual(command[command.index("--data-dir") + 1], str(self.data))
            self.assertNotIn("--yes", command)
        self.assertIn("NO se inicio", result["message"])
        receipt = self.receipt()
        self.assertEqual(receipt["protocol"], 2)
        self.assertEqual(set(receipt["generated"]), set(b.GENERATED))
        self.assertEqual(receipt["generated"][self.ccfg.name], b.digest(self.ccfg))
        self.assertFalse((self.data / ".install-state/pending.json").exists())

    def test_journal_is_protocol_2_with_checkout_fork_dir_and_terminal_file_names(self):
        self.prepare()
        self.assertEqual(len(self.journals), 2)
        for journal in self.journals:
            self.assertEqual(journal["protocol"], 2)
            self.assertEqual(journal["fork_dir"], str(self.fork.resolve()))
            self.assertEqual(journal["data_dir"], str(self.data.resolve()))
            self.assertEqual(set(journal["before"]), set(b.GENERATED))
            self.assertEqual(journal["expected"], {})
        self.assertEqual(b.GENERATED, ("strata-iq3_xxs.json", "run-iq3_xxs.bat",
                                       "strata-qwen4-35b-a3b-compact.json", "run-qwen4-35b-a3b-compact.bat"))
        self.assertFalse((self.fork / "strata-iq3_xxs.json").exists())

    def test_second_run_reuses_both_without_another_install(self):
        self.prepare()
        self.calls.clear()
        result = self.prepare()
        self.assertEqual(result["status"], "reused")
        self.assertEqual(result["profiles"], {IQ3: "reused", COMPACT: "reused"})
        self.assertEqual(self.installs(), [])
        self.assertEqual(len(self.calls), 2)

    def test_profile_failing_its_check_is_skipped_and_the_other_is_installed(self):
        self.hardware[COMPACT] = ["synthetic VRAM error"]
        before = self.ccfg.read_bytes()
        result = self.prepare()
        self.assertEqual(result["status"], "installed")
        self.assertEqual(result["profiles"], {IQ3: "installed"})
        self.assertEqual(result["skipped"], {COMPACT: ["synthetic VRAM error"]})
        self.assertIn("synthetic VRAM error", result["message"])
        self.assertEqual(self.installs(), [IQ3])
        self.assertEqual(self.ccfg.read_bytes(), before)
        self.assertNotIn(self.ccfg.name, self.receipt()["generated"])

    def test_first_profile_failing_does_not_block_compact(self):
        self.hardware[IQ3] = ["synthetic RAM error"]
        before = self.cfg.read_bytes()
        result = self.prepare()
        self.assertEqual(result["profiles"], {COMPACT: "installed"})
        self.assertEqual(result["skipped"], {IQ3: ["synthetic RAM error"]})
        self.assertEqual(self.installs(), [COMPACT])
        self.assertEqual(self.cfg.read_bytes(), before)

    def test_no_profile_passing_is_an_error_and_preserves_files(self):
        self.hardware = {IQ3: ["RAM IQ3"], COMPACT: ["VRAM Compact"]}
        before = {p: p.read_bytes() for p in (*self.files[IQ3], *self.files[COMPACT])}
        with self.assertRaisesRegex(b.InstallError, "RAM IQ3") as caught:
            self.prepare()
        self.assertIn("VRAM Compact", str(caught.exception))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        self.assertFalse((self.data / ".install-state/installed.json").exists())

    def test_later_compact_install_keeps_iq3_ownership_in_the_receipt(self):
        self.hardware[COMPACT] = ["not yet"]
        self.prepare()
        self.hardware[COMPACT] = []
        self.calls.clear()
        result = self.prepare()
        self.assertEqual(result["profiles"], {IQ3: "reused", COMPACT: "installed"})
        generated = self.receipt()["generated"]
        self.assertEqual(generated[self.cfg.name], b.digest(self.cfg))
        self.assertEqual(generated[self.ccfg.name], b.digest(self.ccfg))

    def test_old_protocol_diagnostic_is_refused_before_install(self):
        runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, b'{"protocol":1,"transactional_config":true,"ok":true,"errors":[]}'))
        with self.assertRaisesRegex(b.InstallError, "protocolo"):
            self.prepare(runner=runner)
        self.assertEqual(runner.call_count, 1)

    def test_diagnostic_for_another_profile_or_context_is_refused(self):
        for change in ({"model": "Balanced"}, {"context": 65536}, {"port": 8080}):
            with self.subTest(change=change):
                report = {"protocol": 2, "transactional_config": True, "ok": True, "errors": [],
                          "model": IQ3, "context": 131072, "port": 38181, **change}
                runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps(report).encode()))
                with self.assertRaises(b.InstallError):
                    self.prepare(runner=runner)
                self.assertEqual(runner.call_count, 1)

    def test_invalid_diagnostic_is_not_success(self):
        runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, b'not json'))
        with self.assertRaises(b.InstallError):
            self.prepare(runner=runner)
        self.assertEqual(runner.call_count, 1)

    def test_setup_failure_restores_original_config_and_does_not_record_success(self):
        before = {p: p.read_bytes() for p in (*self.files[IQ3], *self.files[COMPACT])}
        def fail(*args, **kwargs):
            result = self.runner(*args, **kwargs)
            if "--bootstrap-install" in args[0]:
                result.returncode = 7
            return result
        with self.assertRaises(b.InstallError):
            self.prepare(runner=fail)
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        self.assertFalse((self.data / ".install-state/installed.json").exists())
        self.assertFalse((self.data / ".install-state/pending.json").exists())

    def test_failed_iq3_install_is_rolled_back_and_compact_still_installs(self):
        before = {p: p.read_bytes() for p in self.files[IQ3]}
        def fail_iq3(command, cwd, state, label, capture=False):
            result = self.runner(command, cwd, state, label, capture)
            if "--bootstrap-install" in command and self.model_of(command) == IQ3:
                result.returncode = 7
            return result
        result = self.prepare(runner=fail_iq3)
        self.assertEqual(result["profiles"], {COMPACT: "installed"})
        self.assertIn(IQ3, result["skipped"])
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        self.assertEqual(set(self.receipt()["generated"]), {p.name for p in self.files[COMPACT]})
        self.assertFalse((self.data / ".install-state/pending.json").exists())

    def test_every_profile_failing_names_the_run_and_each_reason(self):
        self.hardware = {IQ3: ["RAM IQ3"], COMPACT: ["VRAM Compact"]}
        with self.assertRaisesRegex(b.InstallError, r"^No se instalo ningun perfil: Qwen3.8 IQ3_XXS: RAM IQ3 \| "):
            self.prepare()

    def test_success_exit_without_assets_is_not_success(self):
        def invalid(*args, **kwargs):
            result = self.runner(*args, **kwargs)
            self.ready = {IQ3: False, COMPACT: False}
            return result
        with self.assertRaises(b.InstallError):
            self.prepare(runner=invalid)
        self.assertFalse((self.data / ".install-state/installed.json").exists())

    def test_user_config_changes_are_not_overwritten_for_repair(self):
        self.prepare()
        self.ready[COMPACT] = False
        self.ccfg.write_bytes(b'{"user":"changed after install"}')
        b.source_status.return_value = ("synthetic-commit", [self.ccfg.name], set(b.GENERATED))
        self.calls.clear()
        result = self.prepare()
        self.assertEqual(result["profiles"], {IQ3: "reused"})
        self.assertIn("personalizada", result["skipped"][COMPACT][0])
        self.assertEqual(self.installs(), [])
        self.assertIn(b"changed after install", self.ccfg.read_bytes())

    def test_unowned_personalized_profile_does_not_block_the_other(self):
        b.source_status.return_value = ("synthetic-commit", [], set())
        for p in self.files[COMPACT]:
            p.unlink()
        before = self.cfg.read_bytes()
        result = self.prepare()
        self.assertEqual(result["profiles"], {COMPACT: "installed"})
        self.assertIn("personalizada", result["skipped"][IQ3][0])
        self.assertIn("omitido", result["message"])
        self.assertEqual(self.installs(), [COMPACT])
        self.assertEqual(self.cfg.read_bytes(), before)

    def test_owned_config_can_be_repaired_after_missing_asset(self):
        self.prepare()
        self.ready[IQ3] = False
        self.calls.clear()
        result = self.prepare()
        self.assertEqual(result["profiles"], {IQ3: "installed", COMPACT: "reused"})

    def test_ignored_generated_user_config_is_protected_by_receipt_not_only_git(self):
        self.prepare()
        self.ready[IQ3] = False
        b.source_status.return_value = ("synthetic-commit", [], set())
        self.cfg.write_bytes(b'{"user":"untracked personalization"}')
        result = self.prepare()
        self.assertEqual(result["profiles"], {COMPACT: "reused"})
        self.assertIn("personalizada", result["skipped"][IQ3][0])
        self.assertIn(b"untracked personalization", self.cfg.read_bytes())

    def test_unowned_ignored_config_is_not_replaced(self):
        b.source_status.return_value = ("synthetic-commit", [], set())
        with self.assertRaises(b.InstallError):
            self.prepare()
        self.assertEqual(self.installs(), [])

    # --- interrupted transactions ----------------------------------------------------------------------

    def test_hard_interruption_recovers_journaled_config_and_resumes(self):
        state = self.pending()
        cached = self.data / "cached-download.part"
        cached.write_bytes(b"keep resumable bytes")
        self.recorded_write(self.ccfg, b'{"half":"first generated file was replaced"}')
        self.assertEqual(self.prepare()["status"], "installed")
        self.assertFalse((state / "pending.json").exists())
        self.assertEqual(cached.read_bytes(), b"keep resumable bytes")

    def test_recovery_restores_terminal_files_before_any_check(self):
        state = self.pending()
        original = self.cfg.read_bytes()
        self.recorded_write(self.cfg, b'{"half":"killed"}')
        self.hardware = {IQ3: ["stop"], COMPACT: ["stop"]}
        with self.assertRaises(b.InstallError):
            self.prepare()
        self.assertEqual(self.cfg.read_bytes(), original)
        self.assertFalse((state / "pending.json").exists())

    def test_protocol_1_journal_from_the_old_installer_is_not_recovered(self):
        state = self.pending(protocol=1)
        with self.assertRaisesRegex(b.InstallError, "otra version"):
            self.prepare()
        self.assertTrue((state / "pending.json").exists())
        self.assertEqual(self.calls, [])

    def test_user_edit_after_hard_interruption_is_not_discarded(self):
        self.pending()
        self.recorded_write(self.cfg, b'{"generated":"before kill"}')
        self.cfg.write_bytes(b'{"user":"edited after kill"}')
        with self.assertRaisesRegex(b.InstallError, "personales"):
            self.prepare()
        self.assertEqual(self.cfg.read_bytes(), b'{"user":"edited after kill"}')
        self.assertEqual(self.calls, [])

    def test_completed_receipt_is_not_rolled_back_if_journal_cleanup_was_interrupted(self):
        state = self.pending()
        self.recorded_write(self.ccfg, b'{"generated":"completed config"}')
        self.recorded_write(self.cbatch, b"completed batch")
        record = b.json_read(state / "pending.json")
        b.atomic_bytes(state / "installed.json", b.encoded(dict(protocol=2,fork_commit="synthetic-commit",
                       transaction=record["backup"],generated=record["expected"])))
        self.ready[COMPACT] = True
        self.hardware[IQ3] = ["skip"]
        self.assertEqual(self.prepare()["profiles"], {COMPACT: "reused"})
        self.assertEqual(self.ccfg.read_bytes(), b'{"generated":"completed config"}')
        self.assertFalse((state / "pending.json").exists())

    # --- source checks ---------------------------------------------------------------------------------

    def fake_git(self, branch="qwen4-local", changed=""):
        calls = []
        def git(fork, *args):
            calls.append(args)
            answers = {"rev-parse": str(self.fork) if args[-1] == "--show-toplevel" else "synthetic-head",
                       "remote": "https://github.com/daandradec/Strata.git", "branch": branch,
                       "diff": changed, "ls-files": "terminal/strata-iq3_xxs.json" if "--" in args else ""}
            return answers[args[0]]
        return git, calls

    def test_source_requires_qwen4_local_and_tracked_terminal_entry_points(self):
        git, calls = self.fake_git(changed="terminal/strata-iq3_xxs.json\nterminal/run-qwen4-35b-a3b-compact.bat")
        with mock.patch.object(b, "git", side_effect=git):
            head, changed, tracked = self.real_source_status(self.fork)
        self.assertEqual(head, "synthetic-head")
        self.assertEqual(changed, ["strata-iq3_xxs.json", "run-qwen4-35b-a3b-compact.bat"])
        self.assertEqual(tracked, {"strata-iq3_xxs.json"})
        self.assertIn(("ls-files", "--error-unmatch", "terminal/setup.py", "START-HERE.bat", "terminal/bootstrap_setup.py"), calls)
        self.assertEqual(b.BRANCH, "qwen4-local")

    def test_source_refuses_old_branch_and_code_changes(self):
        for kwargs, message in (({"branch": "strata-local-installation"}, "qwen4-local"),
                                ({"changed": "terminal/setup.py"}, "cambios locales"),
                                ({"changed": "strata-iq3_xxs.json"}, "cambios locales")):
            with self.subTest(kwargs=kwargs):
                git, _ = self.fake_git(**kwargs)
                with mock.patch.object(b, "git", side_effect=git), self.assertRaisesRegex(b.InstallError, message):
                    self.real_source_status(self.fork)

    # --- verify ----------------------------------------------------------------------------------------

    def touch(self, path, content=b"x"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def iq3_fixture(self, **changes):
        self.touch(self.term / ".venv/Scripts/python.exe")
        self.touch(self.term / "setup.py", b"from pathlib import Path\ndef whole_shard(p):\n    return Path(p).read_bytes().startswith(b'GGUF')\n")
        engine = self.touch(self.term / "engine/strata.exe")
        pack, mtp = self.data / "packs/iq3_xxs", self.data / "mtp/rt"
        for name in ("dense.bin", "index.txt", "native_experts.txt", "tokenizer/vocab.json", "tokenizer/merges.txt", "tokenizer/token_type.json"):
            self.touch(pack / name)
        self.touch(mtp / "experts.bin")
        first = self.touch(self.data / "models/IQ3_XXS/first.gguf", b"GGUF1")
        second = self.touch(self.data / "models/IQ3_XXS/second.gguf", b"GGUF2")
        cfg = dict(model_name="qwen3.8-flash-next-iq3_xxs", port=38181, host="127.0.0.1", cwd=str(self.term),
                   exe=str(engine), tokenizer=str(pack / "tokenizer"),
                   args=["--pack", str(pack), "--native", str(first), "--ple-gguf", str(second),
                         "--expert-profile", str(self.term / "data/expert-profile.bin"),
                         "--mtp", str(mtp), "--max-context", "131072", "--kv", "int8"])
        cfg.update(changes)
        self.cfg.write_text(json.dumps(cfg))
        self.batch.write_text('cd /d "' + str(self.term) + '"')
        return cfg

    def compact_fixture(self, **changes):
        self.touch(self.term / ".venv/Scripts/python.exe")
        models = self.data / "models/qwen4-35b-a3b"
        model = self.touch(models / "Qwen4-35B-A3B-Compact.strata")
        ple = self.touch(models / "Qwen4-35B-A3B-PLE-Q8_0.gguf")
        self.touch(models / "Qwen4-35B-A3B-PLE-Q4.gguf")
        mtp = self.touch(models / "Qwen4-35B-A3B-MTP.strata")
        tokenizer = self.data / "packs/qwen4-35b-a3b-compact/tokenizer"
        for name in ("vocab.json", "merges.txt", "token_type.json"):
            self.touch(tokenizer / name)
        cfg = dict(model_name="qwen4-35b-a3b-compact", port=38181, cwd=str(self.term),
                   exe="component:strata-q4-lite/strata-q4-lite", tokenizer=str(tokenizer), qwen4_mtp=str(mtp),
                   args=["--model", str(model), "--ple-gguf", str(ple), "--max-ctx", "131072", "--kv", "int8"])
        cfg.update(changes)
        self.ccfg.write_text(json.dumps(cfg))
        self.cbatch.write_text('cd /d "' + str(self.term) + '"')
        return cfg

    def test_verify_iq3_accepts_the_terminal_layout(self):
        self.iq3_fixture()
        self.assertEqual(b.verify(self.data, self.fork, IQ3)["model_name"], "qwen3.8-flash-next-iq3_xxs")

    def test_verify_accepts_a_config_without_host_because_the_server_defaults_to_loopback(self):
        for model, fixture in ((IQ3, self.iq3_fixture), (COMPACT, self.compact_fixture)):
            with self.subTest(model=model):
                fixture()
                path = self.term / b.PROFILES[model]["files"][0]
                cfg = json.loads(path.read_text())
                cfg.pop("host", None)
                path.write_text(json.dumps(cfg))
                self.assertEqual(b.verify(self.data, self.fork, model)["port"], 38181)

    def test_verify_iq3_rejects_old_layout_and_wrong_profile(self):
        old_engine = self.touch(self.fork / "engine/strata.exe")
        for change in ({"cwd": str(self.fork)}, {"exe": str(old_engine)}, {"port": 8080}, {"host": "0.0.0.0"},
                       {"api_key": "synthetic"}, {"model_name": "qwen4-35b-a3b-compact"}):
            with self.subTest(change=change):
                self.iq3_fixture(**change)
                with self.assertRaises(b.InstallError):
                    b.verify(self.data, self.fork, IQ3)
        args = self.iq3_fixture()["args"]
        for flag, bad in (("--max-context", "65536"), ("--expert-profile", str(self.base / "elsewhere.bin"))):
            with self.subTest(flag=flag):
                changed = list(args)
                changed[changed.index(flag) + 1] = bad
                self.iq3_fixture(args=changed)
                with self.assertRaises(b.InstallError):
                    b.verify(self.data, self.fork, IQ3)
        self.iq3_fixture()
        (self.data / "models/IQ3_XXS/second.gguf").write_bytes(b"truncated")
        with self.assertRaisesRegex(b.InstallError, "incompleto"):
            b.verify(self.data, self.fork, IQ3)

    def test_verify_compact_accepts_the_component_engine_and_both_ple_variants(self):
        cfg = self.compact_fixture()
        self.assertEqual(b.verify(self.data, self.fork, COMPACT)["exe"], "component:strata-q4-lite/strata-q4-lite")
        args = list(cfg["args"])
        args[args.index("--ple-gguf") + 1] = str(self.data / "models/qwen4-35b-a3b/Qwen4-35B-A3B-PLE-Q4.gguf")
        self.compact_fixture(args=args, host="127.0.0.1")
        b.verify(self.data, self.fork, COMPACT)
        without_mtp = self.compact_fixture()
        del without_mtp["qwen4_mtp"]
        self.ccfg.write_text(json.dumps(without_mtp))
        b.verify(self.data, self.fork, COMPACT)

    def test_verify_compact_rejects_wrong_engine_paths_context_and_private_keys(self):
        engine = self.touch(self.term / "engine/strata.exe")
        for change in ({"exe": str(engine)}, {"exe": "component:other/strata-q4-lite"}, {"port": 8080},
                       {"host": "0.0.0.0"}, {"model_name": "qwen4-35b-a3b-balanced"}, {"api_key": "synthetic"},
                       {"mcp_servers": {"x": 1}}, {"before_load": "cmd"}, {"cwd": str(self.fork)},
                       {"tokenizer": str(self.data / "packs/iq3_xxs/tokenizer")},
                       {"qwen4_mtp": str(self.base / "elsewhere/Qwen4-35B-A3B-MTP.strata")}):
            with self.subTest(change=change):
                self.compact_fixture(**change)
                with self.assertRaises(b.InstallError):
                    b.verify(self.data, self.fork, COMPACT)
        args = self.compact_fixture()["args"]
        balanced = self.touch(self.data / "models/qwen4-35b-a3b/Qwen4-35B-A3B-Balanced.strata")
        for flag, bad in (("--max-ctx", "65536"), ("--model", str(balanced)),
                          ("--ple-gguf", str(self.data / "models/qwen4-35b-a3b/Qwen4-35B-A3B-Compact.strata"))):
            with self.subTest(flag=flag):
                changed = list(args)
                changed[changed.index(flag) + 1] = bad
                self.compact_fixture(args=changed)
                with self.assertRaises(b.InstallError):
                    b.verify(self.data, self.fork, COMPACT)
        self.compact_fixture()
        (self.data / "models/qwen4-35b-a3b/Qwen4-35B-A3B-MTP.strata").write_bytes(b"")
        with self.assertRaises(b.InstallError):
            b.verify(self.data, self.fork, COMPACT)

    def test_relative_asset_paths_are_not_accepted(self):
        with self.assertRaises(b.InstallError):
            b.asset("relative.bin", self.data)

    # --- Gentle Shell ----------------------------------------------------------------------------------

    def test_gentle_configures_both_models_with_128k_and_high_thinking(self):
        result = b.gentle(self.data, self.agent)
        self.assertEqual(result["status"], "configured")
        settings = json.loads((self.agent / "settings.json").read_text())
        models = json.loads((self.agent / "models.json").read_text())
        entries = {m["id"]: m for m in models["providers"]["strata"]["models"]}
        self.assertEqual(set(entries), {"qwen3.8-flash-next-iq3_xxs", "qwen4-35b-a3b-compact"})
        for model_id, entry in entries.items():
            ref = "strata/" + model_id
            self.assertEqual((entry["contextWindow"], entry["maxTokens"], entry["reasoning"]), (131072, 8192, True))
            self.assertEqual(settings["compaction"]["modelOverrides"][ref], {"reserveTokens": 32768})
            self.assertEqual(settings["modelThinkingLevels"][ref], "high")
        self.assertEqual(models["providers"]["strata"]["baseUrl"], "http://127.0.0.1:38181/v1")
        self.assertEqual(b.gentle(self.data, self.agent)["status"], "unchanged")

    def test_gentle_adds_compact_next_to_an_existing_iq3_entry(self):
        existing = {"id": "qwen3.8-flash-next-iq3_xxs", "name": "qwen3.8-flash-strata", "custom": "kept"}
        (self.agent / "models.json").write_text(json.dumps({"providers": {"strata": {"models": [existing]}}}))
        b.gentle(self.data, self.agent)
        listed = json.loads((self.agent / "models.json").read_text())["providers"]["strata"]["models"]
        self.assertEqual([m["id"] for m in listed], ["qwen3.8-flash-next-iq3_xxs", "qwen4-35b-a3b-compact"])
        self.assertEqual(listed[0]["custom"], "kept")

    def test_gentle_duplicate_or_authenticated_compact_entry_is_not_replaced(self):
        for entries in ([{"id": "qwen4-35b-a3b-compact"}, {"id": "qwen4-35b-a3b-compact"}],
                        [{"id": "qwen4-35b-a3b-compact", "apiKey": "synthetic"}]):
            with self.subTest(entries=entries):
                original = json.dumps({"providers": {"strata": {"models": entries}}}).encode()
                (self.agent / "models.json").write_bytes(original)
                with self.assertRaises(b.InstallError):
                    b.gentle(self.data, self.agent)
                self.assertEqual((self.agent / "models.json").read_bytes(), original)

    def test_concurrent_gentle_edit_is_not_overwritten(self):
        for name in ("settings.json", "models.json"):
            (self.agent / name).write_bytes(b"{}")
        original = b.atomic_bytes
        def race(path, content):
            original(path, content)
            if path.name == "settings.json" and content != b"{}":
                (self.agent / "models.json").write_bytes(b'{"user":"concurrent edit"}')
        with mock.patch.object(b, "atomic_bytes", side_effect=race), self.assertRaises(b.InstallError):
            b.gentle(self.data, self.agent)
        self.assertEqual((self.agent / "settings.json").read_bytes(), b"{}")
        self.assertEqual((self.agent / "models.json").read_bytes(), b'{"user":"concurrent edit"}')

    def test_old_strata_extension_is_retargeted_not_registered_twice(self):
        old = str(self.base / "old-data/extensions/strata-compaction/index.ts")
        (self.agent / "settings.json").write_text(json.dumps({"extensions": ["other.ts", old, old]}))
        b.gentle(self.data, self.agent)
        entries = json.loads((self.agent / "settings.json").read_text())["extensions"]
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0], "other.ts")
        self.assertEqual(entries[1], str((self.data / "extensions/strata-compaction/index.ts").resolve()).replace("\\", "/"))

    def test_gentle_merge_preserves_other_models_settings_and_auth_files(self):
        settings = {"defaultThinkingLevel": "medium", "extensions": ["unrelated.ts"],
                    "compaction": {"keepRecentTokens": 123, "modelOverrides": {"other/model": {"reserveTokens": 1}}}}
        models = {"providers": {"other": {"models": [{"id": "other"}]}}}
        (self.agent / "settings.json").write_text(json.dumps(settings))
        (self.agent / "models.json").write_text(json.dumps(models))
        (self.agent / "auth.json").write_bytes(b"synthetic auth sentinel")
        first = b.gentle(self.data, self.agent)
        self.assertEqual(first["status"], "configured")
        after = json.loads((self.agent / "settings.json").read_text())
        self.assertEqual(after["defaultThinkingLevel"], "medium")
        self.assertEqual(after["compaction"]["keepRecentTokens"], 123)
        self.assertEqual(after["compaction"]["modelOverrides"]["other/model"], {"reserveTokens": 1})
        self.assertEqual(json.loads((self.agent / "models.json").read_text())["providers"]["other"], {"models": [{"id": "other"}]})
        self.assertEqual((self.agent / "auth.json").read_bytes(), b"synthetic auth sentinel")
        self.assertTrue(Path(first["backup"]).is_relative_to(self.agent))
        self.assertEqual(b.gentle(self.data, self.agent)["status"], "unchanged")

    def test_remote_or_authenticated_strata_provider_is_not_replaced(self):
        for provider in ({"baseUrl": "https://remote.invalid/v1"}, {"apiKey": "synthetic-custom-auth"}):
            with self.subTest(provider=provider):
                original = json.dumps({"providers": {"strata": provider}}).encode()
                (self.agent / "models.json").write_bytes(original)
                with self.assertRaises(b.InstallError):
                    b.gentle(self.data, self.agent)
                self.assertEqual((self.agent / "models.json").read_bytes(), original)
                self.assertFalse((self.agent / "settings.json").exists())

    def test_invalid_json_is_preserved(self):
        (self.agent / "settings.json").write_bytes(b"{broken")
        with self.assertRaises(b.InstallError):
            b.gentle(self.data, self.agent)
        self.assertEqual((self.agent / "settings.json").read_bytes(), b"{broken")

    def test_missing_gentle_does_not_create_an_application_profile(self):
        absent = self.base / "not-installed"
        self.assertEqual(b.gentle(self.data, absent)["status"], "absent")
        self.assertFalse(absent.exists())

    def test_failed_second_settings_write_rolls_back_first(self):
        for name in ("settings.json", "models.json"):
            (self.agent / name).write_bytes(b"{}")
        original = b.atomic_bytes
        def write(path, content):
            if path.name == "models.json":
                raise OSError("synthetic write failure")
            return original(path, content)
        with mock.patch.object(b, "atomic_bytes", side_effect=write), self.assertRaises(OSError):
            b.gentle(self.data, self.agent)
        for name in ("settings.json", "models.json"):
            self.assertEqual((self.agent / name).read_bytes(), b"{}")


@unittest.skipUnless(os.name == "nt", "Windows process containment")
class PowerShellBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ps-bootstrap-test-")
        self.base = Path(self.temp.name).resolve()
        self.addCleanup(self.cleanup)
        self.data = self.base / "data with spaces"
        (self.data / "install").mkdir(parents=True)
        self.state = self.data / ".install-state"
        self.state.mkdir()

    def cleanup(self):
        if not self.base.name.startswith("ps-bootstrap-test-"):
            raise RuntimeError("Unexpected cleanup path")
        self.temp.cleanup()

    @staticmethod
    def q(path):
        return "'" + str(path).replace("'", "''") + "'"

    def powershell(self, code, support=False):
        command = "$ErrorActionPreference='Stop'; . " + self.q(ROOT / "install/Instalar-Strata.ps1") + " -FunctionsOnly; "
        if support:
            command += ". " + self.q(ROOT / "start_model_qwen.ps1") + " -FunctionsOnly; "
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command + code],
                                capture_output=True, text=True, timeout=25, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout.strip()

    def test_install_subdirectory_resolves_the_correct_data_root(self):
        output = self.powershell("Get-InstallPaths " + self.q(self.data / "install") + " | ConvertTo-Json -Compress")
        result = json.loads(output)
        self.assertEqual(Path(result["Data"]), self.data)
        self.assertEqual(Path(result["Fork"]), self.base / "Strata")

    def test_cmd_metacharacters_are_refused_before_commands(self):
        output = self.powershell("try { Assert-InstallPath 'C:\\unsafe%path'; throw 'accepted' } catch { if ($_.Exception.Message -eq 'accepted') { throw }; 'refused' }")
        self.assertEqual(output, "refused")

    def test_owned_process_propagates_failure_and_handles_spaces(self):
        code = "Invoke-InstallCommand " + self.q(sys.executable) + " @('-c','import sys;print(123);sys.exit(7)') " + self.q(self.data) + " " + self.q(self.state) + " | ConvertTo-Json -Compress"
        result = json.loads(self.powershell(code, support=True))
        self.assertEqual(result["Code"], 7)
        self.assertEqual(result["Text"], "123")

    def test_double_click_wrapper_resolves_its_ps_in_a_path_with_spaces(self):
        for name in ("Instalar.bat", "Instalar-Strata.ps1"):
            shutil.copyfile(ROOT / "install" / name, self.data / "install" / name)
        code = "Invoke-InstallCommand " + self.q(self.data / "install/Instalar.bat") + " @('-FunctionsOnly') " + self.q(self.data) + " " + self.q(self.state) + " | ConvertTo-Json -Compress"
        result = json.loads(self.powershell(code, support=True))
        self.assertEqual(result["Code"], 0)

    def test_foreign_repo_is_refused_without_mutating_it(self):
        code = "function Invoke-InstallGit { param($Git,$Root,$GitArguments,$State); if ($GitArguments[0] -eq 'rev-parse') { return [pscustomobject]@{Text=$Root} }; return [pscustomobject]@{Text='https://github.com/other/repo.git'} }; try { Assert-InstallRepository 'mock' " + self.q(self.data) + " " + self.q(self.state) + "; throw 'accepted' } catch { if ($_.Exception.Message -eq 'accepted') { throw }; 'refused' }"
        self.assertEqual(self.powershell(code), "refused")

    def test_data_first_clone_uses_confirmed_fork_branch_and_atomic_destination(self):
        fork = self.base / "Strata"
        code = r"""
function Invoke-InstallCommand {
    param($Executable,$Arguments,$Directory,$State)
    if ($Arguments[0] -ne 'clone' -or $Arguments[2] -ne 'qwen4-local' -or
        $Arguments[4] -ne 'https://github.com/daandradec/Strata.git') { throw 'wrong clone' }
    $target = $Arguments[5]
    New-Item -ItemType Directory -Path (Join-Path $target 'terminal') -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $target 'terminal\bootstrap_setup.py'),'mock protocol')
    return [pscustomobject]@{Code=0; Text=''; ErrorLog='mock'}
}
function Invoke-InstallGit {
    param($Git,$Root,$GitArguments,$State,$AllowFailure)
    $text = switch ($GitArguments[0]) {
        'rev-parse' { $Root }
        'remote' { 'https://github.com/daandradec/Strata.git' }
        'branch' { 'qwen4-local' }
        'ls-files' { if ($GitArguments -notcontains 'terminal/setup.py' -or $GitArguments -notcontains 'terminal/bootstrap_setup.py') { throw 'wrong entry points' }; '' }
        default { '' }
    }
    return [pscustomobject]@{Code=0; Text=$text}
}
"""
        code += "Ensure-InstallFork 'mock-git' " + self.q(fork) + " " + self.q(self.state) + "; 'cloned'"
        self.assertEqual(self.powershell(code), "cloned")
        self.assertTrue((fork / "terminal/bootstrap_setup.py").is_file())

    def test_generated_terminal_configs_are_the_only_allowed_local_changes(self):
        template = "function Invoke-InstallGit {{ param($Git,$Root,$GitArguments,$State); $text = switch ($GitArguments[0]) {{ 'rev-parse' {{ $Root }} 'remote' {{ 'https://github.com/daandradec/Strata.git' }} 'diff' {{ '{changed}' }} default {{ '' }} }}; return [pscustomobject]@{{Text=$text}} }}; try {{ Assert-InstallRepository 'mock' " + self.q(self.data) + " " + self.q(self.state) + "; 'accepted' }} catch {{ 'refused' }}"
        for changed, expected in (("terminal/strata-qwen4-35b-a3b-compact.json", "accepted"),
                                  ("terminal/run-iq3_xxs.bat", "accepted"),
                                  ("terminal/setup.py", "refused")):
            with self.subTest(changed=changed):
                self.assertEqual(self.powershell(template.format(changed=changed)), expected)

    def test_complete_entry_in_disposable_repo_installs_once_without_real_setup(self):
        # A real temporary Git checkout and private Python exercise the whole PS ->
        # worker -> CLI protocol. The setup implementation itself is deliberately a
        # tiny fake: all assets are bytes in this fixture, never GPU/model packages.
        fork = self.base / "Strata"
        terminal = fork / "terminal"
        terminal.mkdir(parents=True)
        (terminal / "bootstrap_setup.py").write_text("PROTOCOL = 2\n")
        (fork / "START-HERE.bat").write_text("@exit /b 99\n")
        (fork / ".gitignore").write_text("/terminal/.venv/\n/terminal/engine/\n__pycache__/\n/terminal/strata-*.json\n/terminal/run-*.bat\n")
        source = '''
import hashlib,json,sys
from pathlib import Path
def whole_shard(path):
    return Path(path).read_bytes().startswith(b'GGUF')
def touch(path,content=b'x'):
    path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(content);return path
def main():
    root=Path(__file__).resolve().parent
    data=Path(sys.argv[sys.argv.index('--data-dir')+1])
    model=sys.argv[sys.argv.index('--bootstrap-model')+1] if '--bootstrap-model' in sys.argv else 'IQ3_XXS'
    if '--bootstrap-check' in sys.argv:
        print(json.dumps(dict(protocol=2,transactional_config=True,ok=True,errors=[],model=model,context=131072,port=38181)));return
    assert '--bootstrap-install' in sys.argv
    count=root/('install-calls-'+model+'.txt')
    count.write_text(str(int(count.read_text())+1) if count.exists() else '1')
    if model=='IQ3_XXS':
        pack=data/'packs/iq3_xxs'; tok=pack/'tokenizer'
        for name in ('dense.bin','index.txt','native_experts.txt'):touch(pack/name)
        for name in ('vocab.json','merges.txt','token_type.json'):touch(tok/name)
        mtp=data/'mtp/rt';touch(mtp/'experts.bin')
        first=touch(data/'models/IQ3_XXS/first.gguf',b'GGUFsynthetic');second=touch(data/'models/IQ3_XXS/second.gguf',b'GGUFsynthetic')
        engine=touch(root/'engine/strata.exe',b'fake engine')
        cfg=dict(model_name='qwen3.8-flash-next-iq3_xxs',port=38181,host='127.0.0.1',cwd=str(root),
                 exe=str(engine),tokenizer=str(tok),args=['--max-context','131072','--pack',str(pack),
                 '--native',str(first),'--ple-gguf',str(second),'--mtp',str(mtp)])
        names=('strata-iq3_xxs.json','run-iq3_xxs.bat')
    else:
        models=data/'models/qwen4-35b-a3b'; tok=data/'packs/qwen4-35b-a3b-compact/tokenizer'
        for name in ('vocab.json','merges.txt','token_type.json'):touch(tok/name)
        weights=touch(models/'Qwen4-35B-A3B-Compact.strata');ple=touch(models/'Qwen4-35B-A3B-PLE-Q8_0.gguf')
        mtp=touch(models/'Qwen4-35B-A3B-MTP.strata')
        cfg=dict(model_name='qwen4-35b-a3b-compact',port=38181,host='127.0.0.1',cwd=str(root),
                 exe='component:strata-q4-lite/strata-q4-lite',tokenizer=str(tok),qwen4_mtp=str(mtp),
                 args=['--model',str(weights),'--ple-gguf',str(ple),'--max-ctx','131072'])
        names=('strata-qwen4-35b-a3b-compact.json','run-qwen4-35b-a3b-compact.bat')
    journal=data/'.install-state/pending.json'
    record=json.loads(journal.read_text())
    assert record['protocol']==2 and record['fork_dir']==str(root.parent) and record['data_dir']==str(data.resolve())
    for path,content in ((root/names[0],json.dumps(cfg).encode()),(root/names[1],('fake batch '+str(root)).encode())):
        record['expected'][path.name]=hashlib.sha256(content).hexdigest()
        journal.write_text(json.dumps(record))
        path.write_bytes(content)
if __name__=='__main__':main()
'''
        (terminal / "setup.py").write_text(source)
        def git(*args):
            subprocess.run(["git", "-C", str(fork), *args], check=True, capture_output=True)
        git("init", "--quiet", "--initial-branch=qwen4-local")
        git("add", ".")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "--quiet", "-m", "fixture")
        git("remote", "add", "origin", "https://github.com/daandradec/Strata.git")
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(terminal / ".venv")], check=True, capture_output=True)
        for name in ("Instalar-Strata.ps1", "bootstrap.py"):
            shutil.copyfile(ROOT / "install" / name, self.data / "install" / name)
        shutil.copyfile(ROOT / "start_model_qwen.ps1", self.data / "start_model_qwen.ps1")
        ext = self.data / "extensions/strata-compaction/index.ts"
        ext.parent.mkdir(parents=True)
        ext.write_text("synthetic extension")
        for attempt in range(2):
            result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                                     str(self.data / "install/Instalar-Strata.ps1"), "-SinGentleShell"],
                                    capture_output=True, text=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
            details = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in self.state.glob("*.log")) if result.returncode else ""
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr + details)
            self.assertIn("Listo.", result.stdout)
            self.assertIn("-Model qwen38", result.stdout)
        for model in ("IQ3_XXS", "Compact"):
            self.assertEqual((terminal / ("install-calls-" + model + ".txt")).read_text(), "1")
        receipt = json.loads((self.state / "installed.json").read_text())
        self.assertEqual(receipt["protocol"], 2)
        self.assertEqual(len(receipt["generated"]), 4)


if __name__ == "__main__":
    unittest.main()
