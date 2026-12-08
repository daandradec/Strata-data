"""Exercise existing launchers with mock APIs only, never the installed model."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
# The model both launchers start when no -Model is given (Qwen4 UD-Q4_K_XL).
DEFAULT_STEM = "qwen4-35b-a3b-ud-q4_k_xl"
# Injected memory measures (GiB: free VRAM, total VRAM, available RAM): no test reads the real GPU or RAM.
PLENTY = ("15", "16", "60")
COMPACT_RAM_REFUSAL = ("No arranco Qwen4 Compact: no cabe ni con 131072 tokens y 1 conversacion (libres: 15.0 GB VRAM, "
                       "5.0 GB RAM). Faltan 4.3 GB de RAM. Para liberar RAM cierra Docker Desktop/WSL, navegadores "
                       "u otros programas grandes. Luego vuelve a ejecutar este script.")

CHAT_SETTINGS_NOTE = ("Los ajustes del Chat se guardan en los tuyos al cerrar; los cambios en Settings de la pagina "
                      "web solo valen para este arranque (editan la copia temporal).")
CHAT_SETTINGS_CONFLICT = ("Aviso: {real} cambio durante este arranque; no lo sobrescribo. Los ajustes del Chat de este "
                          "arranque quedan en {saved}.")


def powershell(code, env=None):
    return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                           "-Command", code], capture_output=True, text=True, timeout=60, env=env,
                          creationflags=subprocess.CREATE_NO_WINDOW)


def quote(path):
    return "'" + str(path).replace("'", "''") + "'"


@contextmanager
def mock_api(service="strata", context=131072, model=None):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            health = dict(status="ok", service=service, loaded=True, max_context=context)
            if model is not None:
                health["model"] = model
            body = json.dumps(health).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@unittest.skipUnless(os.name == "nt", "Windows PowerShell launchers")
class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.parent = (ROOT / ".launcher-tests").resolve()
        self.parent.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="repo-launcher-", dir=self.parent)
        self.fixture = Path(self.temp.name).resolve()
        self.addCleanup(self.cleanup)
        self.root = self.fixture / "Strata"
        self.root.mkdir()
        self.data = self.fixture / "Strata-data"
        self.data.mkdir()
        # %TEMP% of the launchers: the auto-fit copies of a run config go here, never next to the real one.
        self.tmp = self.fixture / "tmp"
        self.tmp.mkdir()
        python = self.root / ".venv/Scripts/python.exe"
        python.parent.mkdir(parents=True)
        # The tests must reject/reuse before this invalid executable can run.
        python.touch()
        (self.root / f"run-{DEFAULT_STEM}.bat").write_text("@exit /b 97\n")
        self.config = self.root / f"strata-{DEFAULT_STEM}.json"

    def cleanup(self):
        # Validate the resolved target before TemporaryDirectory recursively removes it.
        if self.fixture.parent != self.parent or not self.fixture.name.startswith("repo-launcher-"):
            raise RuntimeError("Unexpected launcher fixture path")
        self.temp.cleanup()

    def configure(self, port):
        self.config.write_text(json.dumps(dict(port=port, args=["--max-context", "131072"])))
        self.before = self.config.read_bytes()

    def environment(self, memory=PLENTY):
        free, total, ram = memory
        return dict(os.environ, TEMP=str(self.tmp), TMP=str(self.tmp), STRATA_AUTOFIT_FREE_VRAM_GIB=free,
                    STRATA_AUTOFIT_TOTAL_VRAM_GIB=total, STRATA_AUTOFIT_AVAIL_RAM_GIB=ram)

    def invoke(self, *options, main=False, sibling_layout=False, memory=PLENTY):
        name = "start_model_qwen.ps1" if main else "start_web_strata.ps1"
        script_root = self.data if sibling_layout else ROOT
        if sibling_layout:
            shutil.copyfile(ROOT / name, self.data / name)
        command = "& " + quote(script_root / name)
        if not sibling_layout:
            command += " -StrataRoot " + quote(self.root)
        command += " " + " ".join(options)
        command = "try { " + command + " } catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }"
        return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive",
                               "-ExecutionPolicy", "Bypass", "-Command", command],
                              capture_output=True, text=True, timeout=20, env=self.environment(memory),
                              creationflags=subprocess.CREATE_NO_WINDOW)

    def unchanged(self):
        self.assertEqual(self.config.read_bytes(), self.before)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()),
                         [".venv", f"run-{DEFAULT_STEM}.bat", f"strata-{DEFAULT_STEM}.json"])

    def reused(self, result, port):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertIn(f"Strata ya esta activo: http://127.0.0.1:{port}", result.stdout)
        self.unchanged()

    def rejected(self, result, message):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stderr.strip(), message)
        self.assertEqual(result.stdout, "")
        self.unchanged()

    def test_configured_high_port_reuses_existing_mock_server(self):
        with mock_api() as port:
            self.assertGreater(port, 8099)
            self.configure(port)
            self.reused(self.invoke("-NoBrowser"), port)

    def test_relocated_web_finds_sibling_strata_without_absolute_root(self):
        with mock_api() as port:
            self.configure(port)
            self.reused(self.invoke("-NoBrowser", sibling_layout=True), port)

    def test_relocated_main_finds_sibling_strata_without_absolute_root(self):
        with mock_api() as port:
            self.configure(port)
            self.rejected(self.invoke(main=True, sibling_layout=True),
                          "El puerto configurado ya esta ocupado. Este script no detiene servidores ajenos. "
                          "Para abrir Strata existente, usa start_web_strata.ps1.")

    def test_configured_port_respects_explicit_maximum(self):
        with mock_api() as port:
            self.configure(port)
            self.rejected(self.invoke("-NoBrowser", "-MaxPort 1024"),
                          "MaxPort debe ser igual o mayor que PreferredPort.")

    def test_explicit_high_range_is_preserved(self):
        with mock_api() as port:
            self.configure(port)
            self.reused(self.invoke("-NoBrowser", f"-PreferredPort {port}", f"-MaxPort {port}"), port)

    def test_invalid_explicit_range_is_rejected(self):
        self.configure(38181)
        self.rejected(self.invoke("-NoBrowser", "-PreferredPort 12000", "-MaxPort 11999"),
                      "MaxPort debe ser igual o mayor que PreferredPort.")

    def test_foreign_service_is_not_reused_or_stopped(self):
        with mock_api(service="not-strata") as port:
            self.configure(port)
            self.rejected(self.invoke("-NoBrowser"), f"No hay un puerto libre entre {port} y {port}.")
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                pass

    def test_main_rejects_an_occupied_configured_port(self):
        with mock_api() as port:
            self.configure(port)
            self.rejected(self.invoke(main=True),
                          "El puerto configurado ya esta ocupado. Este script no detiene servidores ajenos. "
                          "Para abrir Strata existente, usa start_web_strata.ps1.")

    def test_wrong_context_is_not_reused_or_reconfigured(self):
        with mock_api(context=32768) as port:
            self.configure(port)
            self.rejected(self.invoke("-NoBrowser"),
                          "Strata ya esta activo con otro contexto. Cierra la consola que lo inicio y vuelve "
                          "a ejecutar este script para iniciar con al menos 131072 tokens.")

    def test_web_reuses_a_server_with_more_than_128k_context(self):
        with mock_api(context=262144) as port:
            self.configure(port)
            self.reused(self.invoke("-NoBrowser"), port)


    # ---- model selection (-Model) and the 0.2.x terminal\ layout

    def terminal_layout(self, port, stem, model_name):
        """A 0.2.x checkout: configs, start scripts and .venv live in Strata\\terminal."""
        terminal = self.root / "terminal"
        (terminal / "serve").mkdir(parents=True)
        (terminal / "serve/server.py").touch()
        python = terminal / ".venv/Scripts/python.exe"
        python.parent.mkdir(parents=True)
        python.touch()
        (terminal / f"run-{stem}.bat").write_text("@exit /b 97\n")
        config = terminal / f"strata-{stem}.json"
        config.write_text(json.dumps(dict(port=port, model_name=model_name, args=["--max-context", "131072"])))
        return config

    def test_unknown_or_removed_model_is_rejected_before_anything_runs(self):
        self.configure(38181)
        for model in ("qwen4-ultra", "qwen4-balanced"):
            for main in (False, True):
                with self.subTest(model=model, main=main):
                    result = self.invoke("-NoBrowser" if not main else "", f"-Model {model}", main=main)
                    self.assertEqual(result.returncode, 1)
                    self.assertIn(model, result.stderr)
                    self.assertEqual(result.stdout, "")
                    self.unchanged()

    def test_web_reuses_the_selected_model_from_the_terminal_layout(self):
        with mock_api(model="qwen4-35b-a3b-compact") as port:
            config = self.terminal_layout(port, "qwen4-35b-a3b-compact", "qwen4-35b-a3b-compact")
            before = config.read_bytes()
            result = self.invoke("-NoBrowser", "-Model qwen4-compact")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"Strata ya esta activo: http://127.0.0.1:{port}", result.stdout)
            self.assertEqual(config.read_bytes(), before)

    def test_web_does_not_reuse_a_different_running_model(self):
        with mock_api(model="qwen3.8-flash-next-iq3_xxs") as port:
            config = self.terminal_layout(port, "qwen4-35b-a3b-compact", "qwen4-35b-a3b-compact")
            before = config.read_bytes()
            result = self.invoke("-NoBrowser", "-Model qwen4-compact")
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertEqual(result.stderr.strip(),
                             "Strata ya esta activo con otro modelo (qwen3.8-flash-next-iq3_xxs). Cierra la consola "
                             "que lo inicio y vuelve a ejecutar este script con -Model qwen4-compact.")
            self.assertEqual(result.stdout, "")
            self.assertEqual(config.read_bytes(), before)

    def test_main_uses_the_terminal_layout_of_the_selected_model(self):
        with mock_api() as port:
            config = self.terminal_layout(port, "qwen4-35b-a3b-compact", "qwen4-35b-a3b-compact")
            before = config.read_bytes()
            result = self.invoke("-Model qwen4-compact", main=True)
            # The port comes from terminal\strata-qwen4-35b-a3b-compact.json: the mock owns it, so it is refused.
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual(result.stderr.strip(),
                             "El puerto configurado ya esta ocupado. Este script no detiene servidores ajenos. "
                             "Para abrir Strata existente, usa start_web_strata.ps1.")
            self.assertEqual(result.stdout, "")
            self.assertEqual(config.read_bytes(), before)

    def compact_config(self, ctx):
        """The arguments a real Qwen4 Compact config carries: the q4-lite engine reads --max-ctx."""
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        config = self.terminal_layout(port, "qwen4-35b-a3b-compact", "qwen4-35b-a3b-compact")
        data = json.loads(config.read_text())
        data.update(exe="component:strata-q4-lite/strata-q4-lite",
                    args=["--model", "Compact.strata", "--max-ctx", ctx, "--kv", "int8"])
        config.write_text(json.dumps(data))
        # A real console program that rejects the server arguments and exits at once. An empty
        # python.exe would make Windows show a "cannot run this app" dialog and hang the web launcher.
        shutil.copyfile(Path(os.environ["SystemRoot"]) / "System32/where.exe",
                        self.root / "terminal/.venv/Scripts/python.exe")
        return config

    def cold_start(self, ctx, main):
        """Start Compact with a fake server; return its config path and the config bytes before the run."""
        shutil.rmtree(self.root / "terminal", ignore_errors=True)
        config = self.compact_config(ctx)
        before = config.read_bytes()
        result = self.invoke("-NoBrowser" if not main else "", "-Model qwen4-compact",
                             main=main, sibling_layout=True)
        # The fake start script exits at once: reaching it proves the context step passed.
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("Falta --max-context", result.stderr)
        self.assertTrue(result.stderr.startswith("El servidor termino antes de lo esperado."), result.stderr)
        self.assertIn("Cargando Qwen4 Compact.", result.stdout)
        return config, before

    def test_compact_cold_start_raises_a_context_below_128k_for_both_launchers(self):
        for main in (True, False):
            for ctx in ("65536", "auto"):
                with self.subTest(main=main, ctx=ctx):
                    config, before = self.cold_start(ctx, main)
                    expected = json.loads(before)
                    expected["args"][3] = "131072"
                    self.assertEqual(json.loads(config.read_text()), expected)
                    backup = Path(str(config) + ".before-launcher-128k.bak")
                    self.assertEqual(backup.read_bytes(), before)

    def test_model_launcher_starts_the_server_without_the_start_scripts_open_flag(self):
        # setup writes run-*.bat with --open; only start_web_strata.ps1 may open the browser.
        shutil.rmtree(self.root / "terminal", ignore_errors=True)
        self.compact_config("131072")
        (self.root / "terminal/run-qwen4-35b-a3b-compact.bat").write_bytes(
            b"@echo BAT-RAN-WITH-OPEN\r\n@exit /b 97\r\n")
        result = self.invoke("-Model qwen4-compact", main=True, sibling_layout=True)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertTrue(result.stderr.startswith("El servidor termino antes de lo esperado."), result.stderr)
        logs = sorted((self.data / "logs").glob("model-*.log"))
        self.assertEqual(len(logs), 1)
        text = logs[0].read_text(errors="replace")
        self.assertNotIn("BAT-RAN-WITH-OPEN", text + result.stdout)

    def test_compact_cold_start_keeps_a_context_of_128k_or_more_byte_identical(self):
        for main in (True, False):
            for ctx in ("131072", "262144"):
                with self.subTest(main=main, ctx=ctx):
                    config, before = self.cold_start(ctx, main)
                    self.assertEqual(config.read_bytes(), before)
                    self.assertEqual(sorted(p.name for p in config.parent.glob(config.name + "*")), [config.name])

    def test_picker_only_for_right_click_run_with_powershell(self):
        script = ROOT / "start_model_qwen.ps1"
        menu = ("powershell.exe -Command \"if((Get-ExecutionPolicy ) -ne 'AllSigned') "
                "{ Set-ExecutionPolicy -Scope Process Bypass }; & '" + str(script).upper() + "'\"")
        win11 = '"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe" "-file" " ' + str(script) + ' "'
        cases = [(menu, "explorer", False, "True"),         # right click > Run with PowerShell
                 (win11, "explorer", False, "True"),        # the same verb as registered on Windows 11
                 (menu, "explorer", True, "False"),          # -Model given: never ask
                 ("powershell.exe", "explorer", False, "False"),  # typed in a shell opened from Start
                 (menu, "python", False, "False"),           # another program (tests, scripts)
                 ("powershell.exe -File other.ps1", "explorer", False, "False")]
        for line, parent, bound, expected in cases:
            with self.subTest(line=line, parent=parent, bound=bound):
                code = (". " + quote(script) + " -FunctionsOnly; Test-StrataPickerLaunch -CommandLine "
                        + quote(line) + " -ParentName " + parent + " -ScriptPath " + quote(script)
                        + " -ModelGiven:$" + str(bound).lower())
                result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                                         "Bypass", "-Command", code], capture_output=True, text=True,
                                        timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
                self.assertEqual((result.returncode, result.stdout.strip(), result.stderr), (0, expected, ""))

    def test_main_without_model_from_a_program_starts_qwen4_ud_without_asking(self):
        # No -Model and not launched from Explorer: Qwen4 UD-Q4_K_XL starts and no window is shown.
        # Only the UD files exist, so reaching its configured (occupied) port proves UD was chosen.
        with mock_api() as port:
            self.configure(port)
            self.rejected(self.invoke("", main=True),
                          "El puerto configurado ya esta ocupado. Este script no detiene servidores ajenos. "
                          "Para abrir Strata existente, usa start_web_strata.ps1.")

    def test_web_without_model_reuses_qwen4_ud(self):
        with mock_api(model="qwen4-35b-a3b-ud-q4_k_xl") as port:
            config = self.terminal_layout(port, DEFAULT_STEM, "qwen4-35b-a3b-ud-q4_k_xl")
            before = config.read_bytes()
            result = self.invoke("-NoBrowser")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"Strata ya esta activo: http://127.0.0.1:{port}", result.stdout)
            self.assertEqual(config.read_bytes(), before)

    def test_double_click_wrapper_asks_for_the_model(self):
        wrapper = (ROOT / "Iniciar-Strata.bat").read_bytes()
        self.assertEqual(wrapper.count(bytes([10])), wrapper.count(bytes([13, 10])))  # cmd.exe needs CRLF
        self.assertIn(b'-STA -File "%~dp0start_model_qwen.ps1" -Choose', wrapper)

    def test_main_reports_a_missing_model_install(self):
        self.configure(38181)
        expected = self.root / "run-qwen4-35b-a3b-compact.bat"
        self.rejected(self.invoke("-Model qwen4-compact", main=True), f"No se encontro {expected}")

    def test_both_launchers_accept_qwen4_ud_explicitly(self):
        with mock_api() as port:
            self.configure(port)
            self.reused(self.invoke("-NoBrowser", "-Model qwen4-ud"), port)
            self.rejected(self.invoke("-Model qwen4-ud", main=True),
                          "El puerto configurado ya esta ocupado. Este script no detiene servidores ajenos. "
                          "Para abrir Strata existente, usa start_web_strata.ps1.")

    def test_hidden_qwen38_still_accepted_and_reports_a_missing_install(self):
        self.configure(38181)
        # The model launcher looks for the start script first, the web launcher for the run config first.
        for main, missing in ((True, "run-iq3_xxs.bat"), (False, "strata-iq3_xxs.json")):
            with self.subTest(main=main):
                options = ("-Model qwen38",) if main else ("-NoBrowser", "-Model qwen38")
                self.rejected(self.invoke(*options, main=main), f"No se encontro {self.root / missing}")

    # ---- auto-fit at start (S18, S19): measured free memory, temp copy of the run config, refusal below 128K/1

    def autofit_copies(self):
        return sorted(p.name for p in self.tmp.glob("strata-autofit-*"))

    def test_refused_start_explains_starts_nothing_and_keeps_the_config(self):
        for main in (True, False):
            with self.subTest(main=main):
                shutil.rmtree(self.root / "terminal", ignore_errors=True)
                config = self.compact_config("262144")
                before = config.read_bytes()
                result = self.invoke("-NoBrowser" if not main else "", "-Model qwen4-compact", main=main,
                                     sibling_layout=True, memory=("15", "16", "5"))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(result.stderr.strip(), COMPACT_RAM_REFUSAL)
                self.assertEqual(result.stdout, "")
                self.assertEqual(config.read_bytes(), before)
                self.assertFalse((self.data / "logs").exists())   # no server log: nothing was started
                self.assertEqual(self.autofit_copies(), [])

    def test_copies_left_by_a_killed_start_are_removed_and_live_ones_kept(self):
        # A console closed by force cannot run its finally; the next start removes copies whose process is gone.
        stale = self.tmp / "strata-autofit-qwen4-compact-999999.json"
        stale_settings = self.tmp / "strata-autofit-qwen4-compact-999999.shared-settings.json"
        live = self.tmp / f"strata-autofit-qwen4-ud-{os.getpid()}.json"
        for path in (stale, stale_settings, live):
            path.write_text("{}")
        shutil.rmtree(self.root / "terminal", ignore_errors=True)
        self.compact_config("262144")
        result = self.invoke("-Model qwen4-compact", main=True, sibling_layout=True, memory=("15", "16", "5"))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.autofit_copies(), [live.name])

    def test_fitted_start_uses_a_temp_copy_and_keeps_the_config_byte_identical(self):
        for main in (True, False):
            with self.subTest(main=main):
                shutil.rmtree(self.root / "terminal", ignore_errors=True)
                config = self.compact_config("262144")
                before = config.read_bytes()
                result = self.invoke("-NoBrowser" if not main else "", "-Model qwen4-compact", main=main,
                                     sibling_layout=True, memory=("15", "16", "12"))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertTrue(result.stderr.startswith("El servidor termino antes de lo esperado."), result.stderr)
                lines = result.stdout.splitlines()
                self.assertIn("Memoria justa (libres: 15.0 GB VRAM, 12.0 GB RAM): arranco con 262144 tokens y "
                              "1 conversacion.", lines)
                copy = self.tmp / f"strata-autofit-qwen4-compact-"
                notes = [line for line in lines if line.startswith("Ajuste solo para este arranque: ")]
                self.assertEqual(len(notes), 1, result.stdout)
                self.assertIn(str(copy), notes[0])
                self.assertIn(CHAT_SETTINGS_NOTE, lines)
                self.assertIn("Cargando Qwen4 Compact.", result.stdout)
                self.assertEqual(config.read_bytes(), before)
                self.assertEqual(sorted(p.name for p in config.parent.glob(config.name + "*")), [config.name])
                self.assertEqual(self.autofit_copies(), [])   # the copy is removed when the server ends

    def test_start_without_a_memory_measure_runs_as_configured_with_a_note(self):
        for main in (True, False):
            with self.subTest(main=main):
                shutil.rmtree(self.root / "terminal", ignore_errors=True)
                config = self.compact_config("262144")
                before = config.read_bytes()
                result = self.invoke("-NoBrowser" if not main else "", "-Model qwen4-compact", main=main,
                                     sibling_layout=True, memory=("none", "none", "60"))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertTrue(result.stderr.startswith("El servidor termino antes de lo esperado."), result.stderr)
                self.assertIn("No pude medir la memoria libre (nvidia-smi o RAM): arranco con la configuracion "
                              "tal cual.", result.stdout.splitlines())
                self.assertNotIn("Memoria", result.stdout)
                self.assertEqual(config.read_bytes(), before)
                self.assertEqual(self.autofit_copies(), [])

    def test_hidden_qwen38_is_not_auto_fitted(self):
        # No measurements exist for Qwen3.8: it starts as today even with almost no free memory.
        for main in (True, False):
            with self.subTest(main=main):
                shutil.rmtree(self.root / "terminal", ignore_errors=True)
                config = self.compact_config("131072")
                terminal = config.parent
                (terminal / "run-iq3_xxs.bat").write_text("@exit /b 97\n")
                (terminal / "strata-iq3_xxs.json").write_bytes(config.read_bytes())
                result = self.invoke("-NoBrowser" if not main else "", "-Model qwen38", main=main,
                                     sibling_layout=True, memory=("1", "16", "1"))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertTrue(result.stderr.startswith("El servidor termino antes de lo esperado."), result.stderr)
                self.assertIn("Cargando Qwen3.8 IQ3_XXS.", result.stdout)
                self.assertNotIn("Memoria", result.stdout)
                self.assertNotIn("medir", result.stdout)

    def run_functions(self, code):
        result = powershell(". " + quote(ROOT / "start_model_qwen.ps1") + " -FunctionsOnly; " + code,
                            env=self.environment())
        self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)
        return result.stdout.strip()

    def chat_settings_round(self, start, edit, meanwhile=None, stale=False):
        """Person's Chat settings `start` (None: no file); serve leaves `edit` next to the copy (None: deleted);
        `meanwhile` lands in the person's file during the start. Returns (person's file text or None, output)."""
        config, real = self.fixture / "run.json", self.fixture / "run.shared-settings.json"
        config.write_text(json.dumps(dict(args=["--max-ctx", "262144"])))
        real.unlink(missing_ok=True)
        if start is not None:
            real.write_text(start)
        copy = Path(self.run_functions("Write-StrataAutoFitConfig -ConfigPath " + quote(config) +
                                       " -Model qwen4-compact -Context 131072"))
        temp = copy.with_name(copy.stem + ".shared-settings.json")
        temp.unlink(missing_ok=True) if edit is None else temp.write_text(edit)
        if meanwhile is not None:
            real.write_text(meanwhile)
        # stale: the start's process is gone and the next start's cleanup finds its files.
        out = self.run_functions("Remove-StrataStaleAutoFitConfigs" if stale else
                                 "Remove-StrataAutoFitConfig -Path " + quote(copy))
        self.assertEqual(self.autofit_copies(), [])
        return (real.read_text() if real.exists() else None), out

    def test_chat_settings_changed_during_a_fitted_start_reach_the_persons_file(self):
        for stale in (False, True):
            with self.subTest(stale=stale):
                self.assertEqual(self.chat_settings_round('{"a": 1}', '{"a": 2}', stale=stale), ('{"a": 2}', ""))
                # A missing copy is never read as a deletion: the copy may have failed or %TEMP% been cleaned.
                self.assertEqual(self.chat_settings_round('{"a": 1}', None, stale=stale), ('{"a": 1}', ""))
                self.assertEqual(self.chat_settings_round(None, '{"b": 1}', stale=stale), ('{"b": 1}', ""))
                self.assertEqual(self.chat_settings_round(None, None, stale=stale), (None, ""))

    def test_unchanged_chat_settings_leave_the_persons_file_alone(self):
        self.assertEqual(self.chat_settings_round('{"a": 1}', '{"a": 1}'), ('{"a": 1}', ""))
        self.assertEqual(self.chat_settings_round('{"a": 1}', '{"a": 1}', meanwhile='{"a": 3}'), ('{"a": 3}', ""))
        self.assertEqual(list(self.fixture.glob("run.shared-settings.autofit-*")), [])

    def test_chat_settings_changed_on_both_sides_keep_the_persons_file_and_save_the_copy_next_to_it(self):
        for stale in (False, True):
            with self.subTest(stale=stale):
                for old in self.fixture.glob("run.shared-settings.autofit-*"):
                    old.unlink()
                text, out = self.chat_settings_round('{"a": 1}', '{"a": 2}', meanwhile='{"a": 3}', stale=stale)
                self.assertEqual(text, '{"a": 3}')
                saved = list(self.fixture.glob("run.shared-settings.autofit-*.json"))
                self.assertEqual([p.read_text() for p in saved], ['{"a": 2}'])
                self.assertEqual(out, CHAT_SETTINGS_CONFLICT.format(real=self.fixture / "run.shared-settings.json",
                                                                    saved=saved[0]))

    def test_autofit_copy_changes_only_the_fitted_values(self):
        compact = self.fixture / "compact.json"
        compact.write_text(json.dumps(dict(
            port=38181, model_name="qwen4-35b-a3b-compact", exe="component:strata-q4-lite/strata-q4-lite",
            args=["--model", "Compact.strata", "--max-ctx", "262144", "--kv", "int8", "--parallel", "2"],
            user_args=["--max-ctx", "262144"])))
        ud = self.fixture / "ud.json"
        ud.write_text(json.dumps(dict(port=38181, model_name="qwen4-35b-a3b-ud-q4_k_xl",
                                      args=["--max-context", "262144", "--vram-reserve-mib", "512"])))
        before = {p: p.read_bytes() for p in (compact, ud)}
        out = self.run_functions(
            "$a = Write-StrataAutoFitConfig -ConfigPath " + quote(compact) + " -Model qwen4-compact -Context 196608 "
            "-Slots 1 -RamBudgetMiB 4096; $b = Write-StrataAutoFitConfig -ConfigPath " + quote(ud) +
            " -Model qwen4-ud -Context 131072 -VramReserveMiB 1536; $a; $b")
        first, second = [Path(line) for line in out.splitlines()]
        self.assertEqual(first.parent, self.tmp)
        self.assertTrue(first.name.startswith("strata-autofit-qwen4-compact-") and first.suffix == ".json")
        self.assertTrue(second.name.startswith("strata-autofit-qwen4-ud-"))
        self.assertEqual(json.loads(first.read_text()), dict(
            port=38181, model_name="qwen4-35b-a3b-compact", exe="component:strata-q4-lite/strata-q4-lite",
            args=["--model", "Compact.strata", "--max-ctx", "196608", "--kv", "int8", "--parallel", "1",
                  "--ram-budget-mib", "4096"],
            user_args=["--max-ctx", "196608"], parallel=1))
        self.assertEqual(json.loads(second.read_text()), dict(
            port=38181, model_name="qwen4-35b-a3b-ud-q4_k_xl",
            args=["--max-context", "131072", "--vram-reserve-mib", "1536"]))
        self.assertEqual({p: p.read_bytes() for p in (compact, ud)}, before)

    def test_autofit_reads_context_slots_and_reserve_from_the_config(self):
        cases = [  # model, config, expected "context,slots,reserve,gpu"
            ("qwen4-compact", dict(args=["--max-ctx", "262144"]), "262144,2,0,0"),
            ("qwen4-compact", dict(args=["--max-ctx", "131072"]), "131072,3,0,0"),
            ("qwen4-compact", dict(args=["--max-ctx", "262144"], parallel=4, gpu=1), "262144,4,0,1"),
            ("qwen4-compact", dict(args=["--max-ctx", "262144", "--slots", "3"], parallel=1), "262144,3,0,0"),
            ("qwen4-ud", dict(args=["--max-context", "262144", "--vram-reserve-mib", "512"]), "262144,1,512,0"),
            ("qwen4-ud", dict(args=["--max-context", "262144", "--vram-reserve-mib", "512"],
                              user_args=["--max-context", "196608", "--vram-reserve-mib", "2048"]),
             "196608,1,2048,0"),
        ]
        for model, config, expected in cases:
            with self.subTest(model=model, config=config):
                path = self.fixture / "config.json"
                path.write_text(json.dumps(config))
                out = self.run_functions(
                    "$i = Get-StrataAutoFitInput -Config (Get-Content -LiteralPath " + quote(path) +
                    " -Raw | ConvertFrom-Json) -Model " + model +
                    "; '{0},{1},{2},{3}' -f $i.ConfigContext, $i.DefaultSlots, $i.ConfigVramReserveMiB, $i.GpuIndex")
                self.assertEqual(out, expected)

    def test_both_launchers_embed_the_same_auto_fit(self):
        blocks = []
        for name in ("start_model_qwen.ps1", "start_web_strata.ps1"):
            text = (ROOT / name).read_text()
            begin, end = text.index("# ---- auto-fit begin"), text.index("# ---- auto-fit end")
            blocks.append(text[begin:end])
        self.assertEqual(blocks[0], blocks[1])

    def test_picker_offers_ud_first_then_compact(self):
        code = ". " + quote(ROOT / "start_model_qwen.ps1") + " -FunctionsOnly; (Get-StrataModelChoices | ForEach-Object { $_.Model }) -join ','"
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                 "-Command", code], capture_output=True, text=True, timeout=20,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual((result.returncode, result.stdout.strip(), result.stderr),
                         (0, "qwen4-ud,qwen4-compact", ""))


# The decision table of the auto-fit (S18, S19): name -> (model, config context, default slots, free VRAM GiB,
# total VRAM GiB, available RAM GiB, configured --vram-reserve-mib) and the expected fields of the result.
AUTOFIT_CASES = {
    "ud_all_fit": (("qwen4-ud", 262144, 1, 15, 16, 45, 512), dict(
        Context=262144, Slots=None, VramReserveMiB=None, RamBudgetMiB=None, Refuse=None, Changed=False, Notes=[],
        Message="Memoria suficiente (libres: 15.0 GB VRAM, 45.0 GB RAM): arranco con 262144 tokens y 1 conversacion.")),
    "compact_all_fit": (("qwen4-compact", 262144, 2, 15, 16, 40, 0), dict(
        Context=262144, Slots=None, VramReserveMiB=None, RamBudgetMiB=None, Refuse=None, Changed=False, Notes=[],
        Message="Memoria suficiente (libres: 15.0 GB VRAM, 40.0 GB RAM): arranco con 262144 tokens y "
                "2 conversaciones.")),
    "compact_ram_short_one_slot": (("qwen4-compact", 262144, 2, 15, 16, 12, 0), dict(
        Context=262144, Slots=1, VramReserveMiB=None, RamBudgetMiB=6144, Refuse=None, Changed=True,
        Message="Memoria justa (libres: 15.0 GB VRAM, 12.0 GB RAM): arranco con 262144 tokens y 1 conversacion.",
        Notes=["La tabla PLE (20.3 GB) no cabe en la RAM libre: el motor la leera del SSD (algo mas lento)."])),
    "compact_ram_short_lower_context": (("qwen4-compact", 262144, 2, 15, 16, 10, 0), dict(
        Context=196608, Slots=1, RamBudgetMiB=4096, Refuse=None, Changed=True)),
    "ud_ram_short_192k": (("qwen4-ud", 262144, 1, 15, 16, 30, 512), dict(
        Context=196608, Slots=None, VramReserveMiB=None, RamBudgetMiB=None, Refuse=None, Changed=True,
        Message="Memoria justa (libres: 15.0 GB VRAM, 30.0 GB RAM): arranco con 196608 tokens y 1 conversacion.",
        Notes=["La tabla PLE (10.7 GB) no cabe en la RAM libre: el motor la leera del SSD (algo mas lento)."])),
    "ud_ram_short_128k": (("qwen4-ud", 262144, 1, 15, 16, 29.5, 512), dict(Context=131072, Slots=None, Changed=True)),
    "ud_ple_from_ssd_only": (("qwen4-ud", 262144, 1, 15, 16, 35, 512), dict(
        Context=262144, Changed=False,
        Notes=["La tabla PLE (10.7 GB) no cabe en la RAM libre: el motor la leera del SSD (algo mas lento)."])),
    "ud_shared_card": (("qwen4-ud", 262144, 1, 14, 16, 45, 512), dict(
        Context=262144, Slots=None, VramReserveMiB=1536, RamBudgetMiB=None, Refuse=None, Changed=True,
        Message="Memoria suficiente (libres: 14.0 GB VRAM, 45.0 GB RAM): arranco con 262144 tokens y 1 conversacion.",
        Notes=["La tarjeta grafica ya la usan otros programas: reservo 1536 MiB de VRAM para ellos."])),
    "ud_shared_card_config_reserves_more": (("qwen4-ud", 262144, 1, 14, 16, 45, 2048), dict(
        VramReserveMiB=None, Changed=False, Notes=[])),
    "compact_shared_card_keeps_its_reserve": (("qwen4-compact", 262144, 2, 10, 16, 40, 0), dict(
        Context=262144, Slots=None, VramReserveMiB=None, Changed=False)),
    "ud_refused_ram": (("qwen4-ud", 262144, 1, 15, 16, 20, 512), dict(
        Context=None, Changed=False,
        Refuse="No arranco Qwen4 UD-Q4_K_XL: no cabe ni con 131072 tokens y 1 conversacion (libres: 15.0 GB VRAM, "
               "20.0 GB RAM). Faltan 9.2 GB de RAM. Para liberar RAM cierra Docker Desktop/WSL, navegadores u otros "
               "programas grandes. Qwen4 Compact si cabe ahora: eligelo en la ventana o usa -Model qwen4-compact. "
               "Luego vuelve a ejecutar este script.")),
    "ud_refused_vram": (("qwen4-ud", 262144, 1, 7, 16, 45, 512), dict(
        Context=None,
        Refuse="No arranco Qwen4 UD-Q4_K_XL: no cabe ni con 131072 tokens y 1 conversacion (libres: 7.0 GB VRAM, "
               "45.0 GB RAM). Faltan 1.0 GB de VRAM. Para liberar VRAM cierra los programas que usan la tarjeta "
               "grafica (juegos, editores de video, otros modelos). Qwen4 Compact si cabe ahora: eligelo en la "
               "ventana o usa -Model qwen4-compact. Luego vuelve a ejecutar este script.")),
    "compact_refused_both": (("qwen4-compact", 262144, 2, 5, 16, 8, 0), dict(
        Context=None,
        Refuse="No arranco Qwen4 Compact: no cabe ni con 131072 tokens y 1 conversacion (libres: 5.0 GB VRAM, "
               "8.0 GB RAM). Faltan 1.3 GB de RAM y 1.0 GB de VRAM. Para liberar RAM cierra Docker Desktop/WSL, "
               "navegadores u otros programas grandes. Para liberar VRAM cierra los programas que usan la tarjeta "
               "grafica (juegos, editores de video, otros modelos). Luego vuelve a ejecutar este script.")),
    "compact_refused_matches_launcher": (("qwen4-compact", 262144, 2, 15, 16, 5, 0), dict(
        Context=None, Refuse=COMPACT_RAM_REFUSAL)),
    "never_below_128k": (("qwen4-compact", 131072, 3, 15, 16, 9, 0), dict(
        Context=None, Slots=None, Changed=False,
        Refuse="No arranco Qwen4 Compact: no cabe ni con 131072 tokens y 1 conversacion (libres: 15.0 GB VRAM, "
               "9.0 GB RAM). Faltan 0.3 GB de RAM. Para liberar RAM cierra Docker Desktop/WSL, navegadores u otros "
               "programas grandes. Luego vuelve a ejecutar este script.")),
    "config_128k_stays_128k": (("qwen4-compact", 131072, 3, 15, 16, 60, 0), dict(
        Context=131072, Slots=None, Changed=False, Refuse=None,
        Message="Memoria suficiente (libres: 15.0 GB VRAM, 60.0 GB RAM): arranco con 131072 tokens y "
                "3 conversaciones.")),
    "config_128k_ram_short_one_slot": (("qwen4-compact", 131072, 3, 15, 16, 10.5, 0), dict(
        Context=131072, Slots=1, RamBudgetMiB=4608, Changed=True)),
    "ud_config_128k_never_raised": (("qwen4-ud", 131072, 1, 15, 16, 60, 512), dict(
        Context=131072, Changed=False, Refuse=None)),
}


@unittest.skipUnless(os.name == "nt", "Windows PowerShell launchers")
class AutoFitDecisionTests(unittest.TestCase):
    """Get-StrataAutoFit with injected numbers: no GPU, no server, no file."""

    @classmethod
    def setUpClass(cls):
        calls = []
        for name, (args, _) in AUTOFIT_CASES.items():
            model, ctx, slots, free, total, ram, reserve = args
            calls.append(f"$r['{name}'] = Get-StrataAutoFit -Model {model} -ConfigContext {ctx} -DefaultSlots {slots} "
                         f"-FreeVramGiB {free} -TotalVramGiB {total} -AvailRamGiB {ram} -ConfigVramReserveMiB {reserve}")
        code = (". " + quote(ROOT / "start_model_qwen.ps1") + " -FunctionsOnly; $r = [ordered]@{}; " +
                "; ".join(calls) + "; ConvertTo-Json -InputObject $r -Depth 5 -Compress")
        result = powershell(code)
        if result.returncode != 0 or result.stderr:
            raise AssertionError(result.stdout + result.stderr)
        cls.results = json.loads(result.stdout)

    def test_decision_table(self):
        for name, (_, expected) in AUTOFIT_CASES.items():
            with self.subTest(case=name):
                got = self.results[name]
                if "Notes" in got and got["Notes"] is None:
                    got["Notes"] = []
                self.assertEqual({k: got.get(k, "<missing>") for k in expected}, expected)


if __name__ == "__main__":
    unittest.main()
