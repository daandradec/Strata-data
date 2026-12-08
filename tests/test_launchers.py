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

    def invoke(self, *options, main=False, sibling_layout=False):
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
                              capture_output=True, text=True, timeout=20,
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

    def test_picker_offers_ud_first_then_compact(self):
        code = ". " + quote(ROOT / "start_model_qwen.ps1") + " -FunctionsOnly; (Get-StrataModelChoices | ForEach-Object { $_.Model }) -join ','"
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                 "-Command", code], capture_output=True, text=True, timeout=20,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual((result.returncode, result.stdout.strip(), result.stderr),
                         (0, "qwen4-ud,qwen4-compact", ""))


if __name__ == "__main__":
    unittest.main()
