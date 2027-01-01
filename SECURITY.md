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

## HTTPS y proxy

TGVault sirve HTTP y espera tener delante un proxy. Para acceso remoto:

1. Pon en `TD_SITE` la dirección HTTPS exacta.
2. Haz que `TD_LISTEN` escuche solo en la interfaz interna, sin acceso directo al puerto.
3. Indica en `TD_TRUSTED_PROXIES` la IP del proxy.
4. El proxy debe rechazar otros nombres de host, conservar `Host` y `Origin` y sobrescribir las cabeceras reenviadas.

Con HTTPS se envía HSTS durante un año. Solo las conexiones locales pueden cifrar en el navegador sin HTTPS.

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
