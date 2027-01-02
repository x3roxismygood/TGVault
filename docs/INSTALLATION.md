# Instalar TGVault

Necesitas una cuenta de Telegram y acceso a ella desde el móvil. Si cambias de equipo, conserva el anterior hasta comprobar que puedes abrir tus archivos. Espera a que se vacíe la cola y comprueba la fecha de la última copia de la base de datos en **Preferencias**.

## Windows x64

1. Abre `TGVault-x64.msi` y acepta la solicitud de permisos de Windows. El instalador incluye Python y las dependencias de TGVault.
2. Deja marcada **Abrir TGVault** al terminar. Windows puede pedirte permiso para autorizar el primer registro.
3. Completa el [asistente](#asistente) en el navegador. Si cierras la pestaña o caduca la autorización, abre **Inicio > TGVault**. La autorización inicial dura 15 minutos y solo sirve una vez.

El servicio se inicia con Windows. Para cambiarlo, abre **Inicio > Servicios**, haz doble clic en **TGVault** y elige **Automático** o **Manual** en **Tipo de inicio**. El acceso directo puede iniciar el servicio si está detenido. Una vez configurado, también puedes abrir [TGVault en este equipo](http://127.0.0.1:5212).

Si el instalador no puede iniciar el servicio, comprueba si otra aplicación usa el puerto 5212. Detén esa aplicación antes de reintentar. No abras dos instalaciones con la misma sesión de Telegram.

El programa está en `%ProgramFiles%\TGVault`. La cuenta virtual `NT SERVICE\TGVault` ejecuta el servicio sin privilegios de administrador. Los datos se guardan en `%ProgramData%\TGVault`, con acceso reservado al servicio, los administradores y el sistema. No cambies la cuenta del servicio. Windows protege las claves locales de las bases de datos cifradas con la identidad que las creó.

Si usas `TGVault.cmd`, puedes seguir actualizando el código y abrirlo como antes. El MSI usa otro directorio y otra cuenta de Windows. Para pasar de una instalación con el lanzador al servicio, termina la sincronización, detén el lanzador y recupera la copia de Telegram en el asistente. Conserva el directorio original. La copia remota no incluye transferencias pendientes ni el acceso web.

## Docker Compose

Ejecuta este comando desde la carpeta del proyecto.

```sh
docker compose up -d
```

1. Abre [el asistente local](http://127.0.0.1:5212/setup) en el equipo que ejecuta Docker.
2. Abre `data/setup/initial.txt` desde el explorador de archivos del equipo y pega la autorización en el asistente. En Linux puede hacer falta abrir el archivo como administrador. No compartas su contenido.
3. Crea el administrador. A partir de ese momento basta con identificarte en el navegador para continuar.

El contenedor de preparación ajusta los permisos de `data/setup` y termina. Reserva esa carpeta para TGVault. El servidor se ejecuta con el usuario 10001, utiliza los volúmenes `store` y `keys` y se reinicia automáticamente salvo que lo detengas. Si pierdes la autorización antes de crear el administrador, detén el servicio, retira solo `data/setup/initial.txt` y vuelve a arrancarlo para obtener otra.

### Servidor remoto

El archivo de Compose publica el puerto únicamente en `127.0.0.1`. Usa `TD_SETUP_LOCAL=1` solo con ese acceso local y una red de contenedores de confianza. Docker puede ocultar la dirección del cliente. Si utilizas un proxy, revisa estos ajustes antes del primer arranque.

- Mantén el puerto privado. Publica el sitio por HTTPS y pon `TD_SETUP_LOCAL=0`.
- Configura `TD_SITE` con la dirección externa completa, por ejemplo `https://archivos.example.org`, y `TD_TRUSTED_PROXIES` con las direcciones de los proxies que llegan directamente a TGVault. El proxy debe conservar el nombre de host y sustituir las cabeceras reenviadas del cliente.
- Monta un archivo protegido legible por el usuario del contenedor, por ejemplo un secreto de Docker en `/run/secrets/tgvault_setup`. En el servicio `drive`, asigna esa ruta a `TD_SETUP_SECRET_FILE`. Utiliza entre 32 y 256 caracteres aleatorios. Introduce el valor en el asistente por HTTPS. Si ya se usó y aún no hay administrador, sustitúyelo por uno nuevo y recrea el contenedor.

## Asistente

1. Elige idioma y tema.
2. Crea tu usuario de TGVault y una contraseña de 12 a 256 caracteres. Esta contraseña solo sirve para entrar en TGVault.
3. Entra en [my.telegram.org](https://my.telegram.org), abre **API development tools** y registra una aplicación personal si aún no tienes una. Copia **App api_id** y **App api_hash** en el asistente. Guarda ambos en privado.
4. En Telegram, abre **Ajustes > Dispositivos > Vincular dispositivo** y escanea el QR. Si caduca, renúevalo. También puedes elegir **Usar número de teléfono** e introducir el código que Telegram te envíe. Si tienes verificación en dos pasos en Telegram, te pedirá su contraseña.
5. Comprueba la cuenta y revisa las bases de datos de Mensajes guardados. Para recuperar una, selecciona su nombre y pulsa **Restaurar copia**. Si prefieres empezar de cero, elige otro nombre y deja desmarcada la eliminación de la copia anterior.
6. Elige la protección de una base nueva o desbloquea la copia recuperada. Revisa las opciones de sincronización, [verificación de integridad](INTEGRITY.md) y actualizaciones.
7. Revisa el resumen y abre TGVault. Si se interrumpe el proceso después de crear el administrador, vuelve a identificarte para continuar.

| Protección de la copia | Qué necesitas para recuperarla |
|---|---|
| Estándar | La cuenta de Telegram. TGVault guarda el contenido sin cifrado adicional. |
| Aumentada | La contraseña de cifrado que elegiste al crear la copia. |
| Máxima | La clave OpenSSH Ed25519 original o la misma llave de acceso compatible con PRF en el mismo dominio. |

Las copias antiguas pueden requerir su archivo de clave original. Conserva también las claves de los archivos anteriores a un cambio de modo. Restablecer el acceso web no sustituye esas claves.

## Actualización, reparación y desinstalación

- **Windows.** Espera a que terminen las transferencias y ejecuta el nuevo MSI. Para reparar archivos del programa, vuelve a abrir el instalador de la misma versión y elige **Reparar**. Para quitar la aplicación, usa **Aplicaciones instaladas** de Windows. La desinstalación conserva el directorio de datos y los mensajes de Telegram.
- **Docker.** Actualiza el código en la misma carpeta y ejecuta `docker compose up -d --build`. Para retirar los contenedores, usa `docker compose down` sin `-v`. Conserva los dos volúmenes y haz copias protegidas por separado.

Si una instalación anterior aparece vacía o el servidor indica que está incompleta, detente. Comprueba el directorio, los volúmenes y la cuenta de ejecución antes de crear una base nueva. Con el servicio detenido, conserva una copia completa de los datos. No borres la base, la sesión ni las claves para repetir el asistente.

## Administración avanzada

Con el servidor detenido, desde el entorno y la cuenta que pueden abrir la base local, usa `python -m drive web-setup` para cambiar el acceso web y cerrar sus sesiones. Si usas un dominio, indica también `--site` con la dirección HTTPS. En Docker puedes usar `docker compose run --rm drive web-setup` tras detener el servicio. Para volver a permitir únicamente el acceso local usa `network-reset` y revisa también `TD_LISTEN` y los puertos publicados.

Si no puedes abrir una base cifrada porque cambió la identidad de Windows, vuelve a la cuenta original o recupera la copia de Telegram en una instalación limpia. Una consola de administrador no hereda las claves del servicio. Consulta los [comandos de recuperación](../README.md#comandos) antes de usar `privacy-reset`. Cancela las subidas privadas incompletas y deja en pausa la sincronización.

## Compilar y comprobar el MSI

Necesitas Windows x64, Python de 64 bits 3.11 o posterior, pip y el SDK de .NET. Ejecuta las dos órdenes desde la raíz del proyecto.

```powershell
python installer/build.py
python installer/verify.py
```

La primera compilación descarga WiX, el entorno de Python y las dependencias. Usa `python installer/build.py --offline` para reutilizar la caché. El paquete `TGVault-x64.msi`, su `SHA256SUMS` y el inventario `files.sha256` quedan en `.work/WIN-x64`.

La comprobación extrae el MSI en una carpeta temporal, compara los archivos y usa el Python incluido para crear un administrador temporal y reanudar el asistente tras reiniciar. No registra el servicio.

Antes de distribuir el paquete, usa una máquina virtual desechable de Windows sin TGVault. En PowerShell con permisos de administrador, ejecuta `.\installer\test-lifecycle.ps1 -Disposable`. Instala el servicio, comprueba los permisos, reinicia, repara y desinstala el programa. Verifica que se conservan los datos de prueba. Para comprobar también la actualización, añade `-PreviousMsi` seguido de la ruta del instalador anterior.
