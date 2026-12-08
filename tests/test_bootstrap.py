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


UD, IQ3, COMPACT = "UD-Q4_K_XL", "IQ3_XXS", "Compact"
MODELS = (UD, COMPACT, IQ3)
ALL = ("all",)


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
        self.files = {model: tuple(self.term / name for name in b.PROFILES[model]["files"]) for model in MODELS}
        self.cfg, self.batch = self.files[IQ3]
        self.ccfg, self.cbatch = self.files[COMPACT]
        self.ucfg, self.ubatch = self.files[UD]
        for path in self.all_files():
            path.write_bytes(b"old template " + path.name.encode())
        self.ready = {model: False for model in MODELS}
        self.hardware = {model: [] for model in MODELS}
        self.calls = []
        self.journals = []
        self.real_source_status = b.source_status
        self.source = mock.patch.object(b, "source_status", return_value=("synthetic-commit", [], set(b.GENERATED)))
        self.source.start()
        self.addCleanup(self.source.stop)

    def all_files(self):
        return tuple(path for model in MODELS for path in self.files[model])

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

    def pending(self, protocol=2, backup="a"):
        state = self.data / ".install-state"
        state.mkdir(exist_ok=True)
        backup = state / ("config-backup-" + backup * 32)
        backup.mkdir()
        before = {}
        for path in self.all_files():
            content = path.read_bytes()
            (backup / path.name).write_bytes(content)
            before[path.name] = b.digest(path)
        b.atomic_bytes(state / "pending.json", b.encoded(dict(protocol=protocol,fork_commit="synthetic-commit",
                       fork_dir=str(self.fork.resolve()),data_dir=str(self.data.resolve()),
                       backup=backup.name,before=before,expected={})))
        return state

    def prepare(self, runner=None, verifier=None, models=None):
        options = {} if models is None else {"models": models}
        return b.prepare(self.data, self.fork, runner=runner or self.runner, verifier=verifier or self.verifier, **options)

    def installs(self):
        return [self.model_of(c) for c in self.calls if "--bootstrap-install" in c]

    def receipt(self):
        return b.json_read(self.data / ".install-state/installed.json")

    # --- model selection --------------------------------------------------------------------------------

    def test_profiles_order_and_generated_files_include_ud_first(self):
        self.assertEqual(b.ORDER, (UD, COMPACT, IQ3))
        self.assertEqual(b.DEFAULT_MODEL, UD)
        self.assertEqual(b.PROFILES[UD]["label"], "Qwen4 UD-Q4_K_XL")
        self.assertEqual(b.PROFILES[UD]["model"], "qwen4-35b-a3b-ud-q4_k_xl")
        self.assertEqual(b.GENERATED, ("strata-qwen4-35b-a3b-ud-q4_k_xl.json", "run-qwen4-35b-a3b-ud-q4_k_xl.bat",
                                       "strata-qwen4-35b-a3b-compact.json", "run-qwen4-35b-a3b-compact.bat",
                                       "strata-iq3_xxs.json", "run-iq3_xxs.bat"))

    def test_default_prepare_installs_only_ud(self):
        before = {p: p.read_bytes() for p in (*self.files[COMPACT], *self.files[IQ3])}
        result = self.prepare()
        self.assertEqual(result["profiles"], {UD: "installed"})
        self.assertEqual(result["skipped"], {})
        self.assertEqual([("--bootstrap-check" in c, self.model_of(c)) for c in self.calls], [(True, UD), (False, UD)])
        self.assertIn("Qwen4 UD-Q4_K_XL: instalado", result["message"])
        self.assertEqual(set(self.receipt()["generated"]), {p.name for p in self.files[UD]})
        self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_select_models_maps_single_values_all_and_default(self):
        for values, expected in ((None, (UD,)), ([], (UD,)), ([UD], (UD,)), ([COMPACT], (COMPACT,)),
                                 ([IQ3], (IQ3,)), (["all"], (UD, COMPACT, IQ3)), ([IQ3, UD], (UD, IQ3)),
                                 ([COMPACT, COMPACT], (COMPACT,))):
            with self.subTest(values=values):
                self.assertEqual(b.select_models(values), expected)
        with self.assertRaises(b.InstallError):
            b.select_models(["Balanced"])

    def test_cli_model_option_reaches_prepare_and_gentle(self):
        cases = (([], (UD,)), (["--model", "Compact"], (COMPACT,)), (["--model", "IQ3_XXS"], (IQ3,)),
                 (["--model", "UD-Q4_K_XL"], (UD,)), (["--model", "all"], (UD, COMPACT, IQ3)),
                 (["--model", "IQ3_XXS", "--model", "UD-Q4_K_XL"], (UD, IQ3)))
        for extra, expected in cases:
            for action, other in (("prepare", "--strata-dir"), ("gentle", "--agent-dir")):
                with self.subTest(action=action, extra=extra):
                    argv = ["bootstrap.py", action, "--data-dir", "d", other, "x", *extra]
                    with mock.patch.object(sys, "argv", argv), \
                         mock.patch.object(b, action, return_value={"status": "ok"}) as called, \
                         mock.patch("builtins.print"):
                        self.assertEqual(b.main(), 0)
                    self.assertEqual(called.call_args.kwargs["models"], expected)
        with mock.patch.object(sys, "argv", ["bootstrap.py", "prepare", "--data-dir", "d", "--strata-dir", "x", "--model", "Balanced"]), \
             mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            b.main()

    def test_single_model_failing_its_check_is_an_error_without_install(self):
        for model in MODELS:
            with self.subTest(model=model):
                self.calls.clear()
                self.hardware = {m: ["synthetic RAM " + m] for m in MODELS}
                before = {p: p.read_bytes() for p in self.all_files()}
                with self.assertRaisesRegex(b.InstallError, "^No se instalo " + b.PROFILES[model]["label"] + ": synthetic RAM " + model):
                    self.prepare(models=[model])
                self.assertEqual(self.installs(), [])
                self.assertEqual(len(self.calls), 1)
                self.assertEqual({p: p.read_bytes() for p in before}, before)
                self.assertFalse((self.data / ".install-state/installed.json").exists())

    def test_single_model_install_failure_is_an_error_and_rolls_back(self):
        before = {p: p.read_bytes() for p in self.all_files()}
        def fail(*args, **kwargs):
            result = self.runner(*args, **kwargs)
            if "--bootstrap-install" in args[0]:
                result.returncode = 7
            return result
        with self.assertRaisesRegex(b.InstallError, "^No se instalo Qwen4 UD-Q4_K_XL: El instalador de Qwen4 UD-Q4_K_XL fallo"):
            self.prepare(runner=fail)
        self.assertEqual(self.installs(), [UD])
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        self.assertFalse((self.data / ".install-state/installed.json").exists())
        self.assertFalse((self.data / ".install-state/pending.json").exists())

    def test_single_personalized_model_is_an_error_not_a_skip(self):
        b.source_status.return_value = ("synthetic-commit", [], set())
        before = self.ccfg.read_bytes()
        with self.assertRaisesRegex(b.InstallError, "^No se instalo Qwen4 Compact: .*personalizada"):
            self.prepare(models=[COMPACT])
        self.assertEqual(self.installs(), [])
        self.assertEqual(self.ccfg.read_bytes(), before)

    # --- prepare: all profiles (todos) -----------------------------------------------------------------

    def test_clean_first_install_of_all_installs_every_profile_in_order_and_never_starts(self):
        result = self.prepare(models=ALL)
        self.assertEqual(result["status"], "installed")
        self.assertEqual(result["profiles"], {UD: "installed", COMPACT: "installed", IQ3: "installed"})
        self.assertEqual(list(result["profiles"]), [UD, COMPACT, IQ3])
        self.assertEqual(result["skipped"], {})
        self.assertEqual([("--bootstrap-check" in c, self.model_of(c)) for c in self.calls],
                         [(True, UD), (False, UD), (True, COMPACT), (False, COMPACT), (True, IQ3), (False, IQ3)])
        for command in self.calls:
            self.assertEqual(command[1], str(self.term / "setup.py"))
            self.assertEqual(command[command.index("--data-dir") + 1], str(self.data))
            self.assertNotIn("--yes", command)
        self.assertIn("NO se inicio", result["message"])
        receipt = self.receipt()
        self.assertEqual(receipt["protocol"], 2)
        self.assertEqual(set(receipt["generated"]), set(b.GENERATED))
        self.assertEqual(receipt["generated"][self.ccfg.name], b.digest(self.ccfg))
        self.assertEqual(receipt["generated"][self.ucfg.name], b.digest(self.ucfg))
        self.assertFalse((self.data / ".install-state/pending.json").exists())

    def test_journal_is_protocol_2_with_checkout_fork_dir_and_terminal_file_names(self):
        self.prepare(models=ALL)
        self.assertEqual(len(self.journals), 3)
        for journal in self.journals:
            self.assertEqual(journal["protocol"], 2)
            self.assertEqual(journal["fork_dir"], str(self.fork.resolve()))
            self.assertEqual(journal["data_dir"], str(self.data.resolve()))
            self.assertEqual(set(journal["before"]), set(b.GENERATED))
            self.assertEqual(journal["expected"], {})
        self.assertFalse((self.fork / "strata-iq3_xxs.json").exists())

    def test_second_run_reuses_all_without_another_install(self):
        self.prepare(models=ALL)
        self.calls.clear()
        result = self.prepare(models=ALL)
        self.assertEqual(result["status"], "reused")
        self.assertEqual(result["profiles"], {UD: "reused", COMPACT: "reused", IQ3: "reused"})
        self.assertEqual(self.installs(), [])
        self.assertEqual(len(self.calls), 3)

    def test_profile_failing_its_check_is_skipped_and_the_others_are_installed(self):
        self.hardware[COMPACT] = ["synthetic VRAM error"]
        before = self.ccfg.read_bytes()
        result = self.prepare(models=ALL)
        self.assertEqual(result["status"], "installed")
        self.assertEqual(result["profiles"], {UD: "installed", IQ3: "installed"})
        self.assertEqual(result["skipped"], {COMPACT: ["synthetic VRAM error"]})
        self.assertIn("Qwen4 Compact: omitido (synthetic VRAM error)", result["message"])
        self.assertEqual(self.installs(), [UD, IQ3])
        self.assertEqual(self.ccfg.read_bytes(), before)
        self.assertNotIn(self.ccfg.name, self.receipt()["generated"])

    def test_all_with_ud_failing_does_not_block_the_others(self):
        self.hardware[UD] = ["synthetic RAM error"]
        before = self.ucfg.read_bytes()
        result = self.prepare(models=ALL)
        self.assertEqual(result["profiles"], {COMPACT: "installed", IQ3: "installed"})
        self.assertEqual(result["skipped"], {UD: ["synthetic RAM error"]})
        self.assertEqual(self.installs(), [COMPACT, IQ3])
        self.assertEqual(self.ucfg.read_bytes(), before)

    def test_no_profile_passing_is_an_error_and_preserves_files(self):
        self.hardware = {UD: ["RAM UD"], IQ3: ["RAM IQ3"], COMPACT: ["VRAM Compact"]}
        before = {p: p.read_bytes() for p in self.all_files()}
        with self.assertRaisesRegex(b.InstallError, "RAM IQ3") as caught:
            self.prepare(models=ALL)
        self.assertIn("VRAM Compact", str(caught.exception))
        self.assertIn("RAM UD", str(caught.exception))
        self.assertEqual(len(self.calls), 3)
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        self.assertFalse((self.data / ".install-state/installed.json").exists())

    def test_later_compact_install_keeps_other_ownership_in_the_receipt(self):
        self.hardware[COMPACT] = ["not yet"]
        self.prepare(models=ALL)
        self.hardware[COMPACT] = []
        self.calls.clear()
        result = self.prepare(models=ALL)
        self.assertEqual(result["profiles"], {UD: "reused", COMPACT: "installed", IQ3: "reused"})
        generated = self.receipt()["generated"]
        for path in (self.cfg, self.ccfg, self.ucfg):
            self.assertEqual(generated[path.name], b.digest(path))

    def test_single_model_run_keeps_ownership_of_previously_installed_profiles(self):
        self.prepare()
        self.prepare(models=[COMPACT])
        generated = self.receipt()["generated"]
        self.assertEqual(set(generated), {p.name for p in (*self.files[UD], *self.files[COMPACT])})

    def test_old_protocol_diagnostic_is_refused_before_install(self):
        runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, b'{"protocol":1,"transactional_config":true,"ok":true,"errors":[]}'))
        with self.assertRaisesRegex(b.InstallError, "protocolo"):
            self.prepare(runner=runner)
        self.assertEqual(runner.call_count, 1)

    def test_diagnostic_for_another_profile_or_context_is_refused(self):
        for change in ({"model": "Balanced"}, {"model": IQ3}, {"context": 65536}, {"port": 8080}):
            with self.subTest(change=change):
                report = {"protocol": 2, "transactional_config": True, "ok": True, "errors": [],
                          "model": UD, "context": 131072, "port": 38181, **change}
                runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps(report).encode()))
                with self.assertRaises(b.InstallError):
                    self.prepare(runner=runner)
                self.assertEqual(runner.call_count, 1)

    def test_invalid_diagnostic_is_not_success(self):
        runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, b'not json'))
        with self.assertRaises(b.InstallError):
            self.prepare(runner=runner)
        self.assertEqual(runner.call_count, 1)

    def test_setup_failure_of_every_profile_restores_original_config_and_does_not_record_success(self):
        before = {p: p.read_bytes() for p in self.all_files()}
        def fail(*args, **kwargs):
            result = self.runner(*args, **kwargs)
            if "--bootstrap-install" in args[0]:
                result.returncode = 7
            return result
        with self.assertRaisesRegex(b.InstallError, "^No se instalo ningun perfil"):
            self.prepare(runner=fail, models=ALL)
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        self.assertFalse((self.data / ".install-state/installed.json").exists())
        self.assertFalse((self.data / ".install-state/pending.json").exists())

    def test_failed_iq3_install_is_rolled_back_and_the_others_still_install(self):
        before = {p: p.read_bytes() for p in self.files[IQ3]}
        def fail_iq3(command, cwd, state, label, capture=False):
            result = self.runner(command, cwd, state, label, capture)
            if "--bootstrap-install" in command and self.model_of(command) == IQ3:
                result.returncode = 7
            return result
        result = self.prepare(runner=fail_iq3, models=ALL)
        self.assertEqual(result["profiles"], {UD: "installed", COMPACT: "installed"})
        self.assertIn(IQ3, result["skipped"])
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        self.assertEqual(set(self.receipt()["generated"]), {p.name for p in (*self.files[UD], *self.files[COMPACT])})
        self.assertFalse((self.data / ".install-state/pending.json").exists())

    def test_every_profile_failing_names_the_run_and_each_reason(self):
        self.hardware = {UD: ["RAM UD"], IQ3: ["RAM IQ3"], COMPACT: ["VRAM Compact"]}
        with self.assertRaisesRegex(b.InstallError, r"^No se instalo ningun perfil: Qwen4 UD-Q4_K_XL: RAM UD \| Qwen4 Compact: VRAM Compact \| Qwen3.8 IQ3_XXS: RAM IQ3"):
            self.prepare(models=ALL)

    def test_success_exit_without_assets_is_not_success(self):
        def invalid(*args, **kwargs):
            result = self.runner(*args, **kwargs)
            self.ready = {model: False for model in MODELS}
            return result
        with self.assertRaises(b.InstallError):
            self.prepare(runner=invalid)
        self.assertFalse((self.data / ".install-state/installed.json").exists())

    def test_user_config_changes_are_not_overwritten_for_repair(self):
        self.prepare(models=ALL)
        self.ready[COMPACT] = False
        self.ccfg.write_bytes(b'{"user":"changed after install"}')
        b.source_status.return_value = ("synthetic-commit", [self.ccfg.name], set(b.GENERATED))
        self.calls.clear()
        result = self.prepare(models=ALL)
        self.assertEqual(result["profiles"], {UD: "reused", IQ3: "reused"})
        self.assertIn("personalizada", result["skipped"][COMPACT][0])
        self.assertEqual(self.installs(), [])
        self.assertIn(b"changed after install", self.ccfg.read_bytes())

    def test_unowned_personalized_profile_does_not_block_the_others(self):
        b.source_status.return_value = ("synthetic-commit", [], set())
        for p in (*self.files[COMPACT], *self.files[UD]):
            p.unlink()
        before = self.cfg.read_bytes()
        result = self.prepare(models=ALL)
        self.assertEqual(result["profiles"], {UD: "installed", COMPACT: "installed"})
        self.assertIn("personalizada", result["skipped"][IQ3][0])
        self.assertIn("omitido", result["message"])
        self.assertEqual(self.installs(), [UD, COMPACT])
        self.assertEqual(self.cfg.read_bytes(), before)

    def test_owned_config_can_be_repaired_after_missing_asset(self):
        self.prepare(models=ALL)
        self.ready[IQ3] = False
        self.calls.clear()
        result = self.prepare(models=ALL)
        self.assertEqual(result["profiles"], {UD: "reused", COMPACT: "reused", IQ3: "installed"})

    def test_ignored_generated_user_config_is_protected_by_receipt_not_only_git(self):
        self.prepare(models=ALL)
        self.ready[IQ3] = False
        b.source_status.return_value = ("synthetic-commit", [], set())
        self.cfg.write_bytes(b'{"user":"untracked personalization"}')
        result = self.prepare(models=ALL)
        self.assertEqual(result["profiles"], {UD: "reused", COMPACT: "reused"})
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
        self.hardware = {model: ["stop"] for model in MODELS}
        with self.assertRaises(b.InstallError):
            self.prepare()
        self.assertEqual(self.cfg.read_bytes(), original)
        self.assertFalse((state / "pending.json").exists())

    def test_journal_written_before_ud_existed_is_still_recovered(self):
        state = self.pending()
        record = b.json_read(state / "pending.json")
        for path in self.files[UD]:
            del record["before"][path.name]
        b.atomic_bytes(state / "pending.json", b.encoded(record))
        original = self.ccfg.read_bytes()
        self.recorded_write(self.ccfg, b'{"half":"killed"}')
        self.hardware = {model: ["stop"] for model in MODELS}
        with self.assertRaises(b.InstallError):
            self.prepare()
        self.assertEqual(self.ccfg.read_bytes(), original)
        self.assertFalse((state / "pending.json").exists())

    def test_protocol_1_journal_from_the_old_installer_is_not_recovered(self):
        state = self.pending(protocol=1)
        with self.assertRaisesRegex(b.InstallError, "otra version"):
            self.prepare()
        self.assertTrue((state / "pending.json").exists())
        self.assertEqual(self.calls, [])

    def test_recovery_errors_name_the_journal_and_what_to_do(self):
        # R4-001: a journal another installer revision cannot use must name the exact file and the way out.
        def unknown_name(record):
            record["before"]["strata-future-profile.json"] = None
        def bad_backup(record):
            record["backup"] = "../elsewhere"
        def other_version(record):
            record["protocol"] = 1
        def modified_backup(record):
            (self.data / ".install-state" / record["backup"] / self.ccfg.name).write_bytes(b"tampered")
            self.recorded_write(self.ccfg, b'{"half":"killed"}')
        def personal_edit(record):
            self.recorded_write(self.cfg, b'{"generated":"before kill"}')
            self.cfg.write_bytes(b'{"user":"edited after kill"}')
        for backup, (change, reason) in zip("abcde", ((other_version, "otra version"), (bad_backup, "no es valido"), (unknown_name, "incompleto"),
                               (modified_backup, "respaldo fue modificado"), (personal_edit, "cambios personales"))):
            with self.subTest(reason=reason):
                for path in self.all_files():
                    path.write_bytes(b"old template " + path.name.encode())
                self.calls.clear()
                journal = self.pending(backup=backup) / "pending.json"
                record = b.json_read(journal)
                change(record)
                # change() may journal writes on disk ("expected"); keep those and apply its other edits.
                current = b.json_read(journal)
                current.update({key: item for key, item in record.items() if key != "expected"})
                b.atomic_bytes(journal, b.encoded(current))
                before = journal.read_bytes()
                with self.assertRaises(b.InstallError) as raised:
                    self.prepare()
                message = str(raised.exception)
                self.assertIn(reason, message)
                self.assertIn(str(journal), message)
                older = "Revisa o borra " + str(journal) + " si volviste a una version anterior del instalador"
                keep = "No borres " + str(journal) + ": recupera los demas archivos al volver a ejecutar el instalador"
                if reason in ("respaldo fue modificado", "cambios personales"):
                    # R3-001: a file the user (or something else) changed after the cut: fix that file, keep the journal.
                    self.assertIn(keep, message)
                    self.assertNotIn("borra", message.replace("No borres", ""))
                else:
                    self.assertIn(older, message)
                self.assertEqual(journal.read_bytes(), before)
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
        self.assertEqual(self.prepare(models=[COMPACT])["profiles"], {COMPACT: "reused"})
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

    def ud_fixture(self, **changes):
        self.touch(self.term / ".venv/Scripts/python.exe")
        models = self.data / "models/qwen4-35b-a3b"
        trunk = self.touch(models / "trunk40.gguf")
        ple = self.touch(models / "Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf")
        mmproj = self.touch(models / "mmproj-BF16.gguf")
        mtp = models / "mtp-rt"
        self.touch(mtp / "experts.bin")
        pack = self.data / "packs/qwen4-35b-a3b-ud-q4_k_xl"
        for name in ("vocab.json", "merges.txt", "token_type.json"):
            self.touch(pack / "tokenizer" / name)
        cfg = dict(model_name="qwen4-35b-a3b-ud-q4_k_xl", port=38181, host="127.0.0.1", cwd=str(self.term),
                   exe="component:strata-q4-lite", tokenizer=str(pack / "tokenizer"), qwen4_mtp=str(mtp),
                   vision={"exe": str(self.base / "components/strata-vision.exe"), "mmproj": str(mmproj),
                           "model": str(trunk), "gpu": False},
                   args=["--pack", str(pack), "--native", str(trunk), "--native-dense-gguf", str(trunk),
                         "--ple-gguf", str(ple), "--expert-profile", str(models / "expert-profile-40x256.bin"),
                         "--kv", "int8", "--vision", "--max-context", "131072"])
        cfg.update(changes)
        self.ucfg.write_text(json.dumps(cfg))
        self.ubatch.write_text('cd /d "' + str(self.term) + '"')
        return cfg

    def test_verify_ud_accepts_the_fork_shape(self):
        cfg = self.ud_fixture()
        self.assertEqual(b.verify(self.data, self.fork, UD)["model_name"], "qwen4-35b-a3b-ud-q4_k_xl")
        self.ud_fixture(exe="component:strata-q4-lite/strata-q4-lite")
        b.verify(self.data, self.fork, UD)
        minimal = dict(cfg)
        for key in ("host", "qwen4_mtp", "vision"):
            del minimal[key]
        self.ucfg.write_text(json.dumps(minimal))
        self.assertEqual(b.verify(self.data, self.fork, UD)["port"], 38181)

    def setup_generated_ud(self, sep, context="262144"):
        """Exact key set and argument order that the fork's setup writes for UD-Q4_K_XL (no host)."""
        def p(path):
            return str(path).replace("\\", "/") if sep == "/" else str(path)
        self.touch(self.term / ".venv/Scripts/python.exe")
        models, pack = self.data / "models/qwen4-35b-a3b", self.data / "packs/qwen4-35b-a3b-ud-q4_k_xl"
        trunk = self.touch(models / "trunk40.gguf")
        self.touch(models / "Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf")
        self.touch(models / "mmproj-BF16.gguf")
        self.touch(models / "expert-profile-40x256.bin")
        self.touch(models / "mtp-rt/experts.bin")
        for name in ("vocab.json", "merges.txt", "token_type.json"):
            self.touch(pack / "tokenizer" / name)
        cfg = {
            "exe": "component:strata-q4-lite",
            "args": ["--pack", p(pack), "--native", p(trunk), "--native-dense-gguf", p(trunk),
                     "--ple-gguf", p(models / "Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf"),
                     "--expert-profile", p(models / "expert-profile-40x256.bin"), "--expert-cache", "auto",
                     "--prefill", "4096", "--vram-reserve-mib", "512", "--kv", "int8", "--vision", "--spec", "2",
                     "--max-context", context, "--kv-resident", "16384"],
            "model_name": "qwen4-35b-a3b-ud-q4_k_xl",
            "port": 38181,
            "cwd": p(self.term),
            "tokenizer": p(pack / "tokenizer"),
            "qwen4_mtp": p(models / "mtp-rt"),
            "qwen4_mtp_mode": "on",
            "drafting": "off",
            "thinking": "on",
            "vision": {"exe": p(self.base / "LocalAppData/Strata/components/strata-vision/strata-vision.exe"),
                       "mmproj": p(models / "mmproj-BF16.gguf"), "model": p(trunk), "gpu": False,
                       "max_tokens": 300, "threads": 12},
        }
        self.ucfg.write_text(json.dumps(cfg, indent=2))
        self.ubatch.write_text('cd /d "' + str(self.term) + '"')
        return cfg

    def test_verify_ud_accepts_the_config_shape_setup_generates(self):
        # R3-001: the real generated shape (extra keys/flags, no host, 262144 or the launchers' 131072).
        for sep in ("/", os.sep):
            for context in ("262144", "131072"):
                with self.subTest(sep=sep, context=context):
                    cfg = self.setup_generated_ud(sep, context)
                    self.assertNotIn("host", cfg)
                    self.assertEqual(b.verify(self.data, self.fork, UD), cfg)

    def test_verify_ud_rejects_non_loopback_host_and_foreign_shapes(self):
        models = self.data / "models/qwen4-35b-a3b"
        compact = self.touch(models / "Qwen4-35B-A3B-Compact.strata")
        elsewhere = self.touch(self.base / "elsewhere/trunk40.gguf")
        for change in ({"host": "0.0.0.0"}, {"host": "192.168.1.5"}, {"port": 8080},
                       {"model_name": "qwen4-35b-a3b-compact"}, {"exe": "component:other"},
                       {"exe": str(self.touch(self.term / "engine/strata.exe"))}, {"api_key": "synthetic"},
                       {"before_load": "cmd"}, {"cwd": str(self.fork)},
                       {"tokenizer": str(self.data / "packs/qwen4-35b-a3b-compact/tokenizer")},
                       {"qwen4_mtp": str(self.base)}, {"qwen4_mtp": str(models / "missing-mtp")},
                       {"vision": "on"}, {"vision": {"mmproj": str(elsewhere)}}, {"vision": {"model": str(elsewhere)}}):
            with self.subTest(change=change):
                self.ud_fixture(**change)
                with self.assertRaises(b.InstallError):
                    b.verify(self.data, self.fork, UD)
        args = self.ud_fixture()["args"]
        for flag, bad in (("--max-context", "65536"), ("--native", str(compact)),
                          ("--native", str(elsewhere)), ("--native-dense-gguf", str(compact)),
                          ("--ple-gguf", str(self.touch(models / "Qwen4-35B-A3B-PLE-Q8_0.gguf"))),
                          ("--pack", str(self.data / "packs/qwen4-35b-a3b-compact")),
                          ("--expert-profile", str(self.base / "elsewhere.bin"))):
            with self.subTest(flag=flag, bad=bad):
                changed = list(args)
                changed[changed.index(flag) + 1] = bad
                self.ud_fixture(args=changed)
                with self.assertRaises(b.InstallError):
                    b.verify(self.data, self.fork, UD)
        without_context = [item for item in args if item not in ("--max-context", "131072")]
        self.ud_fixture(args=without_context)
        with self.assertRaises(b.InstallError):
            b.verify(self.data, self.fork, UD)
        self.ud_fixture()
        (models / "Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf").write_bytes(b"")
        with self.assertRaises(b.InstallError):
            b.verify(self.data, self.fork, UD)

    def test_verify_accepts_a_context_of_at_least_128k_and_rejects_less(self):
        # The launchers keep a context of 131072 or more; a 262144 config made on purpose is valid.
        for model, fixture, flag in ((IQ3, self.iq3_fixture, "--max-context"), (COMPACT, self.compact_fixture, "--max-ctx"),
                                     (UD, self.ud_fixture, "--max-context")):
            for ctx, ok in (("262144", True), ("131072", True), ("65536", False), ("auto", False)):
                with self.subTest(model=model, ctx=ctx):
                    fixture()
                    path = self.term / b.PROFILES[model]["files"][0]
                    cfg = json.loads(path.read_text())
                    cfg["args"][cfg["args"].index(flag) + 1] = ctx
                    path.write_text(json.dumps(cfg))
                    if ok:
                        self.assertEqual(b.verify(self.data, self.fork, model)["port"], 38181)
                    else:
                        with self.assertRaisesRegex(b.InstallError, "^El contexto debe ser de al menos 131072 tokens.$"):
                            b.verify(self.data, self.fork, model)

    def test_verify_iq3_accepts_the_terminal_layout(self):
        self.iq3_fixture()
        self.assertEqual(b.verify(self.data, self.fork, IQ3)["model_name"], "qwen3.8-flash-next-iq3_xxs")

    def test_verify_accepts_a_config_without_host_because_the_server_defaults_to_loopback(self):
        for model, fixture in ((IQ3, self.iq3_fixture), (COMPACT, self.compact_fixture), (UD, self.ud_fixture)):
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

    def test_gentle_with_all_configures_three_models_with_128k_and_high_thinking(self):
        result = b.gentle(self.data, self.agent, models=ALL)
        self.assertEqual(result["status"], "configured")
        self.assertIn("Qwen4 UD-Q4_K_XL, Qwen4 Compact y Qwen3.8 IQ3_XXS", result["message"])
        settings = json.loads((self.agent / "settings.json").read_text())
        models = json.loads((self.agent / "models.json").read_text())
        listed = models["providers"]["strata"]["models"]
        self.assertEqual([m["id"] for m in listed], ["qwen4-35b-a3b-ud-q4_k_xl", "qwen4-35b-a3b-compact", "qwen3.8-flash-next-iq3_xxs"])
        for entry in listed:
            ref = "strata/" + entry["id"]
            self.assertEqual((entry["contextWindow"], entry["maxTokens"], entry["reasoning"]), (131072, 8192, True))
            self.assertEqual(entry["input"], ["text", "image"] if entry["id"] == "qwen4-35b-a3b-ud-q4_k_xl" else ["text"])
            self.assertEqual(settings["compaction"]["modelOverrides"][ref], {"reserveTokens": 32768})
            self.assertEqual(settings["modelThinkingLevels"][ref], "high")
        self.assertEqual(listed[0]["name"], "qwen4-35b-a3b-ud-q4_k_xl-strata")
        self.assertEqual(models["providers"]["strata"]["baseUrl"], "http://127.0.0.1:38181/v1")
        self.assertEqual(b.gentle(self.data, self.agent, models=ALL)["status"], "unchanged")

    def test_gentle_default_registers_only_ud_with_image_input(self):
        result = b.gentle(self.data, self.agent)
        self.assertEqual(result["status"], "configured")
        self.assertIn("(Qwen4 UD-Q4_K_XL)", result["message"])
        settings = json.loads((self.agent / "settings.json").read_text())
        listed = json.loads((self.agent / "models.json").read_text())["providers"]["strata"]["models"]
        self.assertEqual(listed, [{"id": "qwen4-35b-a3b-ud-q4_k_xl", "name": "qwen4-35b-a3b-ud-q4_k_xl-strata",
                                   "reasoning": True, "input": ["text", "image"], "contextWindow": 131072,
                                   "maxTokens": 8192, "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}}])
        self.assertEqual(list(settings["compaction"]["modelOverrides"]), ["strata/qwen4-35b-a3b-ud-q4_k_xl"])
        self.assertEqual(list(settings["modelThinkingLevels"]), ["strata/qwen4-35b-a3b-ud-q4_k_xl"])

    def test_gentle_adds_compact_next_to_an_existing_iq3_entry(self):
        existing = {"id": "qwen3.8-flash-next-iq3_xxs", "name": "qwen3.8-flash-strata", "custom": "kept"}
        (self.agent / "models.json").write_text(json.dumps({"providers": {"strata": {"models": [existing]}}}))
        b.gentle(self.data, self.agent, models=[COMPACT])
        listed = json.loads((self.agent / "models.json").read_text())["providers"]["strata"]["models"]
        self.assertEqual([m["id"] for m in listed], ["qwen3.8-flash-next-iq3_xxs", "qwen4-35b-a3b-compact"])
        self.assertEqual(listed[0], existing)
        self.assertEqual(listed[1]["input"], ["text"])

    def test_gentle_duplicate_or_authenticated_compact_entry_is_not_replaced(self):
        for entries in ([{"id": "qwen4-35b-a3b-compact"}, {"id": "qwen4-35b-a3b-compact"}],
                        [{"id": "qwen4-35b-a3b-compact", "apiKey": "synthetic"}]):
            with self.subTest(entries=entries):
                original = json.dumps({"providers": {"strata": {"models": entries}}}).encode()
                (self.agent / "models.json").write_bytes(original)
                with self.assertRaises(b.InstallError):
                    b.gentle(self.data, self.agent, models=[COMPACT])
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

    def test_modelo_parameter_defaults_to_ud_and_maps_each_value_to_the_worker(self):
        output = self.powershell("$Modelo; foreach ($m in 'ud-q4','compact','qwen38','todos') { ConvertTo-InstallModel $m }")
        self.assertEqual(output.splitlines(), ["ud-q4", "UD-Q4_K_XL", "Compact", "IQ3_XXS", "all"])

    def test_unknown_modelo_is_refused(self):
        code = "try { . " + self.q(ROOT / "install/Instalar-Strata.ps1") + " -FunctionsOnly -Modelo balanced; 'accepted' } catch { 'refused' }"
        self.assertEqual(self.powershell(code), "refused")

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
                                  ("terminal/strata-qwen4-35b-a3b-ud-q4_k_xl.json", "accepted"),
                                  ("terminal/run-qwen4-35b-a3b-ud-q4_k_xl.bat", "accepted"),
                                  ("terminal/setup.py", "refused")):
            with self.subTest(changed=changed):
                self.assertEqual(self.powershell(template.format(changed=changed)), expected)

    def fake_fork(self):
        # A real temporary Git checkout and private Python exercise the whole PS ->
        # worker -> CLI protocol. The setup implementation itself is deliberately a
        # tiny fake: all assets are bytes in this fixture, never GPU/model packages.
        # A refuse-<model>.txt file in terminal/ makes that profile's hardware check fail.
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
        refused=(root/('refuse-'+model+'.txt')).exists()
        errors=['synthetic VRAM '+model] if refused else []
        print(json.dumps(dict(protocol=2,transactional_config=True,ok=not refused,errors=errors,model=model,context=131072,port=38181)))
        sys.exit(1 if refused else 0)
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
    elif model=='UD-Q4_K_XL':
        models=data/'models/qwen4-35b-a3b'; pack=data/'packs/qwen4-35b-a3b-ud-q4_k_xl'; tok=pack/'tokenizer'
        for name in ('vocab.json','merges.txt','token_type.json'):touch(tok/name)
        trunk=touch(models/'trunk40.gguf');ple=touch(models/'Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf')
        mmproj=touch(models/'mmproj-BF16.gguf');touch(models/'mtp-rt'/'experts.bin')
        cfg=dict(model_name='qwen4-35b-a3b-ud-q4_k_xl',port=38181,cwd=str(root),exe='component:strata-q4-lite',
                 tokenizer=str(tok),qwen4_mtp=str(models/'mtp-rt'),vision=dict(mmproj=str(mmproj),model=str(trunk),gpu=False),
                 args=['--pack',str(pack),'--native',str(trunk),'--ple-gguf',str(ple),'--vision','--max-context','131072'])
        names=('strata-qwen4-35b-a3b-ud-q4_k_xl.json','run-qwen4-35b-a3b-ud-q4_k_xl.bat')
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
        return terminal

    def run_installer(self, *extra, gentle=("-SinGentleShell",)):
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                                 str(self.data / "install/Instalar-Strata.ps1"), *gentle, *extra],
                                capture_output=True, text=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
        details = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in self.state.glob("*.log")) if result.returncode else ""
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + details)
        self.assertIn("Listo.", result.stdout)
        return result.stdout

    @staticmethod
    def install_calls(terminal):
        return {model: (terminal / ("install-calls-" + model + ".txt")).read_text() if (terminal / ("install-calls-" + model + ".txt")).exists() else "0"
                for model in ("UD-Q4_K_XL", "Compact", "IQ3_XXS")}

    def test_complete_entry_in_disposable_repo_installs_once_without_real_setup(self):
        terminal = self.fake_fork()
        # Default (no -Modelo): only UD-Q4_K_XL.
        output = self.run_installer()
        self.assertIn("-Model qwen4-ud", output)
        self.assertNotIn("-Model qwen38", output)
        self.assertEqual(self.install_calls(terminal), {"UD-Q4_K_XL": "1", "Compact": "0", "IQ3_XXS": "0"})
        # -Modelo todos twice: the other two install once, UD is reused.
        for attempt in range(2):
            output = self.run_installer("-Modelo", "todos")
            self.assertIn("-Model qwen38", output)
            self.assertIn("-Model qwen4-compact", output)
        self.assertEqual(self.install_calls(terminal), {"UD-Q4_K_XL": "1", "Compact": "1", "IQ3_XXS": "1"})
        receipt = json.loads((self.state / "installed.json").read_text())
        self.assertEqual(receipt["protocol"], 2)
        self.assertEqual(len(receipt["generated"]), 6)

    def test_partial_todos_registers_only_installed_profiles_in_gentle_shell(self):
        # R3-002: -Modelo todos with Compact refused by its check; -IntegrarGentleShell into a temporary agent dir.
        terminal = self.fake_fork()
        (terminal / "refuse-Compact.txt").write_text("synthetic refusal")
        agent = self.base / "agent"
        agent.mkdir()
        output = self.run_installer("-Modelo", "todos", "-GentleAgentDir", str(agent), gentle=("-IntegrarGentleShell",))
        self.assertEqual(self.install_calls(terminal), {"UD-Q4_K_XL": "1", "Compact": "0", "IQ3_XXS": "1"})
        self.assertIn("Qwen4 Compact: omitido (synthetic VRAM Compact)", output)
        self.assertIn("Gentle Shell configurado (Qwen4 UD-Q4_K_XL y Qwen3.8 IQ3_XXS)", output)
        listed = [line.strip() for line in output.splitlines() if "start_model_qwen.ps1 -Model" in line]
        self.assertEqual(listed, ["start_model_qwen.ps1 -Model qwen4-ud       (Qwen4 UD-Q4_K_XL, predeterminado)",
                                  "start_model_qwen.ps1 -Model qwen38         (Qwen3.8 IQ3_XXS)"])
        refs = ["strata/qwen4-35b-a3b-ud-q4_k_xl", "strata/qwen3.8-flash-next-iq3_xxs"]
        models = json.loads((agent / "models.json").read_text(encoding="utf-8"))
        self.assertEqual([m["id"] for m in models["providers"]["strata"]["models"]], [r.split("/")[1] for r in refs])
        settings = json.loads((agent / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(list(settings["modelThinkingLevels"]), refs)
        self.assertEqual(list(settings["compaction"]["modelOverrides"]), refs)
        self.assertEqual(settings["extensions"], [str((self.data / "extensions/strata-compaction/index.ts").resolve()).replace("\\", "/")])


if __name__ == "__main__":
    unittest.main()
