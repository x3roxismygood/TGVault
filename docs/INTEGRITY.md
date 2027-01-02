# Integridad de los archivos

En **Configuración → Preferencias → Integridad de los archivos** puedes elegir por separado si TGVault debe comprobar los documentos después de subirlos y al descargarlos. Ambas opciones están activadas por defecto. Los ajustes se guardan en la base de datos local. El cambio se aplica a partir del siguiente bloque que se vaya a transferir. Una comprobación ya iniciada termina aunque desactives la opción.

Al desactivar las comprobaciones adicionales se mantienen la confirmación de Telegram, el tamaño, el SHA-256 local de cada bloque, la validación del formato y la autenticación criptográfica. En Aumentada y Máxima el servidor comprueba la trama cifrada completa. Las claves y el descifrado de los archivos siguen en el navegador.

## Comprobar un archivo, una selección o una carpeta

Abre el menú contextual y pulsa **Verificar integridad**. Puedes seguir el número de archivos y bloques comprobados, ver los errores y cancelar o reintentar. Se admite una comprobación manual simultánea por base. Si seleccionas una carpeta y uno de sus archivos, este se comprueba una sola vez. Las preferencias muestran la fecha de la última selección comprobada por completo.

- **Integridad verificada** significa que todos los bloques de la selección coincidieron con los datos originales del catálogo.
- **Verificación parcial** aparece cuando los resultados difieren entre archivos o solo se puede comprobar el transporte. Los documentos importados de T-Drive pueden carecer del SHA-256 original. Comparar sus bytes con los hashes que devuelve Telegram no demuestra que coincidan con el archivo inicial.
- **Verificación pendiente** indica que aún hay bloques en la cola local. Si faltan los datos necesarios se muestra **Verificación no disponible**.
- Si falta un documento, falla la conexión o hay un error de integridad, revisa los elementos indicados y reintenta. Se muestran hasta 20 nombres de incidencias y el contador total de errores. TGVault no elimina ni sustituye los documentos dañados.

En archivos antiguos sin referencias locales de los segmentos puede ser necesario volver a leer el archivo completo en el servidor. No se guarda una descarga en tu carpeta personal. Si no existen referencias suficientes para demostrar la integridad original, el resultado no se marca como completo.

## Qué se compara

TGVault utiliza [upload.getFileHashes](https://core.telegram.org/method/upload.getFileHashes) y procesa cada [FileHash](https://core.telegram.org/constructor/fileHash) por posición, longitud y SHA-256. Solicita más grupos hasta cubrir el intervalo. El identificador de acceso de Telegram no sirve como suma de comprobación. La lectura sigue a cargo de [Telethon](https://docs.telethon.dev/en/stable/modules/client.html) y de [upload.getFile](https://core.telegram.org/method/upload.getFile). Las [CDN de Telegram](https://core.telegram.org/cdn) se utilizan para ciertos mensajes de canales públicos. TGVault trabaja con Mensajes guardados.

Tras una subida, el servidor conserva la copia local hasta confirmar el documento y comprobar los segmentos. Si Telegram no facilita todos los hashes, compara los bytes del documento remoto con los enviados. Si no coinciden, vuelve a comprobar el mismo mensaje, sin volver a publicarlo. Tras tres intentos fallidos por discrepancia el bloque permanece en la cola y se atienden los demás. Cuando una verificación manual confirma que el documento vuelve a coincidir, la cola puede comprobarlo otra vez antes de liberar la copia.

En la descarga se validan los segmentos disponibles y el SHA-256 original del bloque antes de entregarlo. Se reintenta una vez si los bytes no coinciden. En la reproducción y las solicitudes parciales solo se consultan los bloques pertinentes y la lectura anticipada. Una solicitud parcial no actualiza la fecha de comprobación completa. El servidor puede reutilizar durante dos minutos los hashes contrastados de hasta 16 documentos. Las comprobaciones manuales solicitan referencias nuevas.

## Coste medido

Ejecuta `python -m tests.benchmark_integrity` desde la raíz con las dependencias de desarrollo. La prueba utiliza dos bloques de 32 MiB en Estándar y un cliente simulado, sin cuenta ni tráfico real de Telegram. Devuelve ocho segmentos de 512 KiB por consulta, introduce una espera nominal de 2 ms por llamada y vacía la caché de hashes entre sentidos. El temporizador del sistema y la carga del equipo afectan a las esperas.

Medianas de tres pasadas por configuración en Windows x64, con Python 3.11 y Telethon 1.46.0. El primer dato de subida corresponde al primer paquete recibido por el simulador y el de descarga a la primera ventana entregada. El intervalo mide la diferencia entre las finalizaciones de ambos bloques. El pico es el de asignaciones de Python medido con `tracemalloc`, sin contar la preparación de los datos.

| Operación | Adicional | MiB/s | Primer dato (ms) | Intervalo (ms) | Consultas extra | Pico (MiB) | CPU (ms) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Subida | No | 97,06 | 49,93 | 329,31 | 0 | 34,52 | 93,75 |
| Subida | Sí | 70,18 | 40,37 | 452,95 | 16 | 34,52 | 187,50 |
| Descarga | No | 31,01 | 1031,09 | 1030,95 | 0 | 33,33 | 46,88 |
| Descarga | Sí | 27,57 | 1153,25 | 1164,64 | 16 | 33,33 | 156,25 |

No hubo errores ni pausas en estas mediciones. Las pruebas funcionales simulan las pausas de Telegram por separado. Estas cifras no predicen la velocidad de una cuenta real ni incluyen el coste de descargar de nuevo un bloque cuando faltan hashes.
