<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="Design/horizontal-transparente-para-fondo-oscuro.svg">
  <img src="Design/horizontal-transparente-para-fondo-claro.svg" width="340" alt="TGVault">
</picture>

Gestor de archivos personal que utiliza Telegram para guardarlos.

[![Test](https://github.com/x3roxismygood/TGVault/actions/workflows/test.yml/badge.svg)](https://github.com/x3roxismygood/TGVault/actions/workflows/test.yml)
![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-amd64-2496ED?logo=docker&logoColor=white)
![Cloudreve UI](https://img.shields.io/badge/UI-Cloudreve%204.20.0-199DE3)
[![Último commit](https://img.shields.io/github/last-commit/x3roxismygood/TGVault)](https://github.com/x3roxismygood/TGVault/commits/main)

[![Stars](https://img.shields.io/github/stars/x3roxismygood/TGVault?style=social)](https://github.com/x3roxismygood/TGVault/stargazers)
[![Forks](https://img.shields.io/github/forks/x3roxismygood/TGVault?style=social)](https://github.com/x3roxismygood/TGVault/forks)
[![Issues](https://img.shields.io/github/issues/x3roxismygood/TGVault)](https://github.com/x3roxismygood/TGVault/issues)

[![Licencia](https://img.shields.io/github/license/x3roxismygood/TGVault)](LICENSE)
[![Release](https://img.shields.io/github/v/release/x3roxismygood/TGVault)](https://github.com/x3roxismygood/TGVault/releases/latest)

[Inicio rápido](#inicio-rápido) -
[Cifrado](#cifrado) -
[Configuración](#configuración) -
[Reportar un fallo](https://github.com/x3roxismygood/TGVault/issues/new)

</div>

![Explorador de archivos de TGVault con datos de ejemplo](docs/screenshot.png)

> [!WARNING]
> No uses TGVault como única copia de nada importante. Telegram puede restringir tu cuenta, cambiar sus límites o dejar de entregar mensajes.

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

TGVault es un explorador de archivos web que guarda el contenido en los *Mensajes guardados* de tu cuenta de Telegram. Está pensado para una sola persona.

- Carpetas, búsqueda, vista previa, copiar, mover, renombrar y papelera.
- Tres modos de seguridad. En Estándar los archivos se guardan sin cifrar; en Aumentada y Máxima se cifran en tu navegador.
- Verificación en dos pasos opcional.
- Los envíos pendientes se reanudan si reinicias.
- Subidas en bloques de 32 MiB, sin un máximo de bloques por archivo fijado por TGVault.
- Funciona en Windows y con Docker, y la interfaz web ya viene incluida.

No tiene usuarios múltiples, enlaces públicos, WebDAV ni descargas remotas.

## Cómo funciona

```mermaid
flowchart LR
    A[Navegador] -->|HTTP| B[Servidor TGVault]
    B --> C[(Base de datos SQLite)]
    B --> D[Cola local según el modo]
    D -->|API de Telegram| E[Mensajes guardados]
```

TGVault envía cada bloque a Mensajes guardados en cuanto puede. Cuando Telegram lo confirma, guarda la referencia y libera la copia local. Si se acumulan ocho bloques, el navegador espera a que se vacíe parte de la cola.

Si Telegram pide una pausa durante el envío de un bloque grande, TGVault reduce el número de peticiones simultáneas. En pausas breves puede continuar sin repetir las partes ya aceptadas. Si tiene que reiniciar el envío, solo repite el bloque pendiente.

El archivo aparece cuando TGVault ha recibido todas las partes. En **Transferencias** puedes ver cuánto ha recibido el servidor y cuánto ha confirmado Telegram. La subida termina cuando se confirma el último bloque. Antes de borrar el original, comprueba también la última copia de la base de datos en Preferencias.

Puedes seguir navegando mientras se transfieren los archivos. Despliega los detalles para consultar la velocidad media y el tiempo transcurrido. El historial reciente se conserva en la pestaña.

En las descargas, TGVault verifica cada bloque antes de entregarlo y prepara el siguiente mientras lees el anterior. La entrega al navegador no garantiza que el archivo se haya guardado en disco. Compruébalo en las descargas del navegador.

### Reanudar una subida

Si se pierde una respuesta, el navegador consulta qué bloques recibió el servidor. Si falta la confirmación de Telegram, TGVault busca el bloque en Mensajes guardados y comprueba su tamaño y su huella SHA-256 antes de reutilizarlo.

Si cierras la pestaña, vuelve a entrar con el mismo navegador y perfil. Si corresponde, desbloquea el cifrado. Vuelve a seleccionar el archivo original en la misma carpeta de destino. El navegador comprueba el tamaño, la fecha de modificación y la huella SHA-256 de los bloques ya leídos. En archivos grandes esta comprobación puede tardar, pero evita volver a enviarlos.

Conserva el almacenamiento del navegador y la carpeta de datos de TGVault, incluido el volumen de Docker. Si cancelas la subida se descarta el progreso y los bloques ya enviados quedan pendientes de purga. Iniciar una subida distinta con el mismo nombre tras cinco minutos de inactividad puede sustituir la anterior.

El tamaño individual tiene que poder representarse exactamente en el navegador (hasta 2⁵³ − 1 bytes, algo menos de 8 PiB). También influyen el sistema de archivos, el espacio libre y las restricciones de Telegram. TGVault utiliza los mismos bloques en cuentas normales y Premium.

## Inicio rápido

### Requisitos

- Una cuenta de Telegram.
- Un API ID y un API hash de [my.telegram.org](https://my.telegram.org) ([guía oficial](https://core.telegram.org/api/obtaining_api_id)).
- Python 3.11 o posterior de 64 bits, o Docker con Compose.
- Espacio libre para la base de datos, sus copias y la cola. Ocho bloques ocupan unos 256 MiB. Reserva margen para el cifrado, las escrituras simultáneas y los temporales de descarga (hasta unos 32 MiB por descarga).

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
| `network-reset` | Vuelve a Solo este equipo y desactiva el servidor HTTPS integrado para el siguiente arranque. No cambia `TD_LISTEN` |
| `privacy-reset --confirm` | Vuelve a Estándar, cancela las subidas privadas incompletas, cierra las sesiones y pausa la copia de la base de datos |
| `purge --confirm` | Elimina de Telegram los bloques retirados hace más de 7 días |

Cómo ejecutarlos:

| Entorno | Formato |
|---|---|
| Windows | `.\TGVault.cmd <comando>` |
| Docker, consultar estado | `docker compose exec drive python -m drive status` |
| Docker, resto (servidor parado) | `docker compose run --rm drive <comando>` |
| Linux y macOS | `python -m drive <comando>` |

Para todos menos `status`, detén antes el servidor.

`purge` no se puede deshacer y no toca los mensajes heredados de T-Drive. Al eliminar un archivo para siempre desde la web, también puedes pedir que sus bloques se conserven en Telegram.

## Configuración

| Variable | Valor por defecto | Descripción |
|---|---|---|
| `TD_HOME` | `state` (Docker: `/state`) | Carpeta de datos |
| `TD_KEY_DIR` | `~/.local/share/tgvault` (Docker: `/keys`) | Directorio de la clave del servidor en Linux y macOS. Elígelo antes de activar el cifrado y mantenlo fuera de `TD_HOME` |
| `TD_LISTEN` | `127.0.0.1:5212` (Docker: `0.0.0.0:5212`) | Si se define, sustituye el ajuste de Preferencias. Para IPv6 usa corchetes, por ejemplo `[::1]:5212` |
| `TD_SITE` | `http://127.0.0.1:5212` | URL pública, usada por `init` y `web-setup` |
| `TD_TRUSTED_PROXIES` | Vacío | IP de los proxies de confianza separadas por comas |
| `TEST_INDEX` | Vacío | Solo para pruebas. Ruta de una base de datos de T-Drive de prueba |

Los enlaces se abren en el origen del navegador. Usa una misma dirección para conservar las preferencias y la sesión.

### Conectarse desde otro dispositivo

Abre [TGVault en este equipo](http://127.0.0.1:5212) y entra en **Ajustes → Preferencias → Quién puede conectarse a TGVault**.

- **Solo este equipo** es la opción inicial. Escucha en `127.0.0.1`.
- **Mi red local** permite entrar desde los móviles y ordenadores de casa o de la oficina. Tras guardar, abre en el otro dispositivo la dirección que aparece en Preferencias, por ejemplo `http://192.168.1.20:5212`. Si ves varias, usa la de la red que compartís.
- **Personalizado** admite una IPv4 privada o una red CIDR por línea. Escribe la IP del dispositivo que se va a conectar, por ejemplo `192.168.1.35`, o su red, como `192.168.1.0/24`. **Añadir Tailscale** incluye todo el rango `100.64.0.0/10`. Para permitir un solo dispositivo, escribe solo su IP.

Confirma la contraseña de TGVault y, si usas la verificación en dos pasos, el código. El cambio se aplica al guardar. Si el puerto está ocupado, se mantiene el ajuste anterior. Puede que tengas que permitir el puerto TCP 5212 en el Firewall de Windows para redes privadas. TGVault no cambia el firewall.

En **Estándar**, por HTTP la contraseña y los archivos viajan sin cifrar. En **Aumentada** y **Máxima** necesitas HTTPS para conectarte por la red. Puedes usar el servidor HTTPS integrado o un proxy.

Si has definido `TD_LISTEN`, como en Docker, la opción queda bloqueada. Controla el acceso en el proxy o el firewall. Docker puede ocultar la IP del dispositivo.

Para recuperar el acceso local, detén TGVault y ejecuta `.\TGVault.cmd network-reset` en Windows o `python -m drive network-reset` en Linux y macOS. Quita `TD_LISTEN` si está definido y vuelve a arrancar.

### HTTPS en Aumentada y Máxima

En el equipo que ejecuta TGVault, abre **Preferencias**, entra en **Aumentada** o **Máxima** y despliega **Conexión HTTPS (SSL/TLS)**. El servidor y su certificado son comunes a los dos modos.

1. Marca **Activar el servidor HTTPS de TGVault** y elige **Configuración automática**.
2. Confirma la contraseña y el segundo factor si lo usas. El servidor empieza a escuchar en el puerto TCP 5213 con los mismos permisos de red que el 5212.
3. Pulsa **Descargar certificado raíz** en ese equipo. Instala `TGVault-CA.crt` como certificado de confianza en los dispositivos que vayas a usar. Transfiérelo por un medio de confianza. TGVault no modifica los certificados de tu sistema ni abre el firewall.
4. Abre [https://localhost:5213](https://localhost:5213) en el servidor. Desde otro dispositivo, usa la dirección HTTPS que aparece en Preferencias. Si el navegador muestra un aviso, comprueba el certificado y la dirección antes de introducir la contraseña.

Por defecto puedes seguir usando HTTP en localhost. Para exigir HTTPS también en este equipo, entra por HTTPS y marca la opción en cada modo que quieras proteger. Si usas una llave de acceso, conserva el nombre de dominio con el que la registraste.

Con **Configuración manual**, coloca la cadena de certificados en `TD_HOME/instance/tls/cert.pem` y la clave privada sin contraseña en `TD_HOME/instance/tls/key.pem`. Usa formato PEM y un certificado válido para los nombres o IP de acceso. Al renovarlo, vuelve a guardar la configuración. Para cambiar el tipo de certificado o apagar el servidor HTTPS, desactiva primero la exigencia de HTTPS local en ambos modos.

Si utilizas `TD_LISTEN`, como en Docker, configura HTTPS en un proxy externo.

<details>
<summary><b>Acceso remoto con un proxy HTTPS</b></summary>

1. Coloca un proxy inverso HTTPS en el mismo servidor.
2. Define `TD_SITE=https://drive.ejemplo.org` antes de `init`. En una instalación existente, usa `web-setup --site`.
3. Indica en `TD_TRUSTED_PROXIES` la IP del proxy. Conserva `Host` y `Origin`, y sobrescribe `X-Forwarded-Proto` y `X-Forwarded-For` con el protocolo y la IP del cliente.
4. Si gestionas la red en Preferencias, permite la IP del cliente. Para gestionar el acceso fuera de TGVault, fija `TD_LISTEN` a la interfaz interna y limita el acceso en el proxy.
5. Permite en el proxy cuerpos de al menos 33 MiB y ajusta los tiempos de espera.

El inicio de sesión admite ocho fallos por minuto y dirección IP. Configura `TD_TRUSTED_PROXIES` solo si el proxy inmediato establece o añade la IP real del cliente al final de `X-Forwarded-For`. Sin esa configuración se usa la IP de la conexión.

No expongas TGVault a Internet por HTTP sin cifrar.

</details>

## Cifrado

El modo se elige en Ajustes → Preferencias. En los tres necesitas usuario y contraseña para entrar. Si vienes de una versión antigua, tu usuario es lo que iba antes de la `@` en tu correo.

En Preferencias también puedes cambiar la contraseña, cerrar otras sesiones y activar la verificación en dos pasos. Al activarla recibirás diez códigos de recuperación de un solo uso: guárdalos. El apodo y la foto están en Perfil personal y no afectan al acceso.

| Modo | Contenido en la cola y en Telegram | Recuperación de la base de datos |
|---|---|---|
| Estándar | Legible. Es el modo inicial. | La copia en Telegram se restaura sin clave |
| Aumentada | AES-256-GCM en el navegador | Contraseña de cifrado |
| Máxima | X-Wing y AES-256-GCM en el navegador | Clave SSH dedicada o llave de acceso compatible con PRF |

> En Estándar, Telegram y cualquiera que acceda a tu cuenta o a este servidor pueden leer tus archivos.

### Cambiar de modo

El modo activo aparece en azul. Pulsa Configurar para pasar a otro o Modificar para gestionar el actual.

- **Aumentada:** eliges una contraseña de cifrado de al menos 14 caracteres, distinta de la de acceso. La necesitarás para abrir tus archivos y recuperar la base de datos.
- **Máxima:** usas una clave OpenSSH Ed25519 sin contraseña, creada solo para esto, o una llave de acceso compatible con PRF. No publiques la parte pública. Con llave de acceso, entra por HTTPS o `http://localhost:5212` y mantén el mismo dominio si reinstalas.
- **Estándar:** las nuevas subidas y la copia de la base de datos quedan legibles en Telegram, incluidos los nombres de todos los archivos y carpetas.

Para cambiar de modo o de clave, abre la clave actual y confirma tu contraseña (y el segundo factor, si lo usas). Después de recargar la pestaña tendrás que desbloquear de nuevo.

El cambio solo afecta a lo que subas a partir de ese momento. Cada archivo conserva su protección aunque lo muevas o lo copies; para cambiarla, vuelve a subirlo. Los antiguos se abren con «Abrir con otra contraseña» (Aumentada) o «Abrir con otra clave» (Máxima), así que no borres las claves anteriores.

En Máxima puedes cambiar de clave y, si quieres, migrar los archivos que usan la actual, incluidos los de la papelera. Necesitarás las dos claves, espacio en disco y dejar la pestaña abierta. Conserva la clave vieja hasta que `status` confirme los envíos y se actualice la copia en Telegram.

### Base de datos local

En Aumentada y Máxima, `tgvault.db` se cifra con SQLCipher usando una clave local, distinta de tu contraseña y de tu clave SSH. Así el servidor puede reiniciarse y terminar la cola con el navegador cerrado. Esa clave nunca se envía a Telegram.

Si ya usabas uno de estos modos, la base se convierte en el siguiente arranque y necesitarás sitio para una segunda copia. Si vuelves a Estándar, la base local sigue cifrada, pero las copias de Telegram pasan a ser legibles.

### Si pierdes la clave

Los archivos cifrados con ella no se pueden recuperar. Para volver a subir cosas, detén el servidor y ejecuta `privacy-reset --confirm`, que vuelve a Estándar. Revisa el modo antes de reactivar la sincronización. Más detalles en [Seguridad](SECURITY.md).

## Importar desde T-Drive

TGVault guarda las carpetas y las referencias a tus archivos en `TD_HOME/instance/tgvault.db`. Si vienes de una versión anterior, al arrancar crea esa base a partir de la antigua y conserva tu cuenta, ajustes, papelera y cola. Guarda el original y no ejecutes dos versiones sobre la misma instalación.

Cierra T-Drive y usa una copia coherente de `T-Drive_FileSystem.db`, con la misma cuenta de Telegram.

- **Windows:** colócala junto a `TGVault.cmd` antes del primer arranque.
- **Docker:** sustituye el comando `init` por este. El usuario 10001 debe poder leer el archivo.

```sh
docker compose run --rm -v "${PWD}/T-Drive_FileSystem.db:/import.db:ro" drive init --import-db /import.db
```

Si no indicas `--import-db`, `init` busca el archivo en `TD_HOME` y en la carpeta actual, y te avisa si lo encuentra. El original solo se lee.

La base de datos no contiene los archivos. Si un mensaje ya no existe, ha cambiado o estaba en otro chat, verás el nombre pero no podrás descargarlo.

## Copias de seguridad

### Base de datos en Mensajes guardados

TGVault sube una copia de la base de datos a tus Mensajes guardados y la va actualizando en el mismo mensaje (`tgvault.db.tgv`). Puedes desactivarlo en Preferencias; la última copia se queda donde está.

En Estándar la copia no va cifrada. En Aumentada y Máxima se cifra para tu contraseña o tu clave. Incluye carpetas, anclajes, papelera y referencias a los archivos, pero no la foto de perfil, las sesiones, las credenciales ni las subidas a medias.

Las copias grandes se preparan en disco. En Aumentada y Máxima, TGVault usa SQLCipher con una clave aleatoria por copia y protege esa clave y la huella de la base con tu método de recuperación. El navegador solo tiene que abrir esa parte. Para restaurarlas usa esta versión o una posterior. Las copias anteriores siguen siendo compatibles.

La base de datos debe caber en un único documento de Telegram. Si falla la sincronización, conserva la carpeta de datos y revisa el estado de la copia en Preferencias.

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

Detén el servicio y guarda, en un sitio cifrado, la carpeta `state` completa (o el volumen `store` en Docker). Contiene la base de datos, la cola, la sesión de Telegram y, si activaste el cifrado local, `instance/local.key`.

- En Windows, DPAPI protege `local.key`. Usa la misma cuenta de Windows y el mismo equipo para abrir esa copia local.
- En Linux y macOS, guarda por separado `TD_KEY_DIR/host.key`. En Docker Compose conserva también el volumen `keys`. Al cambiar de servidor, restaura esa clave antes de arrancar.
- Si pierdes el acceso a la clave local, instala TGVault en un directorio nuevo y restaura la copia de Mensajes guardados con la credencial que la protegía. Las subidas que seguían en cola no están en esa copia.

Para restaurar, recupera el conjunto completo y arranca una sola instancia, sin ejecutar `init`.

No compartas esa copia: quien la tenga podría entrar en tu cuenta de Telegram.

En Windows, TGVault no restringe los permisos de NTFS por ti. Antes de vincular Telegram, revisa Propiedades → Seguridad → Opciones avanzadas en `TD_HOME` y deja acceso solo a tu usuario y a los administradores necesarios. Comprueba también `instance/telegram.json`, `instance/telegram.session` y las copias con [icacls](https://learn.microsoft.com/windows-server/administration/windows-commands/icacls) o desde el Explorador.

## Problemas conocidos

- Sin red, o durante una pausa de Telegram, la web y la cola siguen funcionando. Lo que solo esté en Telegram tendrá que esperar.
- Una subida en curso reserva su nombre. Si se corta, reanúdala desde la misma sesión o espera cinco minutos para subirlo de nuevo.
- Si restauras algo cuya carpeta ya no existe o sigue en la papelera, aparecerá en la raíz.
- Hay un máximo de 32 descargas a la vez, y una descarga detenida más de 60 segundos se corta.
- Si una vista previa lleva 15 minutos parada, ábrela otra vez.
- Si ves `Invalid tgvault uri`, abre `/api/ui/refresh` en tu dirección de TGVault.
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

Si quieres colaborar, lee [cómo contribuir](CONTRIBUTING.md). Los cambios de cada versión están en el [historial](CHANGELOG.md).

## Licencias y créditos

TGVault se distribuye bajo la licencia [GPL-3.0-only](LICENSE). Los componentes de terceros mantienen sus propias licencias.

- Interfaz web de [Cloudreve](https://github.com/cloudreve/cloudreve) 4.20.0, bajo [GPL v3](vendor/cloudreve-ui/LICENSE). Consulta sus [créditos y código fuente](vendor/cloudreve-ui/README.md).
- Dependencias del cliente de cifrado: [avisos de licencia](webcrypto/NOTICE)

TGVault es un proyecto independiente, sin afiliación con Telegram, T-Drive ni Cloudreve. Al usarlo debes cumplir las [condiciones de la API de Telegram](https://core.telegram.org/api/terms).
