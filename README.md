# Strata-data

Personalizaciones y lanzadores para [tu fork de Strata](https://github.com/daandradec/Strata/tree/strata-local-installation).

## Otro computador (Windows)

1. Clona este repositorio en una carpeta nueva.
2. Abre **`install/Instalar.bat` con doble clic**.
3. Espera a que indique `Listo`.

Si prefieres PowerShell, desde la carpeta del repo ejecuta un solo comando:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install\Instalar-Strata.ps1
```

El script descarga tu fork en la carpeta hermana `Strata`, selecciona
`qwen4-local`, instala lo necesario y configura **Qwen4 UD-Q4_K_XL** con 128K de
contexto y puerto 38181. Si ya está preparado, lo reutiliza. El modelo **no se
inicia automáticamente**. Si detecta Gentle Shell, pregunta si quieres integrarlo
con respaldo de tus ajustes.

Para elegir otro modelo, añade `-Modelo` al comando (o a `Instalar.bat` desde una
consola):

| `-Modelo` | Instala | Descarga aprox. | Requisito |
| --- | --- | --- | --- |
| `ud-q4` (predeterminado) | Qwen4 UD-Q4_K_XL, lee imágenes | ~41 GB | 60 GiB de RAM y GPU de 15.5 GiB |
| `compact` | Qwen4 Compact | ~34 GB | 32 GiB de RAM y GPU de 11.5 GiB |
| `qwen38` | Qwen3.8 IQ3_XXS | ~76 GB | 60 GiB de RAM y GPU de 15.5 GiB |
| `todos` | los tres, en ese orden | ~151 GB | cada uno el suyo |

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install\Instalar-Strata.ps1 -Modelo todos
```

Necesitas Windows x64, Git, controlador compatible y hardware suficiente. No instala
drivers ni fuerza un equipo incompatible. [Detalles y opciones](install/README.md).

## Usar Strata

Desde esta carpeta, elige **uno** de los dos lanzadores:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start_model_qwen.ps1
# O con interfaz web:
powershell -NoProfile -ExecutionPolicy Bypass -File .\start_web_strata.ps1
```

Sin escribir comandos: haz doble clic en **`Iniciar-Strata.bat`**, o clic derecho sobre
`start_model_qwen.ps1` → **Ejecutar con PowerShell**. Aparece una ventana para elegir
**Qwen4 UD-Q4_K_XL** (por defecto con Enter: calidad y prompts largos rápidos, lee imágenes;
ver [la comparación](docs/qwen4-vs-qwen38.md)) o **Qwen4 Compact** (respuestas cortas al
instante); *Cancelar* no inicia nada.
Desde una terminal, `-Model qwen4-ud` o `-Model qwen4-compact` eligen sin ventana; sin
`-Model` se inicia Qwen4 UD-Q4_K_XL. El contexto es de al menos 128K (131072 tokens): si la
configuración tiene menos, se sube a 131072; si tiene más (por ejemplo 262144), se respeta.

Qwen3.8 IQ3_XXS se borró de este PC, pero su código sigue aquí: tras volver a instalarlo
(`Instalar-Strata.ps1 -Modelo qwen38`), `-Model qwen38` funciona otra vez. Sin el modelo instalado,
indica qué archivo falta.

Mantén abierta la consola que cargó el modelo. Los lanzadores no matan procesos ajenos.

## Datos y respaldo

Git guarda el código, los lanzadores y la extensión, **no** los modelos, cachés,
credenciales o sesiones. No borres una carpeta de datos existente para poder clonar.
GitHub Actions está deshabilitado; las pruebas se ejecutan solo localmente.

- [Instalador: seguridad, opciones y pruebas](install/README.md)
- [Instalación manual avanzada](docs/manual-installation.md#otro-computador-windows)
- [Respaldo y recuperación](docs/backup-and-restore.md)
- [Extensión de compactación](extensions/strata-compaction/README.md)
