# Actualizar la interfaz de Cloudreve

TGVault distribuye la interfaz web, no el servidor de Cloudreve. El paquete instalado y su procedencia están en [vendor/cloudreve-ui](../vendor/cloudreve-ui/README.md). La versión de la interfaz se lee de `version.json` dentro del ZIP. Es independiente de `drive.__version__` y del comprobador de versiones de TGVault.

## Preparar una candidata

1. Trabaja en un directorio vacío y guarda aparte el paquete estable. Descarga la distribución desde [las publicaciones oficiales de Cloudreve](https://github.com/cloudreve/cloudreve/releases) y verifica su procedencia y sus sumas antes de ejecutar el binario.
2. Ejecuta `cloudreve eject` en ese directorio. Comprime el **contenido** de `data/statics/` sin añadir un directorio padre. Deben quedar `index.html` y `version.json` en la raíz.
3. En el repositorio de Cloudreve abre la etiqueta exacta de la distribución. Sigue el enlace del submódulo `assets` a su revisión de [frontend](https://github.com/cloudreve/frontend). Conserva la fuente correspondiente, las licencias y las instrucciones de compilación de esa revisión. No des por hecho que la rama principal coincide con el binario.

Ejemplo en PowerShell desde el directorio de extracción. Usa nombres nuevos para no sobrescribir otra candidata.

```powershell
python -c "import shutil; shutil.make_archive('candidata', 'zip', 'data/statics')"
Get-FileHash -Algorithm SHA256 candidata.zip, source.tar.gz
```

## Validar

Desde la raíz de TGVault, en un entorno de desarrollo aislado y sin datos privados, instala las dependencias de desarrollo y Playwright. Las pruebas utilizan Chrome instalado y el Firefox de Playwright. Usa una máquina desechable si no confías en la distribución. Las pruebas de navegador **ejecutan** el JavaScript de la candidata.

```sh
python -m pip install -r requirements-dev.txt playwright
python -m playwright install firefox
python -m tools.check_cloudreve /ruta/candidata.zip
python -m tools.check_cloudreve /ruta/candidata.zip --run --output informe.json
```

El primer comando de validación solo lee el ZIP. Comprueba versión, rutas duplicadas, CRC, tamaño descomprimido (presupuesto de 512 MiB), módulos, idiomas, puntos de extensión y transformaciones. El segundo compara la instalación estable y la candidata con contratos HTTP y pruebas de navegador en directorios temporales separados, con un usuario de prueba y sin la sesión habitual de Telegram. No instala ninguno de los dos paquetes. El informe se crea solo si el archivo de salida no existe.

Como control se puede pasar `vendor/cloudreve-ui/web.zip` a la misma herramienta. Si es exactamente la misma ruta, reutiliza el resultado. Una coincidencia con el paquete actual no garantiza que otras distribuciones sean compatibles.

| Resultado | Salida | Qué hacer |
|---|---:|---|
| Compatible | 0 | Revisar los cambios visuales y ejecutar la suite completa. |
| Compatible con advertencias | 0 | Revisar cada integración opcional que falta. |
| Incompatible | 1 | No instalar. Corregir el adaptador o descartar la candidata. |
| Pendiente de verificación | 2 | Faltan pruebas, dependencias o un navegador. Completar la ejecución. |

Revisa `estable`, `candidata` y `nuevos_problemas`. Si falla la estable, resuelve primero su entorno. Un error debe indicar qué archivo, anclaje o prueba cambió. Para ver la traza de una prueba de navegador, repítela en una copia de desarrollo con el ZIP candidato y el caso que figure en el informe. Usa datos sintéticos.

## Dependencias de la interfaz

| Zona | Riesgo | Qué revisar |
|---|---|---|
| HTML, recursos e idiomas | Medio | `drive/browser.py` y `drive/compat.py` usan `{siteScript}`, el módulo de entrada, las rutas de recursos y las claves de los diccionarios. Mantener la CSP y la revisión por contenido. |
| Acceso y dos pasos | Alto | El formulario compilado aún requiere adaptar el correo al usuario y montar `tgv-otp`. Conservar el autocompletado, el foco de MUI y la renovación de sesión. |
| Configuración | Alto | `compat.settings` integra `tgv-privacy` y `tgv-about` en React. Comprobar el menú móvil, el historial y `/settings?tab=about`. No identificar opciones por textos traducidos. |
| Estilos y barra lateral | Medio | `drive/sidebar.html` usa clases públicas de MUI, `sidebar_bottom`, atributos propios y variables del tema. Probar teclado, zoom, temas, menús y navegación móvil. |
| Explorador, rutas y acciones | Alto | El adaptador transforma el JavaScript minificado para direcciones `tgvault://`, metadatos, detalles, papelera y menú de integridad. Revisar cambios de nombres o estructura en los módulos. |
| Transferencias y cifrado | Alto | Revisar la interceptación de peticiones, cabeceras, callbacks de subida y descarga, autenticación de bloques, progreso y reanudación. El servidor debe seguir rechazando los bloques sin protección. |
| Service worker y vistas previas | Alto | `/sw.js` sirve `drive/vault-worker.js`. No recuperar el precache ni la ruta de navegación de Workbox. Probar PDF, vídeo, HTTP Range y F5 con un perfil ya usado. |
| Asistente, recuperación y bases | Bajo en el asistente, alto al cambiar de base | La primera configuración usa sus propios recursos. El catálogo de Preferencias depende de una autorización ligada a la sesión. No intercambiar identificadores ni reutilizar permisos entre bases. |

Los módulos compilados pueden cambiar aun en una actualización menor. No basta con relajar una comprobación para aceptar una candidata. Si falta un anclaje esencial, detén la incorporación. Si falla una extensión visual secundaria, registra la advertencia y conserva las demás funciones.

## Contratos de la API

Las rutas de esta tabla son relativas a `/api/v4/`. Usan JSON salvo en transferencias binarias. El cliente envía `Authorization: Bearer …` después del acceso. Las respuestas normales llevan `code` y `data`. Comprueba también `code` cuando HTTP sea 200 (0 indica éxito, 400 petición incorrecta, 401 sesión no válida, 403 acceso denegado). Los rechazos de transporte pueden usar el código HTTP directamente.

| Método y ruta | Petición y respuesta |
|---|---|
| `GET session/prepare`, `POST session/token` | Consultar si hay segundo factor. Enviar usuario y contraseña, y el código si procede. Recibir usuario y tokens. |
| `POST session/token/refresh`, `DELETE session/token` | Renovar o cerrar sesión. Una URL privada asociada a la sesión sobrevive a la renovación, pero deja de funcionar al salir. |
| `GET file`, `GET file/info` | Enviar `uri`, `page` desde 1 y `page_size`. Verificar `files` y `pagination.total_items`. La ficha admite `id` o `uri`. |
| `PUT file/upload`, `POST file/upload/{id}/{n}` | Crear la sesión con destino y tamaño. Para cifrado, comprobar `X-TGV-Key` y `X-TGV-Signer`. Transferir el bloque binario con `X-TGV-Sealed` y `X-TGV-Signature` cuando corresponda. Con `X-TGV-Stream: 1` puede llegar `wait: true`. |
| `GET file/upload/{id}`, `DELETE file/upload` | Consultar progreso o cancelar una sesión. Comprobar reintentos y bloques pendientes. |
| `POST file/url` | Enviar `uris`. Cada entrada de `urls` contiene una URL temporal para descarga o vista previa. |
| `DELETE file`, `POST file/restore`, `DELETE file/trash` | Usar las rutas seleccionadas, distinguir envío a papelera de borrado definitivo y vaciar solo la papelera. |
| `GET user/setting`, `PATCH user/setting` | Leer el perfil y las preferencias o cambiar una opción. Comprobar el idioma después de recargar. |

Extensiones específicas de TGVault:

- `GET /api/v4/site/about` devuelve información local o el texto de `?license=project`, `cloudreve` o `crypto`. `POST` solicita una comprobación y `PUT` acepta solo `{"auto_update":true}` o `false` en ese campo. `/api/v4/file/integrity` usa `GET`, `PUT`, `POST` y `DELETE` para preferencias, progreso y verificaciones. Ambas rutas requieren sesión.
- `GET /content/{token}` y `/private/{token}` admiten `Range: bytes=inicio-fin`. Comprobar HTTP 200 para archivo completo, 206 con `Content-Range`, 416 para rangos imposibles y 404 para enlaces inválidos. En el segundo caso el navegador abre el contenido protegido.
- `GET` y `PUT /api/ui/privacy` usan la cookie temporal `tgv_preference` y `X-TGV-Preference: 1`. Son respuestas JSON directas. Verificar origen y autenticación reforzada al realizar cambios. Sin autorización debe devolver HTTP 401.
- `GET /api/ui/privacy/catalogs` lista las bases locales y la activa. `POST` distingue acciones mediante `action`, entre ellas `search`, `create`, `switch`, `restore`, `rename` y `delete`. Verificar `Origin`, permisos y confirmación de las operaciones. Un conflicto (409), una espera de Telegram (429) o un servicio no disponible (503) no deben provocar un reemplazo automático.

## Incorporación y reversión

1. Solo tras validar, prepara en una rama de desarrollo el ZIP, el código fuente correspondiente y los avisos legales. Actualiza la procedencia y las sumas en `vendor/cloudreve-ui/README.md` y las comprobaciones del paquete en las pruebas. No cambies las sumas solo para hacer pasar un fallo.
2. Si cambió `webcrypto/`, ejecuta `yarn install --frozen-lockfile`, `yarn test` y `yarn build` desde ese directorio. Incluye los recursos generados.
3. Desde la raíz ejecuta `python -m pytest -q`, `ruff check drive tests` y `ruff format --check drive tests`. Prueba en perfiles nuevos y con caché previa. Revisa las versiones de escritorio y móvil antes de distribuir.
4. Antes de desplegar conserva la versión estable completa y realiza una [copia de seguridad](../README.md#copias-de-seguridad). Detén el servicio para sustituir los archivos del programa y reinícialo al terminar.
5. Para volver atrás, detén el servicio y restaura el código y los archivos originales de la misma versión estable, incluidos el ZIP, el adaptador y los recursos de cifrado. Verifica las sumas, arranca y recarga normalmente. No sobrescribas datos ni claves. Si también cambió el esquema de datos, prueba primero la reversión sobre una copia aislada.
