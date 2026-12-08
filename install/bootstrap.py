"""Private worker for Instalar-Strata.ps1. Standard library only; never starts a model."""
from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import uuid

FORK = "daandradec/strata"
BRANCH = "qwen4-local"
# Strata 0.2.x: setup, its .venv and every generated file live in <checkout>/terminal.
TERMINAL = "terminal"
ENTRY_POINTS = ("terminal/setup.py", "START-HERE.bat", "terminal/bootstrap_setup.py")
PROTOCOL = 2
CONTEXT = 131072
PORT = 38181
BASE_URL = "http://127.0.0.1:38181/v1"
# The Qwen4 engine is a Strata component outside the checkout (%LOCALAPPDATA%\Strata\components).
COMPONENT_EXE = "component:strata-q4-lite/strata-q4-lite"
COMPONENT_EXES = ("component:strata-q4-lite", COMPONENT_EXE)   # UD may name the component without its exe
PRIVATE_KEYS = ("before_load", "mcp_servers", "api_key")
# Check/install order for --model all (-Modelo todos); UD-Q4_K_XL is the default profile.
ORDER = ("UD-Q4_K_XL", "Compact", "IQ3_XXS")
DEFAULT_MODEL = "UD-Q4_K_XL"
ALL = "all"
PROFILES = {
    "UD-Q4_K_XL": {"label": "Qwen4 UD-Q4_K_XL", "model": "qwen4-35b-a3b-ud-q4_k_xl", "name": "qwen4-35b-a3b-ud-q4_k_xl-strata",
                   "files": ("strata-qwen4-35b-a3b-ud-q4_k_xl.json", "run-qwen4-35b-a3b-ud-q4_k_xl.bat"),
                   "input": ("text", "image")},
    "Compact": {"label": "Qwen4 Compact", "model": "qwen4-35b-a3b-compact", "name": "qwen4-35b-a3b-compact-strata",
                "files": ("strata-qwen4-35b-a3b-compact.json", "run-qwen4-35b-a3b-compact.bat"), "input": ("text",)},
    "IQ3_XXS": {"label": "Qwen3.8 IQ3_XXS", "model": "qwen3.8-flash-next-iq3_xxs", "name": "qwen3.8-flash-strata",
                "files": ("strata-iq3_xxs.json", "run-iq3_xxs.bat"), "input": ("text",)},
}
GENERATED = tuple(name for model in ORDER for name in PROFILES[model]["files"])


def select_models(values=None):
    """CLI values (profile names or "all") -> profiles in ORDER; nothing selected means the default."""
    values = list(values or ())
    unknown = [item for item in values if item != ALL and item not in PROFILES]
    if unknown:
        raise InstallError("Modelo desconocido: " + ", ".join(map(str, unknown)) + ".")
    if not values:
        return (DEFAULT_MODEL,)
    return ORDER if ALL in values else tuple(model for model in ORDER if model in values)


def labels(models):
    names = [PROFILES[model]["label"] for model in models]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " y " + names[-1]


class InstallError(Exception):
    pass


def regular_path(path):
    """Reject redirected ancestors before writing, including Windows junctions."""
    path = Path(os.path.abspath(path))
    for item in (path, *path.parents):
        if item.exists() or item.is_symlink():
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise InstallError("No se admiten enlaces/junctions en las rutas de instalacion.")
    return path


def paths(data, fork):
    data, fork = regular_path(data), regular_path(fork)
    if data == fork or data.parent != fork.parent or fork.name.lower() != "strata":
        raise InstallError("Strata y Strata-data deben ser carpetas hermanas diferentes.")
    if not data.is_dir() or not fork.is_dir():
        raise InstallError("Falta el clon de datos o el fork Strata.")
    return data, fork


def terminal(fork):
    return regular_path(Path(fork) / TERMINAL)


def json_read(path, default=None):
    if not path.exists():
        return copy.deepcopy(default)
    try:
        result = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError) as error:
        raise InstallError(f"JSON no valido: {path.name}; no se reemplazo.") from error
    if not isinstance(result, dict):
        raise InstallError(f"Se esperaba un objeto JSON en {path.name}.")
    return result


def atomic_bytes(path, value):
    path = regular_path(path)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("xb") as output:
            output.write(value)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()  # one explicitly owned temporary file, never recursive


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def recover_pending(data, fork, state, head):
    """Recover only files proven original or journaled, even after a hard kill."""
    journal = regular_path(state / "pending.json")
    if not journal.exists():
        return
    # Every refusal names the journal; a journal this revision cannot read may come from an older installer.
    help_text = (f" Revisa o borra {journal} si volviste a una version anterior del instalador"
                 f" (docs/backup-and-restore.md); los respaldos config-backup-* de {state} se conservan.")
    # A file changed after the cut: the journal still recovers the other files, so it must stay.
    fix_file = (f" Revisa ese archivo (restaura tu version o descarta el cambio) y vuelve a ejecutar el instalador."
                f" No borres {journal}: recupera los demas archivos al volver a ejecutar el instalador.")
    record = json_read(journal)
    # Protocol 2 (fork terminal/bootstrap_setup.py): fork_dir is the checkout root, files live in terminal/.
    if record.get("protocol") != PROTOCOL or record.get("fork_commit") != head or record.get("fork_dir") != str(fork.resolve()) or record.get("data_dir") != str(data.resolve()):
        raise InstallError(f"Hay una instalacion interrumpida de otra version/ruta en {journal}." + help_text)
    backup_name = record.get("backup", "")
    if not isinstance(backup_name, str) or not re.fullmatch(r"config-backup-[a-f0-9]{32}", backup_name):
        raise InstallError(f"El registro de recuperacion {journal} no es valido; no se modificaron archivos." + help_text)
    backup = regular_path(state / backup_name)
    originals, expected = record.get("before"), record.get("expected")
    # A journal written before UD existed lists only the older profiles' files; the fork writes only listed names.
    if not isinstance(originals, dict) or not originals or not set(originals) <= set(GENERATED) or not isinstance(expected, dict) or not set(expected) <= set(originals):
        raise InstallError(f"El registro de recuperacion {journal} esta incompleto; no se modificaron archivos." + help_text)
    term = terminal(fork)
    completed = json_read(state / "installed.json", {})
    owned = completed.get("generated")
    if expected and completed.get("transaction") == backup_name and completed.get("fork_commit") == head and isinstance(owned, dict):
        hashes = {name: digest(regular_path(term / name)) if (term / name).is_file() else None for name in expected}
        if all(hashes[name] == expected[name] == owned.get(name) for name in expected):
            journal.unlink()  # success was committed; do not roll a completed install back
            return
    restore = []
    for name in (name for name in GENERATED if name in originals):
        target = regular_path(term / name)
        original_hash = originals[name]
        content = None
        if original_hash is not None:
            original = regular_path(backup / name)
            if not original.is_file() or digest(original) != original_hash:
                raise InstallError(f"Un respaldo fue modificado ({original}); no se restauro automaticamente." + fix_file)
            content = original.read_bytes()
        current = digest(target) if target.is_file() else None
        if current == original_hash:
            continue
        if name not in expected or current != expected[name]:
            raise InstallError(f"Hay cambios personales despues de una interrupcion en {target}. No se descartaron." + fix_file)
        restore.append((target, content))
    # Validate every file before changing any; unknown concurrent user edits survive.
    for target, content in restore:
        if content is None:
            target.unlink()
        else:
            atomic_bytes(target, content)
    journal.unlink()


def native(command, cwd, state, label, capture=False):
    """Small JSON/Git queries may be captured; lengthy installer output goes to disk."""
    stdout, stderr = state / (label + ".stdout.log"), state / (label + ".stderr.log")
    options = dict(cwd=cwd, stdin=subprocess.DEVNULL,
                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    with stderr.open("wb") as errors:
        if capture:
            result = subprocess.run(command, stdout=subprocess.PIPE, stderr=errors, **options)
            stdout.write_bytes(result.stdout)
        else:
            with stdout.open("wb") as output:
                result = subprocess.run(command, stdout=output, stderr=errors, **options)
    return result


def git(fork, *args):
    result = subprocess.run(["git", "-C", str(fork), *args], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    if result.returncode:
        raise InstallError("No se pudo comprobar el repositorio Strata; no se descarto ningun cambio.")
    return result.stdout.decode("utf-8").strip()


def origin_name(value):
    value = value.strip().lower().removesuffix("/").removesuffix(".git")
    for prefix in ("https://github.com/", "ssh://git@github.com/", "git@github.com:"):
        if value.startswith(prefix):
            return value[len(prefix):]
    return ""


def source_status(fork):
    """HEAD plus the generated files (by name) that Git reports as changed or tracked."""
    if Path(git(fork, "rev-parse", "--show-toplevel")).resolve() != fork.resolve():
        raise InstallError("Strata no es la raiz del repositorio esperado.")
    if origin_name(git(fork, "remote", "get-url", "origin")) != FORK:
        raise InstallError("La carpeta Strata no corresponde al fork daandradec/Strata.")
    if git(fork, "branch", "--show-current") != BRANCH:
        raise InstallError("El fork no esta en " + BRANCH + "; no se cambio su rama.")
    generated = {TERMINAL + "/" + name: name for name in GENERATED}
    changed = git(fork, "diff", "--name-only", "HEAD").splitlines()
    if any(name not in generated for name in changed):
        raise InstallError("Hay cambios locales de codigo en Strata. Guardalos antes de instalar.")
    # Never execute an untracked replacement for a trusted entry point.
    git(fork, "ls-files", "--error-unmatch", *ENTRY_POINTS)
    tracked = {generated[name] for name in git(fork, "ls-files", "--", *generated).splitlines() if name in generated}
    return git(fork, "rev-parse", "HEAD"), [generated[name] for name in changed], tracked


def value(args, flag):
    if args.count(flag) != 1:
        raise InstallError("La configuracion no coincide con el perfil automatico.")
    index = args.index(flag) + 1
    if index >= len(args) or args[index].startswith("--"):
        raise InstallError("Configuracion incompleta.")
    return args[index]


def asset(candidate, parent, directory=False):
    if not Path(candidate).is_absolute():
        raise InstallError("La configuracion debe usar rutas absolutas del equipo actual.")
    candidate, parent = regular_path(candidate), regular_path(parent)
    if not candidate.is_absolute() or not candidate.resolve().is_relative_to(parent.resolve()):
        raise InstallError("La configuracion contiene rutas de otra instalacion.")
    if directory:
        if not candidate.is_dir():
            raise InstallError("Faltan directorios del modelo.")
    elif not candidate.is_file() or candidate.stat().st_size == 0:
        raise InstallError("Faltan archivos del modelo/engine.")
    return candidate


def same(path, expected, message):
    if Path(path).resolve() != Path(expected).resolve():
        raise InstallError(message)


def profile_config(data, fork, model):
    """Checks shared by both profiles; returns (cfg, args, terminal)."""
    profile, term = PROFILES[model], terminal(fork)
    cfg = json_read(term / profile["files"][0]) or {}
    # No host means loopback: terminal/serve/server.py falls back to 127.0.0.1 (the run scripts pass no --host).
    host_ok = cfg.get("host") in (None, "127.0.0.1")
    if not cfg or cfg.get("model_name") != profile["model"] or cfg.get("port") != PORT or not host_ok:
        raise InstallError(f"La configuracion local no coincide con {profile['label']}/128K/{PORT}.")
    if any(cfg.get(key) for key in PRIVATE_KEYS):
        raise InstallError("Hay configuracion privada o hooks personalizados; no se modificaron.")
    if not isinstance(cfg.get("cwd"), str) or Path(cfg["cwd"]).resolve() != term.resolve():
        raise InstallError("La configuracion conserva rutas de otro computador.")
    args = cfg.get("args")
    if not isinstance(args, list) or not all(isinstance(item, str) for item in args):
        raise InstallError("Argumentos del engine no validos.")
    asset(term / ".venv/Scripts/python.exe", term)
    batch = asset(term / profile["files"][1], term)
    if str(fork).lower() not in batch.read_text(encoding="utf-8-sig").lower():
        raise InstallError("El batch conserva rutas antiguas.")
    return cfg, args, term


def tokenizer_files(cfg, data, expected):
    tokenizer = asset(cfg.get("tokenizer", ""), data, directory=True)
    same(tokenizer, expected, "El tokenizer pertenece a otro pack.")
    for name in ("vocab.json", "merges.txt", "token_type.json"):
        asset(tokenizer / name, data)


def check_context(text):
    # The launchers keep a context of at least 131072 and leave a larger one (262144) alone.
    if not (text or "").isdigit() or int(text) < CONTEXT:
        raise InstallError(f"El contexto debe ser de al menos {CONTEXT} tokens.")


def verify_iq3(data, fork):
    cfg, args, term = profile_config(data, fork, "IQ3_XXS")
    check_context(value(args, "--max-context"))
    asset(cfg.get("exe", ""), term)
    if "--expert-profile" in args:
        profile = value(args, "--expert-profile")
        if not Path(profile).is_absolute() or not regular_path(profile).resolve().is_relative_to(term.resolve()):
            raise InstallError("El perfil de expertos pertenece a otra instalacion.")
    pack = asset(value(args, "--pack"), data, directory=True)
    same(pack, data / "packs/iq3_xxs", "El pack pertenece a otro perfil.")
    for name in ("dense.bin", "index.txt", "native_experts.txt"):
        asset(pack / name, data)
    tokenizer_files(cfg, data, pack / "tokenizer")
    mtp = asset(value(args, "--mtp"), data, directory=True)
    same(mtp, data / "mtp/rt", "La capa MTP pertenece a otra instalacion.")
    asset(mtp / "experts.bin", data)
    # Reuse the installer's header/tensor-directory check, not a multi-GB rehash.
    spec = importlib.util.spec_from_file_location("strata_bootstrap_verifier", term / "setup.py")
    setup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(setup)
    if Path(value(args, "--native")).resolve() == Path(value(args, "--ple-gguf")).resolve():
        raise InstallError("Los dos shards del perfil no pueden ser el mismo archivo.")
    for flag in ("--native", "--ple-gguf"):
        shard = asset(value(args, flag), data)
        if not setup.whole_shard(shard):
            raise InstallError("Un shard GGUF esta incompleto; repetir la instalacion para reanudarlo.")
    return cfg


def verify_compact(data, fork):
    cfg, args, _ = profile_config(data, fork, "Compact")
    if cfg.get("exe") != COMPONENT_EXE:
        raise InstallError("La configuracion Compact no usa el engine strata-q4-lite.")
    check_context(value(args, "--max-ctx"))
    models = data / "models/qwen4-35b-a3b"
    same(asset(value(args, "--model"), data), models / "Qwen4-35B-A3B-Compact.strata", "El modelo pertenece a otro perfil.")
    ple = asset(value(args, "--ple-gguf"), data).resolve()
    if ple not in {(models / name).resolve() for name in ("Qwen4-35B-A3B-PLE-Q8_0.gguf", "Qwen4-35B-A3B-PLE-Q4.gguf")}:
        raise InstallError("La tabla PLE pertenece a otra instalacion.")
    tokenizer_files(cfg, data, data / "packs/qwen4-35b-a3b-compact/tokenizer")
    if "qwen4_mtp" in cfg and cfg["qwen4_mtp"] is not None:
        if not isinstance(cfg["qwen4_mtp"], str):
            raise InstallError("La capa MTP no es valida.")
        same(asset(cfg["qwen4_mtp"], data), models / "Qwen4-35B-A3B-MTP.strata", "La capa MTP pertenece a otra instalacion.")
    return cfg


def inside(path, parent, message):
    if not isinstance(path, str) or not Path(path).is_absolute() or not regular_path(path).resolve().is_relative_to(Path(parent).resolve()):
        raise InstallError(message)


def verify_ud(data, fork):
    """Same structure as Compact; UD reads GGUF shards (trunk + PLE shard) and pictures (vision block)."""
    cfg, args, term = profile_config(data, fork, "UD-Q4_K_XL")
    if cfg.get("exe") not in COMPONENT_EXES:
        raise InstallError("La configuracion UD-Q4_K_XL no usa el engine strata-q4-lite.")
    check_context(value(args, "--max-context"))
    models, pack = data / "models/qwen4-35b-a3b", data / "packs/qwen4-35b-a3b-ud-q4_k_xl"
    trunk = models / "trunk40.gguf"
    same(asset(value(args, "--native"), data), trunk, "El modelo pertenece a otro perfil.")
    if "--native-dense-gguf" in args:
        same(asset(value(args, "--native-dense-gguf"), data), trunk, "El modelo pertenece a otro perfil.")
    same(asset(value(args, "--ple-gguf"), data), models / "Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf",
         "La tabla PLE pertenece a otra instalacion.")
    if "--pack" in args:
        same(asset(value(args, "--pack"), data, directory=True), pack, "El pack pertenece a otro perfil.")
    if "--expert-profile" in args:
        inside(value(args, "--expert-profile"), data, "El perfil de expertos pertenece a otra instalacion.")
    tokenizer_files(cfg, data, pack / "tokenizer")
    if cfg.get("qwen4_mtp") is not None:
        if not isinstance(cfg["qwen4_mtp"], str):
            raise InstallError("La capa MTP no es valida.")
        same(asset(cfg["qwen4_mtp"], data, directory=True), models / "mtp-rt", "La capa MTP pertenece a otra instalacion.")
    vision = cfg.get("vision")
    if vision is not None:
        # Its exe is a Strata component outside both checkouts; its weights must be this install's.
        if not isinstance(vision, dict):
            raise InstallError("La configuracion de vision no es valida.")
        if "mmproj" in vision:
            inside(vision["mmproj"], models, "La vision pertenece a otra instalacion.")
            asset(vision["mmproj"], data)
        if "model" in vision:
            same(asset(vision["model"], data), trunk, "La vision pertenece a otra instalacion.")
    return cfg


def verify(data, fork, model=DEFAULT_MODEL):
    """Structural verification only: no inference or model process is launched."""
    return {"UD-Q4_K_XL": verify_ud, "IQ3_XXS": verify_iq3, "Compact": verify_compact}[model](data, fork)


def diagnose(data, fork, state, model, runner):
    """Run the read-only fork diagnostic; None when the profile may be installed, else its errors."""
    term = terminal(fork)
    check = runner([sys.executable, str(term / "setup.py"), "--bootstrap-check", "--data-dir", str(data),
                    "--bootstrap-model", model], term, state, "hardware-" + model.lower(), capture=True)
    try:
        report = json.loads(check.stdout)
    except (ValueError, TypeError) as error:
        raise InstallError("El fork no entrega un diagnostico bootstrap valido; consulta .install-state.") from error
    if not isinstance(report, dict):
        raise InstallError("El diagnostico bootstrap no es un objeto valido.")
    if type(report.get("protocol")) is not int or report["protocol"] != PROTOCOL:
        raise InstallError("El protocolo del fork no es compatible con este instalador; no se instalo el modelo.")
    if report.get("transactional_config") is not True:
        raise InstallError("El fork no ofrece configuracion recuperable; no se instalo el modelo.")
    if report.get("model") != model or report.get("context") != CONTEXT or report.get("port") != PORT:
        raise InstallError("El diagnostico del fork no corresponde al perfil solicitado; no se instalo el modelo.")
    if check.returncode or report.get("ok") is not True:
        errors = report.get("errors", [])
        return errors if isinstance(errors, list) and errors and all(isinstance(e, str) for e in errors) else ["Diagnostico incompatible."]
    return None


def owned_files(receipt, head):
    """Generated-file hashes this installer owns, or None when the receipt is from another version/commit."""
    owned = receipt.get("generated")
    if receipt.get("protocol") != PROTOCOL or receipt.get("fork_commit") != head or not isinstance(owned, dict):
        return None
    return owned


def install_profile(data, fork, state, model, source, runner, verifier):
    head, changed, tracked = source
    try:
        verifier(data, fork, model)
        return "reused"
    except InstallError:
        pass
    term, files = terminal(fork), PROFILES[model]["files"]
    receipt_path = state / "installed.json"
    receipt = json_read(receipt_path, {})
    owned = owned_files(receipt, head)
    # A file may be replaced only if this installer's receipt owns its exact bytes, or Git proves it is the
    # unchanged tracked template. Anything else (ignored/untracked or edited) is a personalization.
    def replaceable(name):
        if owned is not None and owned.get(name) == digest(term / name):
            return True
        return name in tracked and name not in changed
    if not all(replaceable(name) for name in files if (term / name).is_file()):
        raise InstallError("Hay configuracion local personalizada. No se sobrescribio; revisala antes de reinstalar.")
    before = {name: (term / name).read_bytes() if (term / name).is_file() else None for name in GENERATED}
    backup = state / ("config-backup-" + uuid.uuid4().hex)
    backup.mkdir()
    for name, content in before.items():
        if content is not None:
            (backup / name).write_bytes(content)
    journal = state / "pending.json"
    atomic_bytes(journal, encoded({"protocol": PROTOCOL, "fork_commit": head, "model": model,
                                  "fork_dir": str(fork.resolve()), "data_dir": str(data.resolve()),
                                  "backup": backup.name, "before": {name: hashlib.sha256(content).hexdigest() if content is not None else None for name, content in before.items()},
                                  "expected": {}}))
    try:
        result = runner([sys.executable, str(term / "setup.py"), "--bootstrap-install", "--data-dir", str(data),
                         "--bootstrap-model", model], term, state, "setup-" + model.lower())
        if result.returncode:
            raise InstallError(f"El instalador de {PROFILES[model]['label']} fallo. Repite el mismo comando para reanudar; consulta .install-state/setup-{model.lower()}.stderr.log.")
        verifier(data, fork, model)
        # Keep ownership of the other profile only when this installer recorded it for this commit.
        generated = {name: owned_hash for name, owned_hash in (owned or {}).items() if name in GENERATED and name not in files}
        generated.update({name: digest(term / name) for name in files})
        atomic_bytes(receipt_path, encoded({"protocol": PROTOCOL, "fork_commit": head, "transaction": backup.name,
                                            "generated": generated}))
        journal.unlink()
    except BaseException:
        recover_pending(data, fork, state, head)
        raise
    return "installed"


def prepare(data, fork, runner=native, verifier=verify, models=None):
    """Check and install the selected profiles (default UD-Q4_K_XL). One selected profile that cannot be
    installed is an error; with several (--model all) a refused/failed one is skipped, failing only if none passes."""
    models = select_models(models)
    data, fork = paths(data, fork)
    state = regular_path(data / ".install-state")
    state.mkdir(exist_ok=True)
    source = source_status(fork)
    if (state / "pending.json").exists():
        recover_pending(data, fork, state, source[0])
        source = source_status(fork)
    results, skipped = {}, {}
    for model in models:
        errors = diagnose(data, fork, state, model, runner)
        if errors is not None:
            skipped[model] = errors
        else:
            try:
                results[model] = install_profile(data, fork, state, model, source, runner, verifier)
            except InstallError as error:
                # Already rolled back; a refused or failed profile must not hide the others.
                skipped[model] = [str(error)]
        if len(models) == 1 and model in skipped:
            raise InstallError(f"No se instalo {PROFILES[model]['label']}: " + "; ".join(skipped[model]))
    if not results:
        detail = " | ".join(f"{PROFILES[model]['label']}: " + "; ".join(errors) for model, errors in skipped.items())
        raise InstallError("No se instalo ningun perfil: " + detail)
    words = {"installed": "instalado y configurado", "reused": "ya era valido; no se reinstalo"}
    parts = [f"{PROFILES[model]['label']}: {words[status]}." for model, status in results.items()]
    parts += [f"{PROFILES[model]['label']}: omitido ({'; '.join(errors)})." for model, errors in skipped.items()]
    return {"status": "installed" if "installed" in results.values() else "reused",
            "message": " ".join(parts) + " El modelo NO se inicio.", "profiles": results, "skipped": skipped}


def object_at(parent, key):
    result = parent.setdefault(key, {})
    if not isinstance(result, dict):
        raise InstallError("La configuracion de Gentle Shell tiene una estructura inesperada; no se reemplazo.")
    return result


def gentle(data, agent, models=None):
    """Register only the selected/installed profiles (default UD-Q4_K_XL); other entries stay untouched."""
    selected = select_models(models)
    data, agent = regular_path(data), regular_path(agent)
    if not agent.is_dir():
        return {"status": "absent", "message": "Gentle Shell no esta instalado; no se crearon ajustes."}
    settings_path, models_path = (regular_path(agent / name) for name in ("settings.json", "models.json"))
    settings, models = json_read(settings_path, {}), json_read(models_path, {})
    originals = {p: p.read_bytes() if p.exists() else None for p in (settings_path, models_path)}
    extension = str((data / "extensions/strata-compaction/index.ts").resolve()).replace("\\", "/")
    if not Path(extension).is_file():
        raise InstallError("Falta la extension de compactacion; no se cambiaron ajustes.")
    entries = settings.setdefault("extensions", [])
    if not isinstance(entries, list) or not all(isinstance(e, str) for e in entries):
        raise InstallError("extensions no es una lista de rutas; no se cambiaron ajustes.")
    # Retarget only this known extension; registering old+new copies would attach
    # two compaction hooks. All unrelated extension entries retain their order.
    suffix = "/extensions/strata-compaction/index.ts"
    updated_entries, inserted = [], False
    for entry in entries:
        known = Path(entry).is_absolute() and entry.replace("\\", "/").lower().endswith(suffix)
        if known:
            if not inserted:
                updated_entries.append(extension)
                inserted = True
        else:
            updated_entries.append(entry)
    if not inserted:
        updated_entries.append(extension)
    settings["extensions"] = updated_entries
    for ref in ("strata/" + PROFILES[model]["model"] for model in selected):
        override = object_at(object_at(object_at(settings, "compaction"), "modelOverrides"), ref)
        override["reserveTokens"] = 32768
        object_at(settings, "modelThinkingLevels")[ref] = "high"
    provider = object_at(object_at(models, "providers"), "strata")
    # Do not silently replace an existing private/remote provider or authentication.
    if provider.get("baseUrl") not in (None, BASE_URL):
        raise InstallError("Ya existe un proveedor strata con otra URL; no se reemplazo.")
    if provider.get("apiKey") not in (None, "", "strata-local") or provider.get("headers"):
        raise InstallError("El proveedor strata tiene autenticacion personalizada; no se reemplazo.")
    if provider.get("api") not in (None, "openai-completions"):
        raise InstallError("El proveedor strata usa otra API; no se reemplazo.")
    provider.update(baseUrl=BASE_URL, api="openai-completions", apiKey="strata-local")
    model_list = provider.setdefault("models", [])
    if not isinstance(model_list, list) or not all(isinstance(m, dict) for m in model_list):
        raise InstallError("La lista de modelos no es valida; no se cambiaron ajustes.")
    for profile in (PROFILES[name] for name in selected):
        matches = [m for m in model_list if m.get("id") == profile["model"]]
        if len(matches) > 1:
            raise InstallError("Hay entradas duplicadas del modelo; no se cambiaron ajustes.")
        model = matches[0] if matches else {}
        if model.get("headers") or model.get("apiKey") or model.get("baseUrl") not in (None, BASE_URL) or model.get("api") not in (None, "openai-completions"):
            raise InstallError("El modelo tiene transporte/autenticacion personalizada; no se reemplazo.")
        model.update(id=profile["model"], name=profile["name"], reasoning=True, input=list(profile["input"]),
                     contextWindow=CONTEXT, maxTokens=8192,
                     cost={"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0})
        if not matches:
            model_list.append(model)
    updated = {settings_path: encoded(settings), models_path: encoded(models)}
    if all(json.loads(originals[p]) == json.loads(updated[p]) for p in updated if originals[p] is not None) and all(originals[p] is not None for p in updated):
        return {"status": "unchanged", "message": "Gentle Shell ya estaba configurado."}
    # Backups inherit the agent directory's privacy, never the public data repository.
    backup = regular_path(agent / ".strata-install-backups")
    backup.mkdir(exist_ok=True)
    backup = backup / uuid.uuid4().hex
    backup.mkdir()
    for path, content in originals.items():
        if content is not None:
            (backup / path.name).write_bytes(content)
    written = []
    try:
        for path, content in updated.items():
            current = path.read_bytes() if path.exists() else None
            if current != originals[path]:
                raise InstallError("Gentle Shell cambio sus ajustes durante la instalacion; no se sobrescribieron.")
            atomic_bytes(path, content)
            written.append(path)
    except BaseException:
        for path in written:
            if path.read_bytes() == updated[path]:
                if originals[path] is None:
                    regular_path(path).unlink()
                else:
                    atomic_bytes(path, originals[path])
        raise
    return {"status": "configured", "message": f"Gentle Shell configurado ({labels(selected)}). Usa /reload o una sesion nueva.", "backup": str(backup)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("prepare", "gentle"))
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--strata-dir")
    parser.add_argument("--agent-dir")
    # Repeatable; "all" = every profile in ORDER. Without --model: UD-Q4_K_XL.
    parser.add_argument("--model", action="append", choices=(*ORDER, ALL),
                        help="perfil a instalar/registrar (repetible); all = todos; por defecto " + DEFAULT_MODEL)
    args = parser.parse_args()
    try:
        models = select_models(args.model)
        if args.action == "prepare":
            if not args.strata_dir:
                raise InstallError("Falta --strata-dir.")
            result = prepare(Path(args.data_dir), Path(args.strata_dir), models=models)
        else:
            if not args.agent_dir:
                raise InstallError("Falta --agent-dir.")
            result = gentle(Path(args.data_dir), Path(args.agent_dir), models=models)
        print(json.dumps(result, ensure_ascii=True))
        return 0
    except (InstallError, OSError, ValueError) as error:
        # Never dump JSON documents, environment variables, credentials or tracebacks.
        print(json.dumps({"status": "error", "message": str(error)}, ensure_ascii=True))
        return 1


if __name__ == "__main__":
    sys.exit(main())
