# TelegramDrive

Almacenamiento personal con la interfaz y el servidor oficiales de [Cloudreve 4.20.0](https://github.com/cloudreve/cloudreve/releases/tag/4.20.0), una copia compatible con el esquema SQLite de T-Drive y documentos cifrados en **Mensajes guardados** de tu propia cuenta de Telegram.

**Una subida aceptada por Cloudreve indica que el servidor guardó los datos en su cola local.** Usa `status` para comprobar cuándo Telegram ha confirmado todos los bloques. Conserva una copia de seguridad independiente. Telegram puede restringir la cuenta, cambiar límites o dejar de servir mensajes. No hay garantía de capacidad ilimitada ni de permanencia.

## Inicio rápido en Windows

Necesitas Python 3.11 de 64 bits disponible como `python`. Todos los comandos siguientes se ejecutan desde la carpeta del proyecto.

1. Si vienes de T-Drive, cierra la aplicación y coloca `T-Drive_FileSystem.db` junto a `TelegramDrive.cmd` antes del primer arranque. Sin ese archivo se crea un índice vacío.
2. Ejecuta `TelegramDrive.cmd` con doble clic. El lanzador instala las dependencias en `.venv` y verifica la suma SHA-256 del binario oficial. Deja abierta esa consola.
3. Crea el administrador de Cloudreve con un correo y una contraseña de 12 caracteres como mínimo. Se desactiva el registro público después de preparar la cuenta.
4. Introduce el API ID y el API hash de tu aplicación obtenidos en [my.telegram.org](https://my.telegram.org) en «API development tools». Sigue la [guía de Telegram](https://core.telegram.org/api/obtaining_api_id). Introduce tu teléfono con prefijo internacional, el código recibido y, si corresponde, la contraseña de verificación en dos pasos. Hazlo únicamente en tu terminal de confianza. Si has importado un índice, confirma que es la cuenta original.
5. Cuando aparezca «TelegramDrive activo», abre [http://127.0.0.1:5212](http://127.0.0.1:5212) y entra con el correo y la contraseña de Cloudreve. Para detenerlo usa Ctrl+C. El siguiente arranque reutiliza la sesión de Telegram.

Para usar QR en el primer inicio ejecuta estas instrucciones en PowerShell. Omite `--import-db .\T-Drive_FileSystem.db` si empiezas sin índice.

```powershell
.\TelegramDrive.cmd init --import-db .\T-Drive_FileSystem.db
.\TelegramDrive.cmd login --qr
.\TelegramDrive.cmd serve
```

Durante el funcionamiento consulta `.\TelegramDrive.cmd status` desde otra terminal. Si Telegram revoca la sesión, detén el proceso y ejecuta `.\TelegramDrive.cmd login`. Para cerrar la sesión de Telegram de esta instalación usa `.\TelegramDrive.cmd logout`. El índice queda vinculado al mismo identificador de cuenta. La sesión web se gestiona por separado en Cloudreve.

## Docker Compose

Se admiten Linux amd64 y arm64. La configuración monta un volumen persistente llamado `store`. Usa un sistema de archivos local compatible con SQLite. Comprueba el espacio disponible para la cola antes de empezar.

```sh
docker compose build
docker compose run --rm drive init
docker compose run --rm drive login --qr
docker compose up -d
docker compose exec drive status
```

Para importar T-Drive, sustituye **solo el comando init** por el siguiente. El fichero debe existir y ser legible por el usuario 10001 del contenedor. Utiliza una copia cerrada y coherente de SQLite.

```sh
docker compose run --rm -v "${PWD}/T-Drive_FileSystem.db:/import.db:ro" drive init --import-db /import.db
```

Para recibir un código por teléfono elimina `--qr`. La interfaz escucha en [http://127.0.0.1:5212](http://127.0.0.1:5212). Para acceso remoto, coloca un proxy inverso HTTPS en el mismo servidor y define `TD_SITE=https://drive.ejemplo.org` antes de inicializar. Ajusta el tamaño máximo del cuerpo, los tiempos de espera y el almacenamiento temporal del proxy. Si cambia el dominio, actualiza la URL en la administración de Cloudreve. Mantén el puerto interno 15213 privado.

Para volver a vincular la sesión ejecuta `docker compose stop`, después `docker compose run --rm drive login` y finalmente `docker compose up -d`. Solo una instancia puede escribir en el volumen.

## Qué se guarda

- Cloudreve conserva su base `data/cloudreve.db` para los usuarios, permisos, versiones, papelera y archivos. Al iniciar se configura su política de almacenamiento S3 en modo de transferencia por el servidor. La pasarela interna escucha en loopback y comprueba la firma de las solicitudes. No cambies la política ni la versión de Cloudreve sin probar la migración.
- El índice activo se llama `T-Drive_FileSystem.db`. La importación lee el original en modo de solo lectura y copia las filas de `FSitems`, incluidos los campos de T-Drive. Las tablas adicionales `td_*` relacionan los archivos, los bloques, la cola y la sesión vinculada. La vista del administrador se sincroniza desde Cloudreve cada tres segundos. Esta es una instalación personal de una cuenta. No edites ambos índices en paralelo.
- Los nombres incompatibles y repetidos se adaptan en la vista web. Las referencias heredadas se interpretan como identificadores de mensaje TDLib desplazados 20 bits. Se consulta Mensajes guardados y se comprueba el chat y el tamaño al abrir un archivo. Si T-Drive usó otro chat, falta el mensaje o cambia su tamaño, puede verse el nombre sin poder recuperar los bytes. El índice por sí solo no contiene los archivos originales. Los archivos nuevos multipartes necesitan TelegramDrive para leerse.
- Los bloques nuevos se cifran individualmente con AES-256-GCM y un nonce aleatorio. Se comprueba su integridad al leerlos. La clave `master.key` permanece en el servidor. Los nombres, metadatos y datos de sesión locales requieren protección del sistema anfitrión.
- La cola persiste en `queue/` y reanuda los bloques pendientes después de reiniciar. El servidor necesita espacio para la subida completa hasta que Cloudreve termine de recibirla. Si el navegador interrumpe una subida sin terminar habrá que iniciarla de nuevo. Los restos de cargas incompletas se recogen automáticamente.
- Las partes tienen hasta 32 MiB. El adaptador admite hasta 10 000 partes por archivo, equivalentes a 312,5 GiB. La cuota administrativa se configura en 1 EiB. Los límites reales también dependen de la cuenta, la red, el disco y el proxy. Hay un único flujo activo hacia Telegram. Se respetan las pausas de Telegram, se guardan las esperas y se reintentan fallos con intervalos crecientes. Consulta [transferencias](https://core.telegram.org/api/files), [errores](https://core.telegram.org/api/errors) y [condiciones de la API](https://core.telegram.org/api/terms).
- Evita borrar documentos `.td` desde Telegram. Al borrar definitivamente en Cloudreve, los bloques propios quedan apartados. Para eliminarlos de Telegram después de siete días detén el servicio y ejecuta `.\TelegramDrive.cmd purge --confirm` o `docker compose run --rm drive purge --confirm`. La operación es irreversible y excluye mensajes heredados. Un corte entre el envío y la confirmación local puede dejar un mensaje duplicado sin referencia.

## Copias de seguridad

Detén el servicio y guarda en un lugar cifrado la carpeta **state completa** en Windows o el volumen **store completo** en Docker. Incluye la cola pendiente, las dos bases de datos, la configuración, la clave de cifrado y la sesión. No compartas la copia, los registros ni el QR. Quien tenga la sesión podría acceder a la cuenta. Para restaurar, recupera el conjunto completo con el servicio detenido y arranca una sola instancia. No vuelvas a ejecutar `init`. Si pierdes la clave o el índice, los mensajes cifrados por sí solos serán insuficientes.

## Pruebas

```sh
python -m pip install -r requirements.txt pytest pytest-asyncio
python install_cloudreve.py .work/bin
CLOUDREVE_BIN="$PWD/.work/bin/cloudreve" python -m pytest -q
```

La integración ejecuta Cloudreve real en puertos locales y usa Telegram simulado. Prueba registro, autenticación, importación, subida simple y multiparte, vaciado de la cola, recuperación remota, rangos, renombrado y borrado. Sin `CLOUDREVE_BIN` se omite esa prueba. La variable opcional `TEST_INDEX` admite una ruta a una copia local de T-Drive. No subas índices reales al repositorio.

Antes de confiar datos importantes al sistema, sube un archivo de prueba, comprueba con `status` que no quedan partes pendientes, reinicia y compara el SHA-256 de la descarga con el original. Verifica también un archivo heredado.

Cloudreve se descarga sin modificaciones y su licencia se conserva junto al ejecutable. El proyecto es independiente de Cloudreve, Telegram y T-Drive.
