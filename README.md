<picture>
  <source media="(prefers-color-scheme: dark)" srcset="Design/horizontal-transparente-para-fondo-oscuro.svg">
  <img src="Design/horizontal-transparente-para-fondo-claro.svg" width="300" alt="tgvault">
</picture>

# TGVault

TGVault es un proyecto independiente que usa la API de Telegram para almacenar tus archivos. Incluye la [interfaz web original de Cloudreve 4.20.0](vendor/cloudreve-ui/README.md). El servidor Python gestiona la cuenta web y el índice SQLite de T-Drive. Los documentos cifrados se guardan en **Mensajes guardados** de tu propia cuenta de Telegram. Puedes usar el ZIP del proyecto directamente tras descomprimirlo.

Si actualizas una instalación anterior, espera a que terminen las transferencias y reinicia el servidor. En Windows abre `TGVault.cmd` y entra por la dirección raíz de la aplicación. Mantén la carpeta `state` en su sitio. Si usas Docker Compose, conserva el nombre del proyecto de Compose para reutilizar su volumen. Es posible que debas volver a iniciar sesión en la web porque ha cambiado la clave de almacenamiento del navegador. La sesión de Telegram se conserva en el servidor.

Para subir archivos, abre **Nuevo → Subir archivos** o usa el botón **+** en móvil. El menú **Vista** permite elegir entre cuadrícula y lista. El pie de inicio de sesión conserva la atribución original de Cloudreve.

La aplicación está diseñada para una cuenta personal. Incluye exploración, búsqueda, carpetas, subida por bloques, descarga, vista previa, copia, movimiento, cambio de nombre y papelera. Algunos menús de la interfaz corresponden a funciones del servidor original que aquí no se ofrecen, como administración multiusuario, enlaces públicos, WebDAV y tareas remotas.

**Una subida aceptada por TGVault indica que el servidor guardó los datos en su cola local.** Usa `status` para comprobar cuándo Telegram ha confirmado todos los bloques. Conserva una copia de seguridad independiente. Telegram puede restringir la cuenta, cambiar límites o dejar de servir mensajes. No hay garantía de capacidad ilimitada ni de permanencia.

## Inicio rápido en Windows

Necesitas Python 3.11 de 64 bits disponible como `python`. Todos los comandos siguientes se ejecutan desde la carpeta del proyecto.

1. Si vienes de T-Drive, cierra la aplicación y coloca `T-Drive_FileSystem.db` junto a `TGVault.cmd` antes del primer arranque. Sin ese archivo se crea un índice vacío.
2. Ejecuta `TGVault.cmd` con doble clic. El lanzador instala las dependencias de Python en `.venv` la primera vez. La interfaz ya está en `vendor/cloudreve-ui/web.zip`. Deja abierta esa consola.
3. Crea el administrador de TGVault con un correo y una contraseña de 12 caracteres como mínimo. El registro público permanece cerrado.
4. Introduce el API ID y el API hash de tu aplicación obtenidos en [my.telegram.org](https://my.telegram.org) en «API development tools». Sigue la [guía de Telegram](https://core.telegram.org/api/obtaining_api_id). Introduce tu teléfono con prefijo internacional, el código recibido y, si corresponde, la contraseña de verificación en dos pasos. Hazlo únicamente en tu terminal de confianza. Si has importado un índice, confirma que es la cuenta original.
5. Cuando aparezca «TGVault activo», abre [http://127.0.0.1:5212](http://127.0.0.1:5212) y entra con el correo y la contraseña web de TGVault. Para detenerlo usa Ctrl+C. El siguiente arranque reutiliza la sesión de Telegram.

Si vuelves a abrir `TGVault.cmd` con el servidor en marcha, la segunda ventana indica la dirección de la instalación activa. Puedes cerrarla con Intro. Para reiniciar, pulsa Ctrl+C en la consola original y espera a que se cierre antes de abrir el lanzador de nuevo. No borres `state/drive.lock`.

Si aparece «Invalid tgvault uri» después de actualizar, abre `/api/ui/refresh` en la misma dirección que muestra el error. Por ejemplo, usa [actualizar en localhost](http://localhost:5212/api/ui/refresh) o [actualizar en 127.0.0.1](http://127.0.0.1:5212/api/ui/refresh). La página desvincula el service worker anterior de esa dirección y vuelve al inicio. Conserva los datos del navegador y la sesión del servidor con Telegram. Cloudreve puede pedirte otra vez el correo y la contraseña web.

Para usar QR en el primer inicio ejecuta estas instrucciones en PowerShell. Omite `--import-db .\T-Drive_FileSystem.db` si empiezas sin índice.

```powershell
.\TGVault.cmd init --import-db .\T-Drive_FileSystem.db
.\TGVault.cmd login --qr
.\TGVault.cmd serve
```

Durante el funcionamiento consulta `.\TGVault.cmd status` desde otra terminal. Si Telegram revoca la sesión, detén el proceso y ejecuta `.\TGVault.cmd login`. Para cerrar la sesión de Telegram de esta instalación usa `.\TGVault.cmd logout`. El índice queda vinculado al mismo identificador de cuenta. La sesión web se gestiona por separado en el navegador.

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

Para recibir un código por teléfono elimina `--qr`. La interfaz escucha en [http://127.0.0.1:5212](http://127.0.0.1:5212). Para acceso remoto, coloca un proxy inverso HTTPS en el mismo servidor y define `TD_SITE=https://drive.ejemplo.org` antes de inicializar. Ajusta el tamaño máximo del cuerpo, los tiempos de espera y el almacenamiento temporal del proxy. Usa el mismo dominio en el navegador. Si cambia, actualiza la URL con `web-setup --site https://nuevo.ejemplo.org` con el servidor detenido.

Para volver a vincular la sesión ejecuta `docker compose stop`, después `docker compose run --rm drive login` y finalmente `docker compose up -d`. Solo una instancia puede escribir en el volumen.

## Actualización desde la primera versión

Si tienes una instancia de la primera versión con una segunda base de datos en `data/`, detén el servicio y guarda una copia de la carpeta o volumen completo. Actualiza el proyecto conservando el estado y ejecuta `.\TGVault.cmd web-setup` o `docker compose run --rm drive web-setup` tras reconstruir la imagen. Elige un correo y una nueva contraseña web. Puedes reutilizar este comando para restablecer el acceso local. Cierra las sesiones del navegador y conserva la vinculación a Telegram.

Se utiliza la última copia de los archivos reflejada en `FSitems` y `td_map`. La base antigua se conserva en disco. Las cuentas, enlaces compartidos y versiones históricas que solo existían en el servidor anterior quedan fuera de esta actualización. Comprueba los archivos después de actualizar y guarda el respaldo.

## Qué se guarda

- La aplicación lee la interfaz local y guarda la cuenta web y sus sesiones en SQLite. El servidor almacena la contraseña con scrypt y sal aleatoria. Los enlaces privados para leer archivos caducan en 15 minutos o cuando termina la sesión asociada.
- El índice activo se llama `T-Drive_FileSystem.db`. La importación lee el original en modo de solo lectura y copia las filas de `FSitems`, incluidos los campos de T-Drive. Las tablas adicionales `td_*` relacionan los archivos, los bloques, la cola y la sesión vinculada. El explorador usa directamente esta base. Evita modificarla desde otras aplicaciones.
- Los nombres incompatibles y repetidos se adaptan en la vista web. Las referencias heredadas se interpretan como identificadores de mensaje TDLib desplazados 20 bits. Se consulta Mensajes guardados y se comprueba el chat y el tamaño al abrir un archivo. Si T-Drive usó otro chat, falta el mensaje o cambia su tamaño, puede verse el nombre sin poder recuperar los bytes. El índice por sí solo no contiene los archivos originales. Los archivos nuevos multipartes necesitan TGVault para leerse.
- Los bloques nuevos se cifran individualmente con AES-256-GCM y un nonce aleatorio. Se comprueba su integridad al leerlos. La clave `master.key` permanece en el servidor. Los nombres, metadatos y datos de sesión locales requieren protección del sistema anfitrión.
- La cola persiste en `queue/` y reanuda los bloques pendientes después de reiniciar. El servidor necesita espacio para la subida completa hasta que TGVault termine de recibirla. Si el navegador interrumpe una subida sin terminar habrá que iniciarla de nuevo. Los restos de cargas incompletas se recogen automáticamente.
- Las partes tienen hasta 32 MiB. El adaptador admite hasta 10 000 partes por archivo, equivalentes a 312,5 GiB. El indicador muestra el espacio utilizado y el símbolo ∞. La barra permanece vacía porque TGVault no fija una cuota total. Telegram no garantiza almacenamiento ilimitado. Los límites reales también dependen de la cuenta, la red, el disco y el proxy. Hay un único flujo activo hacia Telegram. Se respetan las pausas de Telegram, se guardan las esperas y se reintentan fallos con intervalos crecientes. Consulta [transferencias](https://core.telegram.org/api/files), [errores](https://core.telegram.org/api/errors) y [condiciones de la API](https://core.telegram.org/api/terms).
- Evita borrar documentos `.td` desde Telegram. Al borrar definitivamente en el explorador, los bloques propios quedan apartados. Para eliminarlos de Telegram después de siete días detén el servicio y ejecuta `.\TGVault.cmd purge --confirm` o `docker compose run --rm drive purge --confirm`. La operación es irreversible y excluye mensajes heredados. Un corte entre el envío y la confirmación local puede dejar un mensaje duplicado sin referencia.

## Cifrado privado en el navegador

En **Configuración → Preferencias → Cifrado de archivos**, pulsa **Crear clave**, elige una frase larga y guarda el archivo `.tgvkey` fuera de TGVault. Usa **Abrir clave** para comprobar tu copia, introduce la frase y pulsa **Activar para nuevas subidas**. También puedes abrir una clave privada OpenSSH Ed25519 sin contraseña dedicada exclusivamente a TGVault. Evita reutilizar claves de acceso a servidores.

El modo se aplica a la cuenta. Cada pestaña necesita su propia clave abierta. Al recargar, cerrar sesión o pulsar **Bloquear**, vuelve a abrir la clave desde Preferencias. Las descargas y vistas previas se descifran en esa pestaña. Utiliza HTTPS o localhost con un navegador que admita service workers. Mantén abierta la pestaña durante la transferencia. Si usas un proxy, admite cuerpos de al menos 33 MiB.

Cada subida privada cifra el contenido antes de enviarlo. La pestaña deriva una identidad X-Wing de la semilla SSH con HKDF-SHA-256. [X-Wing](https://github.com/paulmillr/noble-post-quantum#hybrid-x-wing-kitchensink-and-others) combina [ML-KEM-768](https://csrc.nist.gov/pubs/fips/203/final) y X25519. Cada bloque usa una encapsulación nueva y AES-256-GCM. La etiqueta autentica el identificador de subida, el destinatario, la posición y el tamaño total. La copia `.tgvkey` protege la clave OpenSSH con AES-256-GCM y PBKDF2-SHA-256 con un millón de iteraciones.

El servidor ve nombres, tamaños, estructura y huellas de clave. Conserva su propia capa de cifrado para la cola y Telegram. La protección depende de la integridad del navegador y del JavaScript que sirve tu instalación. Un servidor comprometido podría entregar código alterado. El formato de TGVault carece de auditoría independiente.

**Conserva una copia de cada clave y su frase por separado.** Perderlas impide recuperar el contenido privado incluso con una copia completa del servidor. Activar o desactivar el modo solo afecta a nuevas escrituras. Para proteger un archivo anterior, vuelve a subirlo y verifica la descarga. Las copias dentro de TGVault comparten el contenido original. Puedes abrir otra clave para leer archivos antiguos. Para editarlos activa la clave correspondiente.

El cliente ya viene compilado. Para reconstruirlo usa Node.js 24 y Yarn Classic en `webcrypto/` con `yarn install --frozen-lockfile --ignore-scripts`, `yarn test` y `yarn build`. Consulta las [licencias](webcrypto/NOTICE).

## Copias de seguridad

Detén el servicio y guarda en un lugar cifrado la carpeta **state completa** en Windows o el volumen **store completo** en Docker. Incluye la cola pendiente, el índice SQLite, la configuración, la clave de cifrado y la sesión. No compartas la copia, los registros ni el QR. Quien tenga la sesión podría acceder a la cuenta. Para restaurar, recupera el conjunto completo con el servicio detenido y arranca una sola instancia. No vuelvas a ejecutar `init`. Si pierdes la clave o el índice, los mensajes cifrados por sí solos serán insuficientes.

## Pruebas

```sh
python -m pip install -r requirements.txt pytest pytest-asyncio
python -m pytest -q
```

La integración arranca el servidor Python con los recursos web incluidos y Telegram simulado. Verifica los recursos de la interfaz, la autenticación, las sesiones, la importación, la cola cifrada, las subidas por partes, las descargas parciales y la papelera. La variable opcional `TEST_INDEX` admite una ruta a una copia local de T-Drive. Mantén los índices reales fuera del repositorio.

Antes de confiar datos importantes al sistema, sube un archivo de prueba, comprueba con `status` que no quedan partes pendientes, reinicia y compara el SHA-256 de la descarga con el original. Verifica también un archivo heredado.

La [interfaz y su código fuente](vendor/cloudreve-ui/) se distribuyen con la [licencia GPL v3](vendor/cloudreve-ui/LICENSE). Consulta los [créditos y avisos de terceros](vendor/cloudreve-ui/README.md). TGVault es independiente de Telegram y T-Drive.
