# Bases de datos en Telegram

Una base de datos reúne los nombres de archivos, las carpetas, los favoritos, la papelera y las referencias a los documentos de Telegram. TGVault guarda cada copia en un mensaje de **Mensajes guardados**. Los bloques de los archivos se guardan por separado.

## Recuperar en otro ordenador

1. Si conservas el ordenador anterior, termina las transferencias, confirma la fecha de la última copia y detén TGVault allí.
2. Sigue la [guía de instalación](INSTALLATION.md). Crea un administrador nuevo y vincula la misma cuenta de Telegram por QR o teléfono. La contraseña web anterior no forma parte de la copia.
3. Comprueba el nombre de la cuenta y los últimos dígitos del teléfono. Tras vincularla, TGVault busca las copias automáticamente. Si no puede consultar Telegram, vuelve a intentarlo cuando se restablezca la conexión.
4. Si hay varias, elige una por nombre, fecha, tamaño e identificador. Se muestran primero las más recientes. Pulsa **Restaurar copia**. La descarga y validación se hacen en el servidor.
5. Desbloquea la copia si te lo pide. Revisa las preferencias y pulsa **Finalizar configuración y abrir TGVault**.

| Modo de la copia | Qué necesitas |
| --- | --- |
| Estándar | Acceso a la misma cuenta de Telegram. Los archivos nuevos y la base de datos se guardan sin cifrado adicional. |
| Aumentada | La contraseña de cifrado que elegiste al activar el modo. Es independiente de la contraseña del administrador. |
| Máxima | La clave OpenSSH Ed25519 original o la misma llave de acceso compatible con PRF en el dominio en que se registró. |

Las copias de versiones anteriores pueden pedir su archivo de recuperación original. El modo de la copia se conserva. Si cambiaste de modo o de clave sin migrar los archivos, cada archivo anterior conserva su protección original.

La búsqueda comprueba el marcador de TGVault, el remitente y el nombre del adjunto. No descarga todas las bases para averiguar su modo. La restauración necesita tanto la copia como los documentos referenciados. Si faltan mensajes, usa [Verificar integridad](INTEGRITY.md) para localizar los archivos afectados.

## Empezar de cero

Elige **Empezar de cero** y pon un nombre distinto a la nueva base. El nombre predeterminado es `tgvault.db.tgv`. Basta con escribir, por ejemplo, `Universidad`. TGVault añade la extensión y admite espacios y tildes.

La base anterior se conserva por defecto. Si quieres quitarla de Telegram, selecciona primero la copia, marca la casilla de eliminación y escribe su nombre completo. Revisa el nombre en el resumen y confirma la eliminación. TGVault comprueba que la nueva copia se haya guardado antes de pedir a Telegram que elimine el mensaje anterior.

**Borrar la copia puede dejar los archivos sin referencias.** Los bloques seguirán en Telegram, pero podrías perder su organización y la posibilidad de abrirlos desde TGVault. Si dudas, conserva la copia y descarga un respaldo local.

## Cambiar de base y sincronizar

Abre **Configuración → Preferencias → Base de datos**. Confirma los cambios con la contraseña web y el segundo factor si está activo.

- **Renombrar base de datos** conserva el identificador de la base y los bloques. Con la sincronización activa se edita el adjunto del mismo mensaje.
- **Crear base de datos** abre una base independiente en Estándar. Antes de subir archivos puedes elegir Aumentada o Máxima para ella.
- **Bases de este equipo** permite volver a una base local. Termina o cancela las transferencias pendientes antes de cambiar. Espera a que se vuelva a abrir el explorador. Vuelve a desbloquear los archivos privados que necesites.
- **Buscar bases de datos en Telegram** muestra las copias disponibles. Para abrir una que todavía no está en el equipo, selecciónala y pulsa **Restaurar copia**. Si ya existe localmente, usa el selector de bases locales.
- **Descargar una copia local** guarda la base activa en el formato de recuperación correspondiente a su modo. Protege este archivo igual que tus datos. La copia por sí sola no incluye el contenido de los documentos de Telegram.
- **Eliminar la copia de Telegram** requiere seleccionar una base distinta de la activa y confirmar su nombre. Conserva los archivos y la base local. Si eliminas la copia de una base local, su sincronización se detendrá al detectar que falta el mensaje.
- **Sincronizar la base de datos en Mensajes guardados** mantiene la copia al día. Al desmarcarla se conserva la última copia. Las modificaciones posteriores solo estarán en este equipo hasta volver a activarla.

## Conflictos y recuperación administrativa

Usa una sola instalación a la vez para cada base. Si cambia el documento remoto, TGVault interrumpe la escritura. Telegram no ofrece una edición condicional que bloquee simultáneamente a otros equipos. No se combinan cambios de dos instalaciones.

Ante un conflicto, detén las otras instalaciones, descarga la copia local y conserva el adjunto de Telegram. Compara ambas en instalaciones separadas antes de elegir cuál recuperar. Evita borrar mensajes para forzar una nueva sincronización.

El directorio `TD_HOME/instance` contiene la primera base y la vinculación a Telegram. Las demás bases se guardan en `TD_HOME/catalogs`, en carpetas distintas por identificador. El archivo `TD_HOME/active` selecciona una de ellas cuando corresponde. Conserva el directorio completo, la cuenta del servicio y, en Docker, ambos volúmenes. No intercambies a mano los archivos de base de datos ni las claves.

Si el asistente se interrumpe, vuelve a abrir TGVault. Tras crear el administrador, deberás identificarte para continuar desde otra sesión. Para recuperar el acceso web o resolver un problema con los datos locales, consulta la [guía de instalación](INSTALLATION.md).
