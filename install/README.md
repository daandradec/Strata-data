# Instalador de un comando (Windows)

Desde la carpeta `Strata-data`, abrir `install/Instalar.bat` con doble clic, o:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install\Instalar-Strata.ps1
```

No necesita PowerShell 7 ni instalar módulos de PowerShell. Git debe estar
instalado. El fork prepara Python privado y las dependencias que falten.

## Qué instala

Dos perfiles fijos, ambos con contexto **131072 (128K)**, puerto **38181** y host
`127.0.0.1`. Se usa un modelo a la vez; se elige al arrancar:

| Perfil | Uso | Descarga aprox. | Requisito del perfil automático |
| --- | --- | --- | --- |
| Qwen3.8 IQ3_XXS (`qwen3.8-flash-next-iq3_xxs`) | calidad, predeterminado | ~76 GB | 60 GiB de RAM y GPU de 15.5 GiB de VRAM |
| Qwen4 Compact (`qwen4-35b-a3b-compact`) | velocidad | ~34 GB | 32 GiB de RAM y GPU de 11.5 GiB de VRAM |

Cada perfil se comprueba por separado (IQ3_XXS primero, luego Compact). Se
instala cada perfil que supere su comprobación. Un perfil que no la supera, que
falla al instalarse (se deshace) o cuya configuración fue personalizada a mano
(no se toca) se informa como omitido con su motivo, y el otro perfil sigue. El
instalador solo falla si **ningún** perfil queda instalado. Una configuración
sin `host` vale como `127.0.0.1`: es lo que usa el servidor por defecto.

## Qué hace

1. Obtiene `https://github.com/daandradec/Strata`, rama `qwen4-local`
   (Strata 0.2.x), en una carpeta hermana llamada `Strata`.
2. Valida el repositorio existente; no hace reset, limpieza forzada ni descarta
   cambios. Solo cambia/adelanta una rama existente si el checkout está limpio y
   necesita el protocolo de instalación. Los adelantos son `--ff-only`. Los únicos
   cambios locales admitidos son los archivos generados en `Strata\terminal\`.
3. Prepara Python con `START-HERE.bat --help` (crea `Strata\terminal\.venv`); esto
   no instala el modelo ni llama al selector/migrador de datos. Luego usa el
   diagnóstico realmente read-only
   `terminal\setup.py --bootstrap-check --data-dir <Strata-data> --bootstrap-model IQ3_XXS|Compact`
   (protocolo 2), **no** el antiguo `--check`.
4. Instala cada perfil aprobado mediante `--bootstrap-install` con el mismo
   `--bootstrap-model`: KV int8, sin visión, sin inicio automático. No mueve datos
   de otras instalaciones ni cambia el registro global de rutas de Strata. El
   instalador del fork calcula el espacio restante y reutiliza descargas válidas.
   Genera en `Strata\terminal\`: `strata-iq3_xxs.json`/`run-iq3_xxs.bat` y
   `strata-qwen4-35b-a3b-compact.json`/`run-qwen4-35b-a3b-compact.bat`.
5. Comprueba sin inferencia:
   - IQ3_XXS: rutas, engine `terminal\engine\strata.exe`, pack, tokenizer, MTP y que
     ambos GGUF estén completos según su directorio de tensores.
   - Compact: engine `component:strata-q4-lite/strata-q4-lite` (componente de
     Strata fuera del checkout), modelo, tabla PLE (Q8_0 o Q4) y MTP no vacíos en
     `Strata-data\models\qwen4-35b-a3b`, tokenizer, `--max-ctx 131072`.

El perfil automático es deliberadamente conservador: Windows x64, CPU AVX2,
GPU discreta soportada, controlador compatible y archivo de paginación adecuado.
No selecciona modos experimentales ni acepta advertencias de hardware a ciegas.
Esto **no** es el mínimo universal de Strata; equipos menores pueden seguir la
[instalación manual](../docs/manual-installation.md#otro-computador-windows).

## Arrancar

El instalador no inicia ningún modelo. Desde `Strata-data`:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start_model_qwen.ps1 -Model qwen38         # Qwen3.8 IQ3_XXS
powershell -NoProfile -ExecutionPolicy Bypass -File .\start_model_qwen.ps1 -Model qwen4-compact  # Qwen4 Compact
```

`start_web_strata.ps1` acepta el mismo `-Model`.

## Gentle Shell es opcional

Si existe `$HOME\.gentle-shell\agent`, el instalador pregunta una sola vez si se
desea integrar los modelos. Por defecto la respuesta es no. No instala Gentle
Shell ni toca autenticación o sesiones.

- `-SinGentleShell`: no preguntar ni integrar.
- `-IntegrarGentleShell`: consentimiento explícito para integrar sin preguntar.

La integración conserva otros modelos, overrides y nivel global de pensamiento.
Solo prepara el proveedor local `strata`, los modelos `qwen3.8-flash-next-iq3_xxs`
y `qwen4-35b-a3b-compact` (ventana 131072, `maxTokens` 8192), la ruta real de la
extensión, `reserveTokens=32768` y pensamiento `high` para ambos. Si el proveedor o
un modelo ya usa otra URL/autenticación, se detiene sin reemplazarlo. Los respaldos
quedan dentro de `agent/.strata-install-backups/`, con la privacidad del perfil
original, nunca en este repositorio público. Después usar `/reload` o una sesión nueva.

## Repetir y resolver errores

Se puede ejecutar otra vez: valida y reutiliza cada perfil completo, o repara
archivos propios sin volver a descargar lo válido. Una configuración modificada
por el usuario no se reemplaza para reparar. Los recibos y registros quedan en
`Strata-data/.install-state/`, ignorado por Git. Los archivos originales de
configuración se respaldan y restauran si la instalación no termina bien. Un
journal (protocolo 2: `fork_dir` es la raíz del checkout `Strata`, los archivos
viven en `Strata\terminal\`) registra los hashes previstos **antes** de
escribirlos: después de un cierre abrupto se recuperan solo cambios
demostrablemente propios. Si encuentra una edición personal posterior, se detiene
conservándola en lugar de adivinar. Un journal del instalador anterior
(protocolo 1) no se recupera automáticamente; sus respaldos se conservan.

La consola contiene todo su árbol de procesos en un Windows Job Object. Cerrarla
detiene sus propios instaladores; no mata servidores ajenos. No ejecutar dos
instaladores simultáneamente en la misma carpeta. El modelo no se inicia al final.

Si el primer clon del fork se interrumpe, el staging incompleto queda aislado en
`.install-state/`; el siguiente intento usa otro staging, sin borrar datos del
usuario. Una carpeta `Strata` ajena o un checkout con cambios se rechaza.

Una carpeta `Strata-data` preexistente y no vacía **sin Git** no permite clonar
este repo encima. Ese caso se recupera por separado según la
[guía de respaldo](../docs/backup-and-restore.md); nunca borrar pesos para clonar.

## Pruebas locales

```powershell
python -m unittest discover -s tests -p test_bootstrap.py -v
python -m unittest discover -s tests -p test_launchers.py -v
node --test tests/repository.test.mjs extensions/strata-compaction/*.test.mjs
```

Las pruebas usan repositorios temporales, hardware/instaladores ficticios y
servidores de prueba. No descargan pesos ni alteran la instalación real. La
prueba completa ejecuta el PS y worker reales dos veces contra un fork ficticio
(con la disposición `terminal\` y ambos perfiles) y comprueba que cada perfil se
instala una sola vez. GitHub Actions permanece deshabilitado.
