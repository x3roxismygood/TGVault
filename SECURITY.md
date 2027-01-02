# Seguridad

## Cómo avisar de un fallo

Usa el [canal privado de seguridad](https://github.com/x3roxismygood/TGVault/security/advisories/new).

Di qué versión o commit usas, en qué sistema, qué ocurre y cómo reproducirlo con datos inventados. No envíes claves, códigos, cookies, enlaces de descarga, sesiones, bases de datos, registros completos ni capturas con datos personales.

Indica si usas una [versión publicada](https://github.com/x3roxismygood/TGVault/releases) o el código de una rama. Puedes consultar la versión en **Configuración → Acerca de**. Revisa los datos de diagnóstico antes de compartirlos.

## Primer acceso

La creación del administrador requiere una autorización de un solo uso. Caduca a los 15 minutos. No compartas el enlace inicial, el código de instalación, el QR de Telegram ni las credenciales de su API.

- En Windows abre el acceso directo del instalador. El servicio se ejecuta como `NT SERVICE\TGVault`. Conserva los permisos de `%ProgramData%\TGVault` y la identidad del servicio.
- En Docker protege `data/setup/initial.txt`. No lo incluyas en imágenes, copias públicas ni repositorios. Con `TD_SETUP_LOCAL=1`, TGVault puede tratar las conexiones de la red privada de Docker a localhost como locales porque el contenedor ve la pasarela. Mantén el puerto publicado solo en `127.0.0.1` y no compartas esa red con contenedores en los que no confíes.
- Para un [despliegue remoto](docs/INSTALLATION.md#servidor-remoto), desactiva `TD_SETUP_LOCAL`, configura HTTPS y entrega la autorización con un archivo protegido en `TD_SETUP_SECRET_FILE`.

Si ya creaste el administrador, reanuda el asistente con sus credenciales. Si una instalación existente pide crear otro administrador, comprueba los volúmenes y la carpeta de datos antes de seguir.

## Qué protege cada modo

En Estándar, el servidor, la cola y Telegram ven tus archivos tal cual, y la copia de la base de datos también es legible. Restaura solo copias en las que confíes.

En Aumentada y Máxima, los archivos se cifran en el navegador. Aun así:

- El servidor ve nombres, tamaños y carpetas.
- Tienes que fiarte del código que recibe el navegador y de tu equipo.
- El servidor comprueba permisos, firmas y longitudes, pero solo el navegador puede verificar el cifrado. Un cliente modificado que tenga la clave puede enviar cualquier contenido firmado.
- La copia remota se sella para una clave X-Wing. No hay garantía de que Telegram entregue la versión más reciente.
- Estos formatos no han pasado una auditoría independiente.

En Aumentada, las claves se derivan de tu contraseña con Argon2id, así que elige una larga y que no uses en otro sitio. En Máxima salen de tu clave OpenSSH o de la extensión PRF de la llave de acceso. Si pierdes la llave, o el dominio donde la registraste, puedes perder los archivos. `privacy-reset` no los descifra.

## Base de datos local

En los modos cifrados, SQLCipher protege `tgvault.db` con una clave aleatoria de 256 bits. TGVault la abre sin preguntarte, así que cualquier proceso con los permisos del servicio puede leer el catálogo.

- En Windows, DPAPI protege la clave bajo la cuenta del servicio.
- En Linux y macOS, limita el acceso a `TD_KEY_DIR/host.key` y guárdala aparte de `TD_HOME`.

Este cifrado no cubre la sesión de Telegram, las bases originales de T-Drive, las copias antiguas ni los restos que queden en disco. Protégelos también. Sobre las copias, mira [copia completa](README.md#copia-completa).

Las bases de datos de una instalación comparten el administrador y la cuenta de Telegram. Sirven para separar archivos y carpetas, no para conceder permisos a personas distintas. Cada base tiene su propio modo de seguridad. Quitar una copia remota puede impedir la recuperación en otro equipo aunque los documentos sigan en Telegram. Consulta la [gestión de bases de datos](docs/DATABASE_MANAGEMENT.md).

## Integridad

Las comprobaciones adicionales comparan los bytes de los segmentos con las huellas SHA-256 de Telegram. Se conserva la comprobación del bloque contra su huella local y, en los modos cifrados, el navegador sigue autenticando el contenido al abrirlo. Una comprobación manual del servidor no prueba que aún dispongas de la clave de descifrado.

Cuando un archivo importado carece de huella original, la comprobación con el mismo proveedor que sirve el documento solo permite un resultado parcial. Las verificaciones tampoco garantizan que Telegram conserve el documento mañana. Mantén una copia independiente y revisa los [resultados de integridad](docs/INTEGRITY.md).

## Actualizaciones

El servidor consulta la última versión estable a través de la API de GitHub al pulsar **Buscar actualizaciones** o si activas la comprobación automática. Esta opción está desactivada por defecto. GitHub recibe la dirección IP de salida y la petición HTTP. La consulta no incluye los datos de diagnóstico, el contenido de los archivos ni las credenciales de Telegram. La instalación de la nueva versión es manual.

## Recomendaciones para el servidor

- Usa HTTPS en cuanto accedas desde otro equipo y limita quién puede llegar a la instancia.
- Deja `TD_HOME` y sus copias fuera de cualquier carpeta pública. Revisa los permisos, sobre todo en Windows.
- Configura `TD_TRUSTED_PROXIES` solo si controlas el proxy y este fija la IP del cliente. Se usa la última IP de `X-Forwarded-For`.
- En lecturas parciales de archivos sin cifrar, el servidor puede mantener un bloque en memoria hasta 15 segundos.

Si crees que alguien ha accedido a tu sesión, ciérrala desde los dispositivos de Telegram, detén el servicio, protege la carpeta de datos y cambia el acceso web desde un equipo de confianza.

## Recuperación administrativa

Si has perdido el segundo factor de TGVault, usa un código de recuperación de un solo uso. La contraseña del administrador, el segundo factor de TGVault y las claves de cifrado tienen funciones distintas. Restablecer el acceso web no permite descifrar archivos.

Para instalaciones desde código fuente o Docker, detén primero el servidor y guarda una copia protegida de los datos. Ejecuta los [comandos de administración](README.md#comandos) en el entorno que puede abrir la base activa.

- `web-setup` permite cambiar el usuario y la contraseña de acceso y cierra las sesiones web. Si utilizas un dominio, indica también `--site` con su dirección HTTPS. Se conserva el segundo factor.
- `network-reset` restablece el acceso local. Si has definido `TD_LISTEN`, revisa también esa variable y los puertos publicados.
- `privacy-reset --confirm` vuelve a Estándar para las próximas subidas. Cancela las subidas privadas incompletas y deja la sincronización en pausa. Antes de reactivarla, recuerda que en Estándar se publica una copia legible de la base en tu cuenta de Telegram.

Una consola de administrador de Windows no tiene las claves DPAPI de la cuenta del servicio instalado con el MSI. Si no puedes recuperar el acceso, conserva los datos y [restaura en una instalación limpia](README.md#recuperar-en-otro-ordenador) con la misma cuenta de Telegram y, si corresponde, la credencial de cifrado original. La copia remota no incluye transferencias pendientes.

## Acceso desde la red

Por defecto TGVault escucha en `127.0.0.1:5212`. Para cambiar el acceso en Preferencias, entra directamente por localhost en el servidor y confirma tu contraseña y el segundo factor si está activo. Una petición reenviada por un proxy de confianza no puede cambiarlo. Si el proxy está en el mismo equipo, usa para él una IP de origen distinta a la del navegador local.

- **Mi red local** escucha en `0.0.0.0`. Solo admite `127.0.0.0/8`, `10.0.0.0/8`, `172.16.0.0/12` y `192.168.0.0/16`. Otras redes privadas conectadas por VPN también pueden usar esos rangos.
- **Personalizado** escucha en la misma dirección y limita las conexiones a las IPv4 y subredes indicadas. El acceso local se conserva. También admite `100.64.0.0/10`, un espacio compartido que usan Tailscale y otros servicios. Permitirlo no verifica la identidad de un dispositivo.
- La lista se comprueba en cada petición, incluso sobre una conexión abierta. Se guarda en la instalación y no se incluye en la copia de Mensajes guardados. Con el servidor detenido, `network-reset` borra el ajuste.
- `TD_LISTEN` sustituye la escucha y el filtro de Preferencias, también si usas IPv6. Restringe el puerto en el servidor o el proxy. En Docker, la IP visible puede ser la de la pasarela.
- En Estándar, HTTP deja expuestos la contraseña y el contenido de los archivos. Aumentada y Máxima rechazan el acceso por HTTP desde la red, incluido el inicio de sesión.

## HTTPS integrado

El puerto 5213 usa TLS 1.2 o posterior y el mismo filtro de clientes que el 5212. Solo una sesión local directa puede cambiar la configuración, con contraseña y segundo factor si está activo. La exigencia de HTTPS local se guarda por separado para Aumentada y Máxima. Solo se puede activar desde una conexión HTTPS local. Si pierdes el acceso, detén el servidor y ejecuta `network-reset`. Volverás a la escucha local por HTTP sin borrar los certificados.

- En automático, TGVault crea una autoridad local por instalación. Su clave privada se guarda cifrada en `instance/tls/authority.key`. Protege también `instance/tls/local.key` y las copias de seguridad. Estos archivos no se sincronizan con Telegram.
- Descarga exclusivamente `TGVault-CA.crt` desde la sesión local. Instala esa raíz solo en dispositivos de confianza. Si se pierde el control del servidor o de su clave, retira la raíz de todos los dispositivos que la hayan instalado.
- La raíz dura diez años. El certificado del servidor dura 90 días. TGVault lo vuelve a emitir al arrancar, cada 30 días y si detecta un cambio de IP en la comprobación horaria.
- En manual, restringe la lectura de `instance/tls/key.pem` a la cuenta que ejecuta TGVault. La renovación corre a tu cargo.

## HTTPS y proxy

Si prefieres terminar TLS en un proxy, deja desactivado el servidor HTTPS integrado y configura el acceso remoto así.

1. Pon en `TD_SITE` la dirección HTTPS exacta.
2. Haz que `TD_LISTEN` escuche solo en la interfaz interna, sin acceso directo al puerto.
3. Indica en `TD_TRUSTED_PROXIES` la IP del proxy.
4. El proxy debe rechazar otros nombres de host, conservar `Host` y `Origin` y sobrescribir `X-Forwarded-For` y `X-Forwarded-Proto`.

En una conexión directa también se admite como `Host` la IP privada de destino del servidor con el puerto de escucha. Si el navegador envía `Origin`, debe coincidir con el protocolo y el host de la petición.

En conexiones HTTPS remotas se envía HSTS durante un año. En localhost no se envía para mantener disponible el puerto HTTP de administración cuando está permitido.

Si quieres exigir intercambio de claves híbrido en TLS, con [nginx](https://nginx.org/en/docs/http/ngx_http_ssl_module.html#ssl_ecdh_curve) y [OpenSSL 3.5 o superior](https://docs.openssl.org/3.5/man3/SSL_CTX_set1_curves/) puedes usar esto. Los clientes que no lo admitan no podrán conectarse.

```nginx
ssl_protocols TLSv1.3;
ssl_ecdh_curve X25519MLKEM768;
client_max_body_size 33m;

location / {
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_pass http://127.0.0.1:5212;
}
```

Comprueba la sintaxis con `nginx -t` y el grupo negociado con:

```sh
openssl s_client -connect drive.ejemplo.org:443 -servername drive.ejemplo.org -tls1_3 -groups X25519MLKEM768
```

## Antes de actualizar

Detén el servicio y guarda una copia protegida de todo `TD_HOME`. Para volver atrás tendrás que restaurarla, porque las versiones antiguas no entienden los formatos nuevos.

La copia de Telegram no incluye sesiones, contraseñas ni la verificación en dos pasos, así que tendrás que activarla otra vez. Los códigos de recuperación de la cuenta no sirven para descifrar archivos.
