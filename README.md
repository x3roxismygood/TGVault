<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="Design/horizontal-transparente-para-fondo-oscuro.svg">
  <img src="Design/horizontal-transparente-para-fondo-claro.svg" width="340" alt="TGVault">
</picture>

Gestor de archivos personal que utiliza Telegram como almacenamiento ilimitado.

[![Test](https://github.com/x3roxismygood/TGVault/actions/workflows/test.yml/badge.svg)](https://github.com/x3roxismygood/TGVault/actions/workflows/test.yml)
![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-amd64-2496ED?logo=docker&logoColor=white)
![Cloudreve UI](https://img.shields.io/badge/UI-Cloudreve%204.20.0-199DE3)
[![Último commit](https://img.shields.io/github/last-commit/x3roxismygood/TGVault)](https://github.com/x3roxismygood/TGVault/commits/main)

[![Stars](https://img.shields.io/github/stars/x3roxismygood/TGVault?style=social)](https://github.com/x3roxismygood/TGVault/stargazers)
[![Forks](https://img.shields.io/github/forks/x3roxismygood/TGVault?style=social)](https://github.com/x3roxismygood/TGVault/forks)
[![Issues](https://img.shields.io/github/issues/x3roxismygood/TGVault)](https://github.com/x3roxismygood/TGVault/issues)

<!-- Activa estas insignias cuando existan un LICENSE en la raíz y una primera release.
[![Licencia](https://img.shields.io/github/license/x3roxismygood/TGVault)](LICENSE)
[![Release](https://img.shields.io/github/v/release/x3roxismygood/TGVault)](https://github.com/x3roxismygood/TGVault/releases/latest)
-->

[Inicio rápido](#inicio-rápido) -
[Cifrado](#cifrado) -
[Configuración](#configuración) -
[Reportar un fallo](https://github.com/x3roxismygood/TGVault/issues/new)

</div>

![Explorador de archivos de TGVault con datos de ejemplo](docs/screenshot.png)

> [!WARNING]
> TGVault no sustituye a una copia de seguridad. Telegram puede restringir cuentas, cambiar límites o dejar de servir mensajes. Guarda siempre otra copia de lo importante.

## Índice

- [Características](#características)
- [Cómo funciona](#cómo-funciona)
- [Inicio rápido](#inicio-rápido)
- [Actualización](#actualización)
- [Comandos](#comandos)
- [Configuración](#configuración)
- [Cifrado](#cifrado)
- [Importar desde T-Drive](#importar-desde-t-drive)
- [Copias de seguridad](#copias-de-seguridad)
- [Problemas conocidos](#problemas-conocidos)
- [Desarrollo](#desarrollo)
- [Licencias y créditos](#licencias-y-créditos)

## Características

- Explorador web con carpetas, búsqueda, vista previa, copia, movimiento, renombrado y papelera.
- Almacenamiento en los *Mensajes guardados* de tu cuenta de Telegram.
- Tres modos de seguridad. En Estándar los archivos se guardan en claro. Aumentada y Máxima cifran en el navegador.
- Cola persistente que reanuda los envíos pendientes tras un reinicio.
- Subidas por bloques de 32 MiB, hasta 312,5 GiB por archivo según el diseño del adaptador.
- Ejecución en Windows y Docker, con la interfaz web incluida.

TGVault está pensado para una sola cuenta personal. No ofrece multiusuario, enlaces públicos, WebDAV ni tareas remotas, aunque algunos menús heredados de Cloudreve los mencionen.

## Cómo funciona

```mermaid
flowchart LR
    A[Navegador] -->|HTTP| B[Servidor TGVault]
    B --> C[(Base de datos SQLite)]
    B --> D[Cola local según el modo]
    D -->|API de Telegram| E[Mensajes guardados]
```

Una subida aceptada solo significa que está en la cola local. Usa `status` para confirmar que Telegram ha recibido todos los bloques.

## Inicio rápido

### Requisitos

- Una cuenta de Telegram.
- Un API ID y un API hash de [my.telegram.org](https://my.telegram.org) ([guía oficial](https://core.telegram.org/api/obtaining_api_id)).
- Python 3.11 o posterior de 64 bits, o Docker con Compose.
- Espacio libre para la cola y para las descargas grandes. Cada descarga puede usar un archivo temporal cifrado de unos 32 MiB. Se admiten hasta 32 descargas simultáneas. Si se alcanza el límite, el servidor responde con HTTP 503 y pide reintentar en dos segundos. Una escritura bloqueada se cancela al cabo de 60 segundos.

### Descarga

```sh
git clone https://github.com/x3roxismygood/TGVault.git
cd TGVault
```

También puedes [descargar el ZIP](https://github.com/x3roxismygood/TGVault/archive/refs/heads/main.zip).

### Windows

1. Haz doble clic en `TGVault.cmd`. La primera vez instala las dependencias.
2. Crea el administrador web con un nombre de usuario y una contraseña de al menos 12 caracteres.
3. Cuando veas «TGVault activo», abre <http://127.0.0.1:5212>.
4. Para vincular la cuenta, introduce en la consola tu API ID, API hash, teléfono y código de Telegram (y la contraseña 2FA si la usas).
5. Si TGVault encuentra una copia en Mensajes guardados, escribe `RESTAURAR` para [recuperar la base de datos](#base-de-datos-en-mensajes-guardados).

Para detenerlo, pulsa `Ctrl+C`.

<details>
<summary><b>Iniciar sesión con código QR</b></summary>

```powershell
.\TGVault.cmd init
.\TGVault.cmd login --qr
.\TGVault.cmd serve
```

</details>

### Docker Compose

```sh
docker compose build
docker compose run --rm drive init
docker compose run --rm drive login --qr
docker compose up -d
docker compose exec drive python -m drive status
```

<details>
<summary><b>Linux y macOS sin Docker</b></summary>

```sh
python3.11 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python -m drive init
python -m drive login --qr
python -m drive serve
```

</details>

## Actualización

1. Detén el servicio y haz una [copia completa](#copias-de-seguridad) antes de actualizar. Conserva también la versión anterior del programa.
2. Actualiza el código con `git pull --ff-only` o extrae el ZIP en una carpeta nueva conservando la misma ubicación de `TD_HOME`.
3. En Windows abre `TGVault.cmd`. Si cambió `requirements.txt`, el lanzador reinstala las dependencias. En Linux o macOS activa el entorno virtual, ejecuta `python -m pip install -r requirements.txt` y luego `python -m drive serve`. Con Docker usa `docker compose up -d --build` desde el mismo proyecto y conserva los volúmenes `store` y `keys`.
4. La base de datos se actualiza al iniciar el servidor. Comprueba `status` y abre un archivo conocido. No vuelvas a ejecutar `init`.

## Comandos

| Comando | Descripción |
|---|---|
| `init [--import-db RUTA] [--site URL]` | Crea la instalación y la cuenta web |
| `init --restore-index ARCHIVO` | Restaura la base de datos de Estándar o prepara la recuperación en Preferencias si está cifrada |
| `login [--qr]` | Vincula la sesión de Telegram |
| `serve` | Arranca el servidor |
| `start` | Vincula si hace falta y arranca |
| `status` | Muestra la cola, la última copia de la base de datos y las esperas de Telegram |
| `web-setup [--site URL]` | Restablece el acceso web y cierra sus sesiones |
| `logout` | Cierra la sesión de Telegram |
| `privacy-reset --confirm` | Vuelve a Estándar, cancela las subidas privadas incompletas, cierra las sesiones y pausa la copia de la base de datos |
| `purge --confirm` | Elimina de Telegram los bloques retirados hace más de 7 días |

Cómo ejecutarlos:

| Entorno | Formato |
|---|---|
| Windows | `.\TGVault.cmd <comando>` |
| Docker, consultar estado | `docker compose exec drive python -m drive status` |
| Docker, resto (servidor parado) | `docker compose run --rm drive <comando>` |
| Linux y macOS | `python -m drive <comando>` |

Salvo `status`, detén el servidor antes de usar estos comandos de gestión.

`purge` es irreversible. No incluye los mensajes heredados de T-Drive.

## Configuración

| Variable | Valor por defecto | Descripción |
|---|---|---|
| `TD_HOME` | `state` (Docker: `/state`) | Carpeta de datos |
| `TD_KEY_DIR` | `~/.local/share/tgvault` (Docker: `/keys`) | Directorio de la clave del servidor en Linux y macOS. Elígelo antes de activar el cifrado y mantenlo fuera de `TD_HOME` |
| `TD_LISTEN` | `127.0.0.1:5212` (Docker: `0.0.0.0:5212`) | Dirección y puerto de escucha. Para IPv6 usa corchetes, por ejemplo `[::1]:5212` |
| `TD_SITE` | `http://127.0.0.1:5212` | URL pública, usada por `init` y `web-setup` |
| `TD_TRUSTED_PROXIES` | Vacío | IP de los proxies de confianza separadas por comas |
| `TEST_INDEX` | Vacío | Solo para pruebas. Ruta de una base de datos de T-Drive de prueba |

Los enlaces se abren en el origen del navegador. Usa una misma dirección para conservar las preferencias y la sesión.

<details>
<summary><b>Acceso remoto con HTTPS</b></summary>

1. Coloca un proxy inverso HTTPS en el mismo servidor.
2. Define `TD_SITE=https://drive.ejemplo.org` antes de `init`. En una instalación existente, usa `web-setup --site`.
3. Permite en el proxy cuerpos de al menos 33 MiB y ajusta los tiempos de espera.

El inicio de sesión admite ocho fallos por minuto y dirección IP. Configura `TD_TRUSTED_PROXIES` solo si el proxy inmediato establece o añade la IP real del cliente al final de `X-Forwarded-For`. Sin esa configuración se usa la IP de la conexión.

No expongas TGVault a Internet por HTTP sin cifrar.

</details>

## Cifrado

Elige el modo en **Ajustes → Preferencias**. Todos requieren nombre de usuario y contraseña. Al actualizar, el usuario es la parte del correo anterior a la `@`. El apodo y la foto se cambian en **Perfil personal** y no afectan al inicio de sesión. En la misma pantalla puedes cambiar la contraseña, cerrar otras sesiones y activar la verificación en dos pasos. Añade la clave TOTP al autenticador, confirma el primer código y guarda los diez códigos de recuperación. Cada uno sirve una vez.

| Modo | Contenido en la cola y en Telegram | Recuperación de la base de datos |
|---|---|---|
| Estándar | Legible. Es el modo inicial. | La copia en Telegram se restaura sin clave |
| Aumentada | AES-256-GCM en el navegador | Contraseña de cifrado |
| Máxima | X-Wing y AES-256-GCM en el navegador | Clave SSH dedicada o llave de acceso compatible con PRF |

> **Estándar**. Telegram y quien acceda a tu cuenta o a este servidor pueden leer tus archivos.

En Aumentada y Máxima, TGVault cifra también `tgvault.db` con SQLCipher. Si ya usas uno de estos modos, la conversión se hace en el siguiente arranque. Deja espacio libre para una segunda copia de la base. TGVault comprueba la copia cifrada antes de sustituir la anterior. Al volver a Estándar se conserva el cifrado local, pero las próximas copias de Telegram serán legibles.

La clave local es independiente de tu contraseña de cifrado, clave SSH o llave de acceso. El servidor puede abrir la base al reiniciarse y completar la cola con el navegador cerrado. La clave local no se envía a Telegram.

Las instalaciones que usaban cifrado en el servidor pasan a Estándar para las nuevas subidas. Antes de actualizar, guarda una copia completa de `state`. Si tienes bloques antiguos cifrados en el servidor, conserva sus claves y elige Aumentada o Máxima para sincronizar la base de datos. El cambio se aplica a escrituras nuevas. La protección indicada en cada archivo se mantiene al moverlo, copiarlo o restaurarlo de la papelera. Para proteger un archivo anterior, vuelve a subirlo.

En **Ajustes → Preferencias**, el modo activo aparece en azul. Pulsa **Configurar** para elegir otro o **Modificar** para gestionar el actual.

- **Aumentada**. Elige una contraseña de cifrado de al menos 14 caracteres, distinta de la de acceso. La necesitarás para abrir los archivos y recuperar la copia de Telegram.
- **Máxima**. Usa una clave privada OpenSSH Ed25519 dedicada sin contraseña o una llave de acceso compatible con PRF. No reutilices una identidad de acceso ni publiques la parte pública de la clave SSH. Para las llaves de acceso abre TGVault por HTTPS o en `http://localhost:5212` y conserva el mismo dominio al reinstalar.
- **Estándar**. Tanto el contenido de las nuevas subidas como la copia de la base de datos quedan legibles en Telegram. Esto incluye los nombres de archivos y carpetas, incluso de los archivos que sigan cifrados.

Al cambiar de modo o de clave, abre la clave actual y confirma la contraseña de acceso y el segundo factor, si lo usas. Después de recargar la pestaña, vuelve a desbloquear el cifrado. Para leer archivos anteriores entra en Aumentada y pulsa **Abrir con otra contraseña**, o en Máxima y pulsa **Abrir con otra clave**. Conserva los archivos `.tgvault` y `.tgvkey` antiguos y sus contraseñas.

En Máxima, **Modificar → Cambiar clave** permite conservar los archivos anteriores con su protección original o migrar también los que usan la clave activa, incluidos los de la papelera. Para migrar se necesitan las dos claves, espacio local para los bloques nuevos y mantener la pestaña abierta. El navegador vuelve a cifrar los bloques. Confirma el cambio cuando termine la preparación. Comprueba los envíos con `status` y espera a que se actualice la copia en Telegram. Conserva la clave anterior mientras alguna copia la necesite.

Si pierdes la clave, detén el servidor y ejecuta `privacy-reset --confirm`. La consola permite reanudar las escrituras en Estándar. Los archivos anteriores siguen necesitando su clave original. Antes de reactivar la sincronización, comprueba el modo elegido para la copia. Consulta las [limitaciones de seguridad](SECURITY.md).

## Importar desde T-Drive

TGVault guarda la estructura de carpetas y las referencias a los archivos en `TD_HOME/instance/tgvault.db`. Si actualizas una instalación anterior, al arrancar convierte su base de datos en una copia aparte y conserva la cuenta, la configuración, la papelera y la cola. Mientras exista `tgvault.db`, el archivo anterior no se vuelve a importar. Conserva el original en un lugar seguro y evita arrancar dos versiones sobre la misma instalación.

Cierra T-Drive y usa una copia coherente de `T-Drive_FileSystem.db`, con la misma cuenta de Telegram.

- **Windows:** colócala junto a `TGVault.cmd` antes del primer arranque.
- **Docker:** sustituye el comando `init` por este. El usuario 10001 debe poder leer el archivo.

```sh
docker compose run --rm -v "${PWD}/T-Drive_FileSystem.db:/import.db:ro" drive init --import-db /import.db
```

Al crear la cuenta, `init` busca primero la base en `TD_HOME` y luego en el directorio de trabajo. Si la encuentra, avisa antes de pedir el nombre de usuario. También puedes indicar la ruta con `--import-db`. El original se abre solo para lectura. Si usas `--restore-index`, se omite la búsqueda.

La base de datos no contiene los archivos. Si faltan mensajes, cambiaron de tamaño o estaban en otro chat, puede que veas el nombre pero no puedas descargarlo.

## Copias de seguridad

### Base de datos en Mensajes guardados

En **Ajustes → Preferencias**, «Sincronizar la base de datos en Mensajes guardados» viene marcado por defecto. TGVault cifra la copia para la contraseña de Aumentada o la clave de Máxima. En Estándar guarda una copia SQLite sin cifrar. La base de datos SQLite local sigue disponible para sincronizar con el navegador cerrado. Actualiza `tgvault.db.tgv` editando el mismo mensaje. También reconoce las copias anteriores llamadas `T-Drive_FileSystem.db.tgv`. Agrupa los cambios y espera a que se envíen los bloques en cola. Al desmarcar la opción, la última copia se conserva.

La copia incluye las carpetas, los anclajes, la papelera y las referencias a los archivos. La foto de perfil, las sesiones, las credenciales y las subidas incompletas se quedan en el servidor. Para los archivos privados también necesitas su clave original.

Para recuperar la base de datos, detén la instancia anterior. Crea la nueva con `init` y vincula la misma cuenta con `login` o `start`. En Windows basta con abrir `TGVault.cmd`.

1. TGVault busca la copia al iniciar sesión por primera vez con la base de datos vacía. Si encuentra varias, elige una por fecha y número de mensaje.
2. Escribe `RESTAURAR`. La copia de Estándar se recupera directamente. Si está cifrada, abre **Ajustes → Preferencias**, utiliza la contraseña de cifrado, clave SSH, llave de acceso o archivo de recuperación original y pulsa **Restaurar base de datos**.
3. Si ya tenías la web abierta, recárgala. Se conservan el usuario y la contraseña de la nueva instalación.

Pulsa Intro sin escribir nada para cancelar. Puedes volver a ejecutar `login` con el servidor detenido. Escribe `NUEVA` si prefieres empezar de cero y conservar la copia anterior por separado.

Si ya descargaste la base de datos, usa `init --restore-index ARCHIVO` y vincula la misma cuenta. Para una copia antigua cifrada por el servidor, añade `--master-key CLAVE` con la ruta de su clave original.

```powershell
.\TGVault.cmd init --restore-index "tgvault.db.tgv"
.\TGVault.cmd start
```

En Linux o macOS sustituye `.\TGVault.cmd` por `python -m drive`. Crea el nuevo acceso web y vincula la misma cuenta de Telegram. Si ya existe una instalación en `TD_HOME`, se conserva y se cancela la restauración. Mantén una sola instancia activa.

### Copia completa

Detén el servicio y guarda cifrada la carpeta `state` completa (o el volumen `store` en Docker). Contiene la base de datos, la cola, la sesión de Telegram y, si activaste el cifrado local, `instance/local.key`.

- En Windows, DPAPI protege `local.key`. Usa la misma cuenta de Windows y el mismo equipo para abrir esa copia local.
- En Linux y macOS, guarda por separado `TD_KEY_DIR/host.key`. En Docker Compose conserva también el volumen `keys`. Al cambiar de servidor, restaura esa clave antes de arrancar.
- Si pierdes el acceso a la clave local, instala TGVault en un directorio nuevo y restaura la copia de Mensajes guardados con la credencial que la protegía. Las subidas que seguían en cola no están en esa copia.

Para restaurar, recupera el conjunto completo y arranca una sola instancia, sin ejecutar `init`.

Quien obtenga esa copia podría acceder a tu cuenta de Telegram. No la compartas.

En Windows, `umask` no limita las ACL de NTFS. Antes de vincular Telegram, revisa **Propiedades → Seguridad → Opciones avanzadas** de `TD_HOME` y los permisos heredados. Limita la lectura y escritura a la cuenta que ejecuta TGVault y a los administradores necesarios. Comprueba también `instance/telegram.json`, `instance/telegram.session` y las copias con [icacls](https://learn.microsoft.com/windows-server/administration/windows-commands/icacls) o desde el Explorador.

## Problemas conocidos

- Si no hay red o Telegram impone una pausa, la web y la cola local siguen disponibles. Consulta `status` y deja espacio libre para las subidas. Los archivos que solo estén en Telegram deberán esperar a la reconexión.
- Una subida activa conserva su nombre. Puedes reanudarla con su identificador desde la misma sesión web o iniciar otra con el mismo destino tras cinco minutos de inactividad. Mientras el servidor recibe un bloque, la reserva sigue activa.
- Si la carpeta original está en la papelera o ya no existe, busca el elemento restaurado en la raíz.
- Si una vista previa lleva 15 minutos inactiva, vuelve a abrirla para obtener otro enlace.
- Si aparece `Invalid tgvault uri`, abre `/api/ui/refresh` en tu dirección de TGVault.
- No borres `state/drive.lock` ni los documentos `.td` de Telegram.

## Desarrollo

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

Para reconstruir el cliente de cifrado (Node.js 24 y Yarn Classic):

```sh
cd webcrypto
yarn install --frozen-lockfile --ignore-scripts
yarn test
yarn build
```

Consulta el [historial](CHANGELOG.md), la [guía de contribución](CONTRIBUTING.md) y la [política de seguridad](SECURITY.md).

Las contribuciones son bienvenidas mediante [issues](https://github.com/x3roxismygood/TGVault/issues) y pull requests. No incluyas claves, sesiones ni bases de datos reales.

## Licencias y créditos

La licencia del código propio está pendiente de decisión. Los componentes de terceros mantienen sus licencias.

- Interfaz web de [Cloudreve](https://github.com/cloudreve/cloudreve) 4.20.0, bajo [GPL v3](vendor/cloudreve-ui/LICENSE). Consulta sus [créditos y código fuente](vendor/cloudreve-ui/README.md).
- Dependencias del cliente de cifrado: [avisos de licencia](webcrypto/NOTICE)

TGVault es un proyecto independiente, sin afiliación con Telegram, T-Drive ni Cloudreve. Al usarlo debes cumplir las [condiciones de la API de Telegram](https://core.telegram.org/api/terms).
