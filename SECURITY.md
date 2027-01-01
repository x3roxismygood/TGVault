# Seguridad

## Cómo avisar de un fallo

Usa el [canal privado de seguridad](https://github.com/x3roxismygood/TGVault/security/advisories/new).

Di qué versión o commit usas, en qué sistema, qué ocurre y cómo reproducirlo con datos inventados. No envíes claves, códigos, cookies, enlaces de descarga, sesiones, bases de datos, registros completos ni capturas con datos personales.

Mientras no haya una versión publicada, solo se mantiene la rama `main`.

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

## Recomendaciones para el servidor

- Usa HTTPS en cuanto accedas desde otro equipo y limita quién puede llegar a la instancia.
- Deja `TD_HOME` y sus copias fuera de cualquier carpeta pública. Revisa los permisos, sobre todo en Windows.
- Configura `TD_TRUSTED_PROXIES` solo si controlas el proxy y este fija la IP del cliente. Se usa la última IP de `X-Forwarded-For`.
- En lecturas parciales de archivos sin cifrar, el servidor puede mantener un bloque en memoria hasta 15 segundos.

Si crees que alguien ha accedido a tu sesión, ciérrala desde los dispositivos de Telegram, detén el servicio, protege la carpeta de datos y cambia el acceso web con `web-setup`.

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
