# Seguridad

## Comunicar un problema

Usa [el canal privado de seguridad](https://github.com/x3roxismygood/TGVault/security/advisories/new) si está habilitado. Si no está disponible, pide al propietario que lo active sin publicar detalles técnicos del problema.

Indica la versión o el commit, la plataforma, el efecto observado y los pasos mínimos con datos ficticios. Omite las claves, códigos, cookies, enlaces de descarga, archivos de sesión, bases de datos, capturas con datos personales y registros completos.

## Alcance

La rama `main` es la referencia de mantenimiento hasta la primera versión publicada. TGVault es para una única cuenta. Usa HTTPS fuera del equipo local y limita el acceso a la instancia.

- Mantén `TD_HOME` y sus copias fuera del directorio público. En Windows comprueba las ACL de los archivos y carpetas existentes. En sistemas POSIX limita el acceso al usuario del servicio.
- Solo configura `TD_TRUSTED_PROXIES` si controlas el proxy inmediato y este establece la dirección del cliente. El servidor utiliza la última IP de `X-Forwarded-For`.
- En modo estándar el servidor descifra el contenido. Para lecturas parciales puede conservar un bloque verificado en memoria hasta 15 segundos. En modo privado ese bloque sigue cifrado con la clave del usuario.
- La clave privada y su frase se necesitan para recuperar los archivos privados. `privacy-reset` no permite descifrarlos.
- Si se expone una sesión, revócala desde los dispositivos de Telegram. Detén el servicio, protege el directorio y revisa el acceso web con `web-setup`. Conserva `master.key` para acceder a los bloques existentes.
