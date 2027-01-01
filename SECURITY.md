# Seguridad

## Comunicar un problema

Usa [el canal privado de seguridad](https://github.com/x3roxismygood/TGVault/security/advisories/new) si está habilitado. Si no está disponible, pide al propietario que lo active sin publicar detalles técnicos del problema.

Indica la versión o el commit, la plataforma, el efecto observado y los pasos mínimos con datos ficticios. Omite las claves, códigos, cookies, enlaces de descarga, archivos de sesión, bases de datos, capturas con datos personales y registros completos.

## Alcance

La rama `main` es la referencia de mantenimiento hasta la primera versión publicada. TGVault es para una única cuenta. Usa HTTPS fuera del equipo local y limita el acceso a la instancia.

- Mantén `TD_HOME` y sus copias fuera del directorio público. En Windows comprueba las ACL de los archivos y carpetas existentes. En sistemas POSIX limita el acceso al usuario del servicio.
- Solo configura `TD_TRUSTED_PROXIES` si controlas el proxy inmediato y este establece la dirección del cliente. El servidor utiliza la última IP de `X-Forwarded-For`.
- En Estándar el servidor, la cola y Telegram reciben archivos legibles. La copia de la base de datos en Telegram también es legible. Restaura solo copias de confianza. Para lecturas parciales puede conservar uno en memoria hasta 15 segundos. Los bloques de Aumentada y Máxima siguen cifrados en el servidor.
- La protección del navegador requiere confiar en el código recibido y en el dispositivo. El servidor ve nombres, tamaños y carpetas. Verifica permisos, firmas y longitudes, pero solo el navegador puede validar las etiquetas de cifrado. Un cliente modificado que posea la clave puede enviar contenido arbitrario firmado.
- En Aumentada y Máxima, el servidor sella la copia remota para una clave X-Wing. La copia no garantiza que Telegram entregue la versión más reciente. Los formatos nuevos no han pasado una auditoría independiente.
- SQLCipher protege la base local en reposo con una clave aleatoria de 256 bits. TGVault necesita abrirla sin intervención para sincronizar. Un proceso con los permisos del servicio puede leer el catálogo. En Windows, DPAPI protege la clave bajo la cuenta del servicio. En Linux y macOS, restringe el acceso a `TD_KEY_DIR/host.key` y guárdala separada de `TD_HOME`. Sigue las instrucciones de [copia completa](README.md#copia-completa).
- El cifrado de `tgvault.db` no abarca la sesión de Telegram, las bases originales de T-Drive, las copias anteriores ni los restos que pueda conservar el disco. Protege también esos archivos y el volumen del servidor.
- En Aumentada, el navegador usa Argon2id y deriva claves separadas para los archivos y la copia de la base de datos. Elige una contraseña larga y única. En Máxima, la clave se deriva de la identidad OpenSSH dedicada o de la extensión PRF de la llave de acceso. Si pierdes la llave o el acceso al dominio original, podrías perder el acceso a los archivos. `privacy-reset` no permite descifrarlos.
- Si se expone una sesión, revócala desde los dispositivos de Telegram. Detén el servicio, protege el directorio y revisa el acceso web con `web-setup`. Conserva las claves de las instalaciones antiguas mientras existan bloques que dependan de ellas.

## HTTPS y proxy

TGVault escucha por HTTP detrás del proxy. Para acceso remoto, configura `TD_SITE` con el origen HTTPS exacto y restringe `TD_LISTEN` a la interfaz interna. No permitas acceso directo al puerto del servicio. Configura `TD_TRUSTED_PROXIES` con la IP del proxy inmediato. Este debe rechazar nombres ajenos, conservar `Host` y `Origin` y sobrescribir las cabeceras reenviadas. En HTTPS se envía HSTS durante un año. Solo las conexiones directas por bucle local están exentas de HTTPS para el cifrado del navegador.

En un servidor [nginx](https://nginx.org/en/docs/http/ngx_http_ssl_module.html#ssl_ecdh_curve) con certificado válido y [OpenSSL 3.5 o superior](https://docs.openssl.org/3.5/man3/SSL_CTX_set1_curves/), estas directivas del bloque HTTPS exigen intercambio híbrido. Los clientes sin soporte no podrán conectarse.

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

Comprueba la configuración con `nginx -t` y el grupo negociado con `openssl s_client -connect drive.ejemplo.org:443 -servername drive.ejemplo.org -tls1_3 -groups X25519MLKEM768`. TGVault comprueba el origen HTTPS, pero solo el proxy conoce el grupo TLS negociado.

## Actualización

Antes de actualizar, detén el servicio y conserva una copia protegida de todo `TD_HOME`. Para volver a una versión anterior, restaura esa copia completa. Una versión antigua no conoce los nuevos formatos. La copia de Telegram excluye sesiones, contraseñas, semillas TOTP y códigos de recuperación. Configura de nuevo el segundo factor en la instalación restaurada. Los códigos de recuperación de la cuenta no sustituyen las claves de archivo.
